"""Stage B1 built-in runner: Elsevier Retrieval API fast-lane (10.1016/*).

Requires campus/EasyConnect entitlement + free Elsevier API key (`scansci-pdf elsevier-setup`).
Fetches full-text PDFs at ~1-2s/paper without browser or Cloudflare, verifies via `verify_pdf.py`,
writes directly to `_state/`, and routes `NOT_ENTITLED` misses to `B3` (CARSI ScienceDirect).
"""

from __future__ import annotations

import argparse
import datetime
import json
import random
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from common import load_preset, norm_doi, safe_filename_part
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
    preset = load_preset(args.preset) if getattr(args, "preset", "") and Path(args.preset).is_file() else {}
    pacing = preset.get("pacing") or {}
    b1p = pacing.get("b1_elsevier") or {}
    daily_cap = int(args.daily_cap if args.daily_cap is not None else pacing.get("daily_institutional_cap", 250))
    pub_cap = int(args.max_per_publisher_day if args.max_per_publisher_day is not None else pacing.get("max_per_publisher_per_day", 45))
    run_cap = int(args.max_per_run if args.max_per_run is not None else pacing.get("max_per_run", 60))
    dmin = float(args.delay_min if args.delay_min is not None else (args.delay if args.delay is not None else b1p.get("delay_min_sec", 4.0)))
    dmax = float(args.delay_max if args.delay_max is not None else (args.delay if args.delay is not None else b1p.get("delay_max_sec", 8.0)))
    if dmax < dmin:
        dmax = dmin
    breather_n = max(1, int(args.breather_every if args.breather_every is not None else b1p.get("breather_every", 30)))
    breather_sec = int(args.breather_sec if args.breather_sec is not None else b1p.get("breather_sec", 150))

    led = Ledger(args.state_dir)
    full_queue = [r for r in led.next_queue("B1") if r["uid"] == r.get("canonical_uid", r["uid"])]
    usage = led.today_institutional_usage()
    rem_daily = max(0, daily_cap - usage["total_rescued"])
    rem_pub = max(0, pub_cap - usage["by_publisher"].get("Elsevier", 0))
    budget = min(run_cap, rem_daily, rem_pub)
    queue = full_queue[:budget]
    if args.dry_run:
        return {
            "dry_run": True, "bucket": "B1", "pending": len(full_queue),
            "budget_this_run": len(queue), "today_usage": usage,
            "limits": {"daily_cap": daily_cap, "max_per_publisher_day": pub_cap, "max_per_run": run_cap},
        }

    from scansci_pdf.config import load_config
    cfg = load_config()
    api_key = (cfg.get("elsevier_api_key") or "").strip()
    insttoken = (cfg.get("elsevier_insttoken") or "").strip()
    if not api_key and fetch_fn is None:
        raise RuntimeError("Missing elsevier_api_key in scansci-pdf config. Run `scansci-pdf elsevier-setup` first.")

    staging = Path(args.staging_dir)
    workers = max(1, min(2, int(args.workers if args.workers is not None else b1p.get("workers", 1))))
    pace_lock = threading.Lock()
    next_slot = [0.0]

    def _task(rec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        if dmax > 0:
            gap = random.uniform(dmin, dmax)
            with pace_lock:
                now = time.monotonic()
                wait = max(0.0, next_slot[0] - now)
                next_slot[0] = max(now, next_slot[0]) + gap
            if wait > 0:
                time.sleep(wait)
        return rec, fetch_one_elsevier(rec, staging, api_key, insttoken, cfg, args.strict_first_page, fetch_fn=fetch_fn)

    counts: Counter[str] = Counter()
    done_n = 0
    preflight_tripped = False
    early_miss_streak = 0
    preflight_limit = max(0, int(getattr(args, "preflight_fail_limit", 3)))

    def _consume_result(rec: dict[str, Any], res: dict[str, Any]) -> None:
        nonlocal done_n, early_miss_streak, preflight_tripped
        ts = _now_iso()
        if res["status"] == "success":
            early_miss_streak = 0
            led.record_rescue({
                "uid": rec["uid"], "doi": norm_doi(rec.get("doi")), "title": rec.get("title", ""),
                "group": rec.get("group", ""), "cite_key": rec.get("cite_key", ""),
                "publisher": rec.get("publisher") or "Elsevier",
                "bucket": "B1", "wave": "B1", "source": "ElsevierAPI",
                "staging_pdf": res["staging_pdf"], "pdf_path": res["staging_pdf"],
                "pages": res["pages"], "verify_method": res["verify_method"],
                "version_note": res["version_note"], "ts": ts,
            })
        elif counts["success"] == 0 and res.get("fail_stage") in ("institution_no_subscription", "network_error"):
            early_miss_streak += 1
        led.record_attempt({
            "uid": rec["uid"], "cite_key": rec.get("cite_key", ""), "doi": norm_doi(rec.get("doi")),
            "bucket": "B1", "wave": "B1", "channel": "elsevier_api",
            "status": res["status"], "fail_stage": res.get("fail_stage", ""),
            "fail_reason": res.get("fail_reason", ""), "pages": res.get("pages", 0), "ts": ts,
        })
        counts[res["status"]] += 1
        done_n += 1
        if preflight_limit and counts["success"] == 0 and early_miss_streak >= preflight_limit:
            preflight_tripped = True

    # Run first `preflight_limit` items serially to trip fast if VPN/campus entitlement is off
    probe_n = min(len(queue), preflight_limit) if preflight_limit else 0
    for rec in queue[:probe_n]:
        _, res = _task(rec)
        _consume_result(rec, res)
        if preflight_tripped:
            print(
                f"[B1 PREFLIGHT STOP] First {early_miss_streak} papers failed with 0 success; "
                "run probe_network.py to verify campus/EasyConnect Elsevier entitlement.",
                flush=True,
            )
            break

    if not preflight_tripped and len(queue) > probe_n:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_task, rec) for rec in queue[probe_n:]]
            for fut in as_completed(futs):
                rec, res = fut.result()
                _consume_result(rec, res)
                if done_n < len(queue) and done_n % breather_n == 0 and breather_sec > 0:
                    print(f"[B1 BREATHER] {done_n}/{len(queue)} processed; resting {breather_sec}s...", flush=True)
                    time.sleep(breather_sec)

    routed = {} if (args.no_route or preflight_tripped) else led.route_failures("B1", preset)
    return {
        "bucket": "B1", "processed": done_n, "remaining_pending": max(0, len(full_queue) - done_n),
        "quota_stopped": (not preflight_tripped) and len(full_queue) > len(queue),
        "preflight_tripped": preflight_tripped,
        "counts": dict(counts), "routed": routed,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage B1 Elsevier Retrieval API gentle batch runner (10.1016/*).")
    ap.add_argument("--state-dir", required=True, help="Workspace _state/ directory")
    ap.add_argument("--staging-dir", required=True, help="Staging directory for B1 PDFs (e.g. <work>/_staging/B1)")
    ap.add_argument("--preset", default="", help="Optional preset JSON for gentle pacing & quota caps")
    ap.add_argument("--workers", type=int, default=None, help="Concurrency 1-2 (default: 1 serial)")
    ap.add_argument("--delay", type=float, default=None, help="Legacy fixed pacing seconds (overrides delay-min/max if set)")
    ap.add_argument("--delay-min", type=float, default=None, help="Min pacing seconds (default: 4.0)")
    ap.add_argument("--delay-max", type=float, default=None, help="Max pacing seconds (default: 8.0)")
    ap.add_argument("--breather-every", type=int, default=None, help="Rest after N papers (default: 30)")
    ap.add_argument("--breather-sec", type=int, default=None, help="Breather pause seconds (default: 150)")
    ap.add_argument("--daily-cap", type=int, default=None, help="Daily institutional cap across B1-B4/CF (default: 250)")
    ap.add_argument("--max-per-publisher-day", type=int, default=None, help="Daily cap per publisher (default: 45)")
    ap.add_argument("--max-per-run", type=int, default=None, help="Max papers per session run (default: 60)")
    ap.add_argument("--strict-first-page", action="store_true", help="Enforce strict first-page DOI/title verification")
    ap.add_argument("--preflight-fail-limit", type=int, default=3, help="Stop fast if first N papers fail with 0 success (0=off)")
    ap.add_argument("--no-route", action="store_true", help="Skip ledger.route_failures('B1') after run")
    ap.add_argument("--dry-run", action="store_true", help="Report B1 pending & quota budget without calling API")
    print(json.dumps(run_b1(ap.parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
