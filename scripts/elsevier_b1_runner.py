"""Stage B1 built-in runner: Elsevier Retrieval API fast-lane (10.1016/*).

Requires campus/EasyConnect entitlement + free Elsevier API key (`scansci-pdf elsevier-setup`).
Fetches full-text PDFs at ~1-2s/paper without browser or Cloudflare, verifies via `verify_pdf.py`,
writes directly to `_state/`, and routes `NOT_ENTITLED` misses to `B3` (CARSI ScienceDirect).
"""

from __future__ import annotations

import argparse
import datetime
import json
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from common import norm_doi, safe_filename_part
from ledger import Ledger
from verify_pdf import verify_pdf


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def fetch_one_elsevier(
    rec: dict[str, Any],
    staging_dir: Path,
    api_key: str,
    insttoken: str,
    cfg: dict[str, Any],
    strict_first_page: bool = False,
    fetch_fn=None,
) -> dict[str, Any]:
    doi = norm_doi(rec.get("doi"))
    if not doi or not doi.startswith("10.1016/"):
        return {"uid": rec["uid"], "status": "failed", "fail_stage": "campus_not_recognized", "fail_reason": "Non-10.1016 DOI in B1"}
    if fetch_fn is None:
        from scansci_pdf.sources.elsevier_api import fetch_pdf
        fetch_fn = fetch_pdf
    try:
        pdf_bytes = fetch_fn(doi, api_key, insttoken, cfg)
    except Exception as exc:
        msg = str(exc)
        low = msg.lower()
        if any(k in low for k in ("429", "rate", "timeout", "timed out", "connection")):
            return {"uid": rec["uid"], "status": "deferred", "fail_stage": "network_error", "fail_reason": msg[:140]}
        return {"uid": rec["uid"], "status": "failed", "fail_stage": "institution_no_subscription", "fail_reason": msg[:140]}

    if not pdf_bytes or pdf_bytes[:5] != b"%PDF-" or len(pdf_bytes) < 10240:
        return {"uid": rec["uid"], "status": "failed", "fail_stage": "institution_no_subscription", "fail_reason": "Elsevier API returned no full-text PDF (NOT_ENTITLED or preview)"}

    staging_dir.mkdir(parents=True, exist_ok=True)
    fp = staging_dir / f"{rec['uid']}_{safe_filename_part(doi)}.pdf"
    fp.write_bytes(pdf_bytes)
    ok, pg, vm, vn, rej = verify_pdf(fp, rec, strict_first_page=strict_first_page)
    if ok:
        return {"uid": rec["uid"], "status": "success", "staging_pdf": str(fp), "pages": pg, "verify_method": vm, "version_note": vn}
    fp.unlink(missing_ok=True)
    if rej == "single_page_preview":
        return {"uid": rec["uid"], "status": "failed", "fail_stage": "institution_no_subscription", "fail_reason": "1-page preview only (NOT_ENTITLED)"}
    return {"uid": rec["uid"], "status": "failed", "fail_stage": "verify_rejected", "fail_reason": rej}


def run_b1(args: argparse.Namespace, fetch_fn=None) -> dict[str, Any]:
    led = Ledger(args.state_dir)
    queue = [r for r in led.next_queue("B1") if r["uid"] == r.get("canonical_uid", r["uid"])]
    if args.dry_run:
        return {"dry_run": True, "bucket": "B1", "pending": len(queue)}

    from scansci_pdf.config import load_config
    cfg = load_config()
    api_key = (cfg.get("elsevier_api_key") or "").strip()
    insttoken = (cfg.get("elsevier_insttoken") or "").strip()
    if not api_key and fetch_fn is None:
        raise RuntimeError("Missing elsevier_api_key in scansci-pdf config. Run `scansci-pdf elsevier-setup` first.")

    staging = Path(args.staging_dir)
    workers = max(1, min(3, int(args.workers)))
    pace_lock = threading.Lock()
    next_slot = [0.0]

    def _task(rec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        if args.delay > 0:
            with pace_lock:
                now = time.monotonic()
                wait = max(0.0, next_slot[0] - now)
                next_slot[0] = max(now, next_slot[0]) + args.delay
            if wait > 0:
                time.sleep(wait)
        return rec, fetch_one_elsevier(rec, staging, api_key, insttoken, cfg, args.strict_first_page, fetch_fn=fetch_fn)

    counts: Counter[str] = Counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_task, rec) for rec in queue]
        for fut in as_completed(futs):
            rec, res = fut.result()
            ts = _now_iso()
            if res["status"] == "success":
                led.record_rescue({
                    "uid": rec["uid"], "doi": norm_doi(rec.get("doi")), "title": rec.get("title", ""),
                    "group": rec.get("group", ""), "cite_key": rec.get("cite_key", ""),
                    "bucket": "B1", "wave": "B1", "source": "ElsevierAPI",
                    "staging_pdf": res["staging_pdf"], "pdf_path": res["staging_pdf"],
                    "pages": res["pages"], "verify_method": res["verify_method"],
                    "version_note": res["version_note"], "ts": ts,
                })
            led.record_attempt({
                "uid": rec["uid"], "cite_key": rec.get("cite_key", ""), "doi": norm_doi(rec.get("doi")),
                "bucket": "B1", "wave": "B1", "channel": "elsevier_api",
                "status": res["status"], "fail_stage": res.get("fail_stage", ""),
                "fail_reason": res.get("fail_reason", ""), "pages": res.get("pages", 0), "ts": ts,
            })
            counts[res["status"]] += 1

    routed = {} if args.no_route else led.route_failures("B1")
    return {"bucket": "B1", "processed": len(queue), "counts": dict(counts), "routed": routed}


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage B1 Elsevier Retrieval API batch runner (10.1016/*).")
    ap.add_argument("--state-dir", required=True, help="Workspace _state/ directory")
    ap.add_argument("--staging-dir", required=True, help="Staging directory for B1 PDFs (e.g. <work>/_staging/B1)")
    ap.add_argument("--workers", type=int, default=2, help="Concurrency 1-3 (default: 2)")
    ap.add_argument("--delay", type=float, default=0.7, help="Pacing interval in seconds (default: 0.7)")
    ap.add_argument("--strict-first-page", action="store_true", help="Enforce strict first-page DOI/title verification")
    ap.add_argument("--no-route", action="store_true", help="Skip ledger.route_failures('B1') after run")
    ap.add_argument("--dry-run", action="store_true", help="Report B1 pending count without calling API")
    print(json.dumps(run_b1(ap.parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
