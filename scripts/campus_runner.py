"""Throttled Campus-IP / EasyConnect direct batch runner with 2-paper probe stop-loss."""

from __future__ import annotations

import argparse
import datetime
import json
import random
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

from common import load_preset, norm_doi, safe_filename_part
from ledger import Ledger, interleave_by_publisher
from verify_pdf import verify_pdf

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
_GENERIC_INST_RES = (
    re.compile(r"access\s+provided\s+by\s+[a-z0-9\u4e00-\u9fff]", re.I),
    re.compile(r'"institution(?:name|Name)"\s*:\s*"[^"]{3,}"'),
    re.compile(r'class=["\'][^"\']*institution-name[^"\']*["\'][^>]*>\s*[^<\s]{3,}', re.I),
    re.compile(r'data-test=["\']institution-name["\'][^>]*>\s*[^<\s]{3,}', re.I),
)

def has_institution_identity(html: str, inst_markers: list[str] | None = None) -> bool:
    """True only when HTML shows explicit institutional recognition (not a login button)."""
    head = (html or "")[:45000]
    low = head.lower()
    for m in (inst_markers or []):
        if m and m.lower() in low:
            return True
    return any(p.search(head) for p in _GENERIC_INST_RES)

def _preset_inst_markers(preset: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for k in ("school_name", "school_name_en"):
        v = str(preset.get(k) or "").strip()
        if v and "填写你的高校" not in v and "your university" not in v.lower():
            out.append(v)
    return out

def is_cf_or_403(resp: requests.Response) -> bool:
    if resp.content[:5] == b"%PDF-":
        return False
    low = resp.text[:15000].lower()
    if any(k in low for k in ("just a moment", "cf-challenge", "verify you are human", "challenge-platform", "radware")):
        return True
    return resp.status_code == 403 and ("cloudflare" in low or "access denied" in low or len(resp.content) < 12000)


def extract_pdf_candidates(html: str, base_url: str, doi: str) -> list[str]:
    cands: list[str] = []
    for pat in (
        r'name=["\']citation_pdf_url["\']\s+content=["\']([^"\']+)',
        r'content=["\']([^"\']+)["\']\s+name=["\']citation_pdf_url["\']',
        r'href=["\']([^"\']*(?:/article-pdf/|/doi/pdfdirect/|/doi/pdf/|full\.pdf|\.pdf(?:\?[^"\']*)?)[^"\']*)["\']',
    ):
        for m in re.findall(pat, html, re.I):
            u = urljoin(base_url, m.replace("&amp;", "&").strip())
            if u not in cands and not u.lower().endswith(".js"):
                cands.append(u)
    host = urlparse(base_url).netloc.lower()
    if any(k in host for k in ("sagepub", "liebertpub", "thieme", "tandfonline", "ascopubs", "rsna")):
        for p in (f"https://{host}/doi/pdfdirect/{doi}?download=true", f"https://{host}/doi/pdf/{doi}"):
            if p not in cands:
                cands.append(p)
    return cands[:3]

def save_and_verify(
    content: bytes, out_dir: Path, rec: dict[str, Any], strict_first_page: bool = False,
) -> tuple[bool, int, str, str, str, str]:
    if content[:5] != b"%PDF-" or len(content) < 10240:
        return False, 0, "", "", "", "not_pdf"
    out_dir.mkdir(parents=True, exist_ok=True)
    fp = out_dir / f"{rec['uid']}_{safe_filename_part(rec.get('doi') or rec.get('cite_key', 'paper'))}.pdf"
    fp.write_bytes(content)
    ok, pg, vm, vn, rej = verify_pdf(fp, rec, strict_first_page=strict_first_page)
    if ok:
        return True, pg, vm, vn, str(fp), ""
    fp.unlink(missing_ok=True)
    return False, 0, "", "", "", f"verify_rejected:{rej}"

def build_session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8"})
    return s

def resolve_landing(doi: str) -> str:
    try:
        r = requests.get(f"https://api.crossref.org/works/{doi}", timeout=(6, 10), headers={"User-Agent": "literature-rescue/1.2"})
        if r.ok:
            m = r.json().get("message", {})
            u = m.get("resource", {}).get("primary", {}).get("URL") or m.get("URL")
            if u and "doi.org" not in u:
                return u
    except Exception:
        pass
    return f"https://doi.org/{doi}"

def _record_ledger(led: Ledger | None, bucket: str, rec: dict[str, Any], row: dict[str, Any]) -> None:
    if not led:
        return
    if row["status"] == "success":
        led.record_rescue({
            "uid": rec["uid"], "doi": norm_doi(rec.get("doi")), "title": rec.get("title", ""),
            "group": rec.get("group", ""), "cite_key": rec.get("cite_key", ""),
            "publisher": rec.get("publisher") or "Other",
            "bucket": bucket, "wave": bucket, "source": "CampusRunner",
            "staging_pdf": row["staging_pdf"], "pdf_path": row["staging_pdf"],
            "pages": row["pages"], "verify_method": row["verify_method"],
            "version_note": row["version_note"], "ts": row["ts"],
        })
    led.record_attempt({
        "uid": rec["uid"], "cite_key": rec.get("cite_key", ""), "doi": norm_doi(rec.get("doi")),
        "bucket": bucket, "wave": bucket, "channel": "http_campus",
        "status": row["status"], "fail_stage": row.get("fail_stage", ""),
        "fail_reason": row.get("fail_reason", ""), "pages": row.get("pages", 0), "ts": row["ts"],
    })

def _resolve_pacing(args: argparse.Namespace, preset: dict[str, Any]) -> dict[str, Any]:
    pacing = preset.get("pacing", {})
    lane = pacing.get("b2_campus_direct", {})
    return {
        "dmin": float(args.delay_min if args.delay_min is not None else lane.get("delay_min_sec", 8.0)),
        "dmax": float(args.delay_max if args.delay_max is not None else lane.get("delay_max_sec", 16.0)),
        "min_host": float(args.min_host_interval if args.min_host_interval is not None else lane.get("min_host_interval_sec", 35.0)),
        "breather_n": max(1, int(args.breather_every if args.breather_every is not None else lane.get("breather_every", 20))),
        "breather_sec": int(args.breather_sec if args.breather_sec is not None else lane.get("breather_sec", 240)),
    }

def run_queue(args: argparse.Namespace) -> None:
    preset = load_preset(args.preset) if args.preset and Path(args.preset).is_file() else {}
    inst_markers = _preset_inst_markers(preset)
    p = _resolve_pacing(args, preset)
    dmin, dmax = p["dmin"], max(p["dmin"], p["dmax"])

    bucket = args.bucket or "B2"
    led = Ledger(args.state_dir) if args.state_dir else None
    queue = json.loads(Path(args.queue).read_text(encoding="utf-8")) if args.queue else (led.next_queue(bucket) if led else [])
    out_json = Path(args.out_json) if args.out_json else None
    done = {r["uid"]: r for r in json.loads(out_json.read_text(encoding="utf-8"))} if (out_json and out_json.exists()) else {}
    rescued = led.rescued_uids() if led else set()
    usage = led.today_institutional_usage() if led else {"total_rescued": 0, "by_publisher": {}}
    today_total = int(usage["total_rescued"])

    raw_pending = [r for r in queue if r["uid"] not in done and r["uid"] not in rescued and norm_doi(r.get("doi")) and r["uid"] == r.get("canonical_uid", r["uid"])]
    pending = []
    skipped_unsub = 0
    for r in raw_pending:
        if r.get("skip_b2_direct"):
            skipped_unsub += 1
        else:
            pending.append(r)
    schedule = pending if args.no_interleave else interleave_by_publisher(pending)
    if args.dry_run:
        print(json.dumps({
            "dry_run": True, "bucket": bucket, "pending": len(schedule),
            "skipped_not_subscribed_direct": skipped_unsub,
            "interleaved_preview": [(r["uid"], r.get("publisher") or "Other") for r in schedule[:10]],
            "today_usage": usage, "pacing": p,
        }, ensure_ascii=False, indent=2))
        return

    sess = build_session()
    pub_counts = defaultdict(int)
    for r in schedule:
        pub_counts[r.get("publisher") or "Other"] += 1
    pub_st: dict[str, dict[str, Any]] = defaultdict(lambda: {"tried": 0, "cf": 0, "nosub": 0, "unrec": 0, "ok": 0, "backoff": False})
    last_pub_at: dict[str, float] = {}
    req_count, next_breather_at, run_ok = 0, p["breather_n"], 0
    net_err_streak, net_tripped = 0, False
    strict_fp = bool(getattr(args, "strict_first_page", False))

    for rec in schedule:
        pub = rec.get("publisher") or "Other"
        uid, doi = rec["uid"], norm_doi(rec.get("doi"))
        if pub_st[pub]["backoff"]:
            continue
        ts = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        st = pub_st[pub]
        if pub_counts[pub] >= 3 and st["tried"] == 2 and (st["cf"] == 2 or st["nosub"] == 2 or st["unrec"] == 2):
            stage = "cloudflare_stop_loss_skipped" if st["cf"] == 2 else ("institution_no_subscription" if st["nosub"] == 2 else "campus_not_recognized")
            done[uid] = {"uid": uid, "doi": doi, "status": "failed", "fail_stage": stage, "fail_reason": f"{pub} 2-paper probe stop-loss", "ts": ts}
            _record_ledger(led, bucket, rec, done[uid])
            continue
        if pub in last_pub_at and p["min_host"] > 0:
            wait = p["min_host"] - (time.monotonic() - last_pub_at[pub])
            if wait > 0:
                time.sleep(wait)
        landing = rec.get("canon_url") or resolve_landing(doi)
        r = None
        net_err = ""
        try:
            r = sess.get(landing, timeout=(12, 30), allow_redirects=True)
            req_count += 1
        except requests.RequestException as exc:
            net_err = str(exc)[:140]
        last_pub_at[pub] = time.monotonic()
        if r is None:
            net_err_streak += 1
            done[uid] = {"uid": uid, "doi": doi, "status": "deferred", "fail_stage": "network_error", "fail_reason": net_err, "ts": ts}
            _record_ledger(led, bucket, rec, done[uid])
            if run_ok == 0 and net_err_streak >= 5:
                net_tripped = True
                print("[NETWORK STOP] 5 consecutive network errors with 0 success; run probe_network.py to check connectivity.", flush=True)
                break
            continue
        net_err_streak = 0
        st["tried"] += 1
        if r.status_code in (429, 503):
            st["backoff"] = True
            done[uid] = {"uid": uid, "doi": doi, "status": "deferred", "fail_stage": "network_error", "fail_reason": f"Soft backoff HTTP {r.status_code}", "ts": ts}
        elif is_cf_or_403(r):
            if st["ok"] > 0:
                st["backoff"] = True
                done[uid] = {"uid": uid, "doi": doi, "status": "deferred", "fail_stage": "site_403_or_challenge", "fail_reason": f"Soft backoff after success (HTTP {r.status_code})", "ts": ts}
            else:
                st["cf"] += 1
                done[uid] = {"uid": uid, "doi": doi, "status": "failed", "fail_stage": "site_403_or_challenge", "fail_reason": f"HTTP {r.status_code}", "ts": ts}
        else:
            saved = False
            for pu in extract_pdf_candidates(r.text, landing, doi)[:2]:
                time.sleep(random.uniform(dmin, dmax))
                try:
                    pr = sess.get(pu, timeout=(12, 35), allow_redirects=True)
                except requests.RequestException:
                    last_pub_at[pub] = time.monotonic()
                    continue
                req_count += 1
                last_pub_at[pub] = time.monotonic()
                ok, pg, vm, vn, fp, err = save_and_verify(pr.content, Path(args.staging_dir) / pub, rec, strict_first_page=strict_fp)
                if ok:
                    done[uid] = {"uid": uid, "doi": doi, "status": "success", "staging_pdf": fp, "pages": pg, "verify_method": vm, "version_note": vn, "ts": ts}
                    saved = True
                    st["ok"] += 1
                    run_ok += 1
                    today_total += 1
                    break
            if not saved:
                if not has_institution_identity(r.text, inst_markers):
                    st["unrec"] += 1
                    done[uid] = {"uid": uid, "doi": doi, "status": "failed", "fail_stage": "campus_not_recognized", "fail_reason": f"Institution not recognized ({r.status_code})", "ts": ts}
                else:
                    st["nosub"] += 1
                    done[uid] = {"uid": uid, "doi": doi, "status": "failed", "fail_stage": "institution_no_subscription", "fail_reason": f"No verified PDF ({r.status_code})", "ts": ts}
        _record_ledger(led, bucket, rec, done[uid])
        if out_json:
            out_json.parent.mkdir(parents=True, exist_ok=True)
            out_json.write_text(json.dumps(list(done.values()), ensure_ascii=False, indent=2), encoding="utf-8")
        if req_count >= next_breather_at:
            while req_count >= next_breather_at:
                next_breather_at += p["breather_n"]
            print(f"[BREATHER] {req_count} requests reached; resting {p['breather_sec']}s...", flush=True)
            time.sleep(p["breather_sec"])
        else:
            time.sleep(random.uniform(dmin, dmax))
    routed = led.route_failures(bucket, preset) if (led and not getattr(args, "no_route", False) and not net_tripped) else {}
    print(json.dumps({
        "bucket": bucket, "ok": run_ok, "today_rescued": today_total,
        "net_tripped": net_tripped,
        "skipped_not_subscribed_direct": skipped_unsub, "total_logged": len(done), "routed": routed,
    }, ensure_ascii=False))

def main() -> None:
    ap = argparse.ArgumentParser(description="Gentle interleaved Campus-IP / EasyConnect direct batch runner.")
    ap.add_argument("--state-dir", default="", help="Optional workspace _state/ dir (auto-dequeues & writes ledger)")
    ap.add_argument("--bucket", default="B2", help="Target bucket name (default: B2)")
    ap.add_argument("--queue", default="", help="JSON queue produced by ledger.py next-queue (optional if --state-dir set)")
    ap.add_argument("--staging-dir", required=True)
    ap.add_argument("--out-json", default="", help="Optional JSON summary path")
    ap.add_argument("--preset", default="", help="Optional preset JSON (e.g., presets/my_school.local.json)")
    ap.add_argument("--delay-min", type=float, default=None)
    ap.add_argument("--delay-max", type=float, default=None)
    ap.add_argument("--min-host-interval", type=float, default=None, help="Min seconds between hits to same publisher")
    ap.add_argument("--breather-every", type=int, default=None)
    ap.add_argument("--breather-sec", type=int, default=None)
    ap.add_argument("--no-interleave", action="store_true", help="Disable cross-publisher round-robin interleaving")
    ap.add_argument("--strict-first-page", action="store_true", help="Require first-page DOI/title match")
    ap.add_argument("--no-route", action="store_true", help="Skip ledger.route_failures() after run")
    ap.add_argument("--dry-run", action="store_true", help="Inspect interleaved schedule & pacing without fetching")
    run_queue(ap.parse_args())

if __name__ == "__main__":
    main()

