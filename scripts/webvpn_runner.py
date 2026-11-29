"""Throttled Campus-IP / WebVPN batch runner with 2-paper probe & limited.png auto-cooldown."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import random
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

from common import load_preset, safe_filename_part
from verify_pdf import verify_pdf

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

def is_cf_or_403(resp: requests.Response) -> bool:
    if resp.content[:5] == b"%PDF-":
        return False
    low = resp.text[:15000].lower()
    if any(k in low for k in ("just a moment", "cf-challenge", "verify you are human", "challenge-platform", "radware")):
        return True
    return resp.status_code == 403 and ("cloudflare" in low or "access denied" in low or len(resp.content) < 12000)

def is_rate_limited(resp: requests.Response, markers: list[str]) -> bool:
    if resp.content[:5] == b"%PDF-":
        return False
    head = resp.text[:4000]
    return any(m in head for m in markers)

def is_cas_redirect(resp: requests.Response) -> bool:
    if resp.content[:5] == b"%PDF-":
        return False
    return any(k in resp.url.lower() for k in ("authserver", "sso/login", "/cas/")) or "统一身份认证" in resp.text[:4000]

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

def save_and_verify(content: bytes, out_dir: Path, rec: dict[str, Any]) -> tuple[bool, int, str, str, str, str]:
    if content[:5] != b"%PDF-" or len(content) < 10240:
        return False, 0, "", "", "", "not_pdf"
    out_dir.mkdir(parents=True, exist_ok=True)
    fp = out_dir / f"{rec['uid']}_{safe_filename_part(rec.get('doi') or rec.get('cite_key', 'paper'))}.pdf"
    fp.write_bytes(content)
    ok, pg, vm, vn, rej = verify_pdf(fp, rec)
    if ok:
        return True, pg, vm, vn, str(fp), ""
    fp.unlink(missing_ok=True)
    return False, 0, "", "", "", f"verify_rejected:{rej}"

def build_session(mode: str, cookie_file: str = "") -> requests.Session:
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8"})
    if mode == "webvpn" and cookie_file and Path(cookie_file).exists():
        for c in json.loads(Path(cookie_file).read_text(encoding="utf-8")):
            s.cookies.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
    return s

def resolve_landing(doi: str) -> str:
    try:
        r = requests.get(f"https://api.crossref.org/works/{doi}", timeout=(6, 10), headers={"User-Agent": "lit-rescue-kit/1.0"})
        if r.ok:
            m = r.json().get("message", {})
            u = m.get("resource", {}).get("primary", {}).get("URL") or m.get("URL")
            if u and "doi.org" not in u:
                return u
    except Exception:
        pass
    return f"https://doi.org/{doi}"

def run_queue(args: argparse.Namespace) -> None:
    preset = load_preset(args.preset) if args.preset else {}
    net = preset.get("network", {})
    markers = net.get("webvpn_rate_limit_markers", ["limited.png", "没有权限访问该资源"])
    base = (args.webvpn_base or net.get("webvpn_base_url", "")).rstrip("/")
    dmin = args.delay_min if args.delay_min is not None else (net.get("webvpn_delay_min_sec", 5.5) if args.mode == "webvpn" else 2.5)
    dmax = args.delay_max if args.delay_max is not None else (net.get("webvpn_delay_max_sec", 9.0) if args.mode == "webvpn" else 4.5)
    breather_n = int(net.get("webvpn_batch_breather_every", 38))
    breather_sec = int(net.get("webvpn_batch_breather_sec", 240))
    cooldown_sec = int(net.get("webvpn_cooldown_check_sec", 1200))

    convert = (lambda u: u)
    if args.mode == "webvpn":
        from scansci_pdf.sources import vpnsci
        convert = lambda u: u if u.startswith(base) else (base + u if u.startswith("/") else vpnsci.convert_url(u, base))

    sess = build_session(args.mode, args.cookie_file)
    queue = json.loads(Path(args.queue).read_text(encoding="utf-8"))
    out_json = Path(args.out_json)
    done = {r["uid"]: r for r in json.loads(out_json.read_text(encoding="utf-8"))} if out_json.exists() else {}
    by_pub: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in queue:
        by_pub[rec.get("publisher") or "Other"].append(rec)

    req_count = 0
    for pub, recs in by_pub.items():
        tried, cf_hits, nosub_hits = 0, 0, 0
        for rec in recs:
            uid, doi = rec["uid"], (rec.get("doi") or "").strip()
            if uid in done or not doi:
                continue
            ts = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            if len(recs) >= 3 and tried == 2 and (cf_hits == 2 or nosub_hits == 2):
                stage = "cloudflare_stop_loss_skipped" if cf_hits == 2 else "institution_no_subscription"
                done[uid] = {"uid": uid, "doi": doi, "status": "failed", "fail_stage": stage, "fail_reason": f"{pub} 2-paper probe stop-loss", "ts": ts}
                continue
            landing = rec.get("canon_url") or resolve_landing(doi)
            while True:
                r = sess.get(convert(landing), timeout=(12, 30), allow_redirects=True)
                req_count += 1
                if args.mode == "webvpn" and is_cas_redirect(r):
                    print("[AUTH EXPIRED] Re-run scansci-pdf login --login-type webvpn", flush=True)
                    sys.exit(3)
                if args.mode == "webvpn" and is_rate_limited(r, markers):
                    print(f"[COOLDOWN] Rate limited; sleeping {cooldown_sec // 60} min...", flush=True)
                    time.sleep(cooldown_sec)
                    continue
                break
            tried += 1
            if is_cf_or_403(r):
                cf_hits += 1
                done[uid] = {"uid": uid, "doi": doi, "status": "failed", "fail_stage": "site_403_or_challenge", "fail_reason": f"HTTP {r.status_code}", "ts": ts}
            else:
                saved = False
                for pu in extract_pdf_candidates(r.text, landing, doi)[:2]:
                    time.sleep(random.uniform(dmin, dmax))
                    pr = sess.get(convert(pu), timeout=(12, 35), allow_redirects=True)
                    req_count += 1
                    ok, pg, vm, vn, fp, err = save_and_verify(pr.content, Path(args.staging_dir) / pub, rec)
                    if ok:
                        done[uid] = {"uid": uid, "doi": doi, "status": "success", "staging_pdf": fp, "pages": pg, "verify_method": vm, "version_note": vn, "ts": ts}
                        saved = True
                        break
                if not saved:
                    nosub_hits += 1
                    done[uid] = {"uid": uid, "doi": doi, "status": "failed", "fail_stage": "institution_no_subscription", "fail_reason": f"No verified PDF ({r.status_code})", "ts": ts}
            out_json.parent.mkdir(parents=True, exist_ok=True)
            out_json.write_text(json.dumps(list(done.values()), ensure_ascii=False, indent=2), encoding="utf-8")
            if args.mode == "webvpn" and req_count > 0 and req_count % breather_n == 0:
                print(f"[BREATHER] {req_count} requests reached; pausing {breather_sec}s...", flush=True)
                time.sleep(breather_sec)
            else:
                time.sleep(random.uniform(dmin, dmax))
    print(f"Done: ok={sum(1 for r in done.values() if r['status']=='success')} / total={len(done)}")

def main() -> None:
    ap = argparse.ArgumentParser(description="Throttled Campus-IP / WebVPN batch runner.")
    ap.add_argument("--mode", choices=("campus", "webvpn"), required=True)
    ap.add_argument("--queue", required=True, help="JSON queue produced by ledger.py next-queue")
    ap.add_argument("--staging-dir", required=True)
    ap.add_argument("--out-json", required=True)
    ap.add_argument("--preset", default="", help="Optional preset JSON (e.g., presets/my_school.local.json)")
    ap.add_argument("--webvpn-base", default="")
    ap.add_argument("--cookie-file", default="")
    ap.add_argument("--delay-min", type=float, default=None)
    ap.add_argument("--delay-max", type=float, default=None)
    run_queue(ap.parse_args())

if __name__ == "__main__":
    main()

