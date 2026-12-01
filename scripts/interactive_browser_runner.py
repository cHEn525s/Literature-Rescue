"""Visible browser human-in-the-loop probe & slow harvester for Literature-Rescue.

Designed as the Tier-2 engine after HTTP fast-lanes hit 403/Cloudflare, CARSI SSO,
or WebVPN login gates. Strictly human-in-the-loop:
- ALWAYS runs visible (`headless=False`) with a persistent browser profile.
- NEVER attempts to auto-solve or bypass CAPTCHA/Turnstile/bot challenges;
  pauses and asks the user to complete login or human verification manually.
- Verifies every downloaded PDF via `verify_pdf.py` before recording to ledger.
"""

from __future__ import annotations

import argparse
import datetime
import json
import random
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from common import load_preset, norm_doi, safe_filename_part
from ledger import Ledger, interleave_by_publisher
from verify_pdf import verify_pdf

CHALLENGE_MARKERS = (
    "just a moment",
    "cf-challenge",
    "verify you are human",
    "challenge-platform",
    "challenges.cloudflare.com/turnstile",
    "radware",
    "checking your browser",
)
LOGIN_URL_MARKERS = ("authserver", "sso/login", "/cas/", "idp", "shibboleth", "carsi", "login")
LOGIN_TEXT_MARKERS = ("统一身份认证", "institutional sign in", "sign in via your institution", "请选择机构")
DEFAULT_RATE_LIMIT_MARKERS = ("limited.png", "没有权限访问该资源")


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def detect_gate(url: str, html: str, rate_markers: tuple[str, ...] = DEFAULT_RATE_LIMIT_MARKERS) -> str:
    """Classify current page gate: 'rate_limit' | 'challenge' | 'login' | ''."""
    low_url = (url or "").lower()
    head = (html or "")[:20000]
    low = head.lower()
    if any(m in head for m in rate_markers):
        return "rate_limit"
    if any(m in low for m in CHALLENGE_MARKERS):
        return "challenge"
    if any(m in low_url for m in LOGIN_URL_MARKERS) or any(m in low for m in LOGIN_TEXT_MARKERS):
        return "login"
    return ""


def extract_pdf_urls(html: str, base_url: str, doi: str) -> list[str]:
    """Extract likely full-text PDF URLs from a publisher article HTML page."""
    cands: list[str] = []
    patterns = (
        r'name=["\']citation_pdf_url["\']\s+content=["\']([^"\']+)',
        r'content=["\']([^"\']+)["\']\s+name=["\']citation_pdf_url["\']',
        r'href=["\']([^"\']*(?:/article-pdf/|/doi/pdfdirect/|/doi/pdf/|/doi/epdf/|/pdfft|\.pdf(?:\?[^"\']*)?)[^"\']*)["\']',
    )
    for pat in patterns:
        for raw in re.findall(pat, html or "", re.I):
            if re.search(r"suppl|supporting|cover|issuepdf|\.js$", raw, re.I):
                continue
            full = urljoin(base_url, raw.replace("&amp;", "&").strip())
            if full not in cands:
                cands.append(full)
    host = urlparse(base_url).netloc.lower()
    if doi and any(k in host for k in ("sagepub", "liebertpub", "thieme", "tandfonline", "ascopubs", "rsna", "wiley")):
        for p in (f"https://{host}/doi/pdfdirect/{doi}?download=true", f"https://{host}/doi/pdf/{doi}"):
            if p not in cands:
                cands.append(p)
    return cands[:4]


def save_verified_pdf(content: bytes, out_dir: Path, rec: dict[str, Any]) -> tuple[bool, int, str, str, str, str]:
    if not content or content[:5] != b"%PDF-" or len(content) < 10240:
        return False, 0, "", "", "", "not_pdf"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_filename_part(rec.get("doi") or rec.get("cite_key") or "paper")
    fp = out_dir / f"{rec['uid']}_{stem}.pdf"
    fp.write_bytes(content)
    ok, pg, vm, vn, rej = verify_pdf(fp, rec)
    if ok:
        return True, pg, vm, vn, str(fp), ""
    fp.unlink(missing_ok=True)
    return False, 0, "", "", "", f"verify_rejected:{rej}"


def build_url_converter(mode: str, webvpn_base: str):
    base = (webvpn_base or "").strip().rstrip("/")
    if mode != "webvpn" or not base:
        return lambda u: u
    from scansci_pdf.sources import vpnsci
    return lambda u: u if u.startswith(base) else (base + u if u.startswith("/") else vpnsci.convert_url(u, base))


def launch_visible_context(profile_dir: Path, config: dict[str, Any] | None = None):
    """Launch visible persistent browser via scansci_pdf.browser_backend with sandbox guidance."""
    from scansci_pdf.browser_backend import launch_persistent_context
    profile_dir.mkdir(parents=True, exist_ok=True)
    try:
        return launch_persistent_context(
            str(profile_dir),
            headless=False,
            accept_downloads=True,
            args=["--disable-features=CrossOriginOpenerPolicy"],
            config=config,
        )
    except PermissionError as exc:
        raise RuntimeError(
            f"Browser launch blocked by OS/Agent sandbox ({exc}). "
            "On Windows, restricted sandboxes often raise WinError 5 on Chromium pipes. "
            "Re-run this command outside the sandbox (BypassSandbox / local terminal)."
        ) from exc
    except Exception as exc:
        if "winerror 5" in str(exc).lower() or "access is denied" in str(exc).lower():
            raise RuntimeError(
                f"Browser launch hit Windows sandbox WinError 5 ({exc}). "
                "Re-run this script outside the sandbox or in a regular local terminal."
            ) from exc
        raise


def pause_for_human(reason: str, url: str) -> str:
    """Pause and wait for the user to manually complete login/verification in the visible browser."""
    print(f"\n[HUMAN ACTION REQUIRED] {reason}", flush=True)
    print(f"  Current URL: {url}", flush=True)
    print("  Please complete login / verification manually in the visible browser window.", flush=True)
    ans = input("  Press [Enter] once ready, [s] to skip/defer this paper, or [n] if confirmed no-subscription: ").strip().lower()
    return ans


class DownloadCapture:
    """Captures manual or button-triggered Playwright browser downloads for verification."""

    def __init__(self, tmp_dir: Path):
        self.tmp_dir = tmp_dir
        self.files: list[tuple[Path, str]] = []

    def on_download(self, download: Any) -> None:
        try:
            self.tmp_dir.mkdir(parents=True, exist_ok=True)
            name = safe_filename_part(getattr(download, "suggested_filename", "") or f"dl_{int(time.time()*1000)}.pdf")
            dst = self.tmp_dir / f"{int(time.time()*1000)}_{name}"
            download.save_as(str(dst))
            self.files.append((dst, getattr(download, "url", "") or "browser_download"))
            print(f"  [CAPTURED DOWNLOAD] {dst.name}", flush=True)
        except Exception as exc:
            print(f"  [DOWNLOAD CAPTURE WARN] {exc}", flush=True)

    def consume_verified(self, staging_pub_dir: Path, rec: dict[str, Any]) -> dict[str, Any] | None:
        while self.files:
            fp, src_url = self.files.pop()
            try:
                data = fp.read_bytes() if fp.is_file() else b""
            finally:
                fp.unlink(missing_ok=True)
            ok, pg, vm, vn, saved_fp, _ = save_verified_pdf(data, staging_pub_dir, rec)
            if ok:
                return {"status": "success", "staging_pdf": saved_fp, "source_url": src_url,
                        "pages": pg, "verify_method": vm, "version_note": vn}
        return None


def fetch_paper_via_page(
    page: Any,
    rec: dict[str, Any],
    staging_pub_dir: Path,
    convert_url,
    rate_markers: tuple[str, ...],
    cooldown_sec: int,
    interactive_probe: bool = False,
) -> dict[str, Any]:
    """Open paper landing page in visible browser, pause on gates, and download/verify PDF."""
    doi = norm_doi(rec.get("doi"))
    target = rec.get("canon_url") or rec.get("url") or (f"https://doi.org/{doi}" if doi else "")
    if not target:
        return {"status": "failed", "fail_stage": "no_online_pdf_found", "fail_reason": "Missing DOI and URL"}
    cap = DownloadCapture(staging_pub_dir / "_dl_tmp")
    if hasattr(page, "on"):
        page.on("download", cap.on_download)
    try:
        try:
            page.goto(convert_url(target), wait_until="domcontentloaded", timeout=45000)
        except Exception as _nav_exc:
            _m = str(_nav_exc).lower()
            if "interrupted by another navigation" not in _m and "net::err_aborted" not in _m:
                raise
        time.sleep(1.5)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        for _ in range(3):
            hit = cap.consume_verified(staging_pub_dir, rec)
            if hit:
                return hit
            html = page.content()
            gate = detect_gate(page.url, html, rate_markers)
            if gate == "rate_limit":
                print(f"[COOLDOWN] WebVPN rate limit detected; sleeping {cooldown_sec // 60} min...", flush=True)
                time.sleep(cooldown_sec)
                page.reload(wait_until="domcontentloaded", timeout=45000)
                continue
            if gate in ("challenge", "login"):
                act = pause_for_human(f"Detected {gate} gate for {rec['uid']} ({doi or rec.get('title','')[:40]})", page.url)
                hit = cap.consume_verified(staging_pub_dir, rec)
                if hit:
                    return hit
                if act == "n":
                    return {"status": "failed", "fail_stage": "institution_no_subscription", "fail_reason": "User confirmed no subscription"}
                if act == "s":
                    return {"status": "deferred", "fail_stage": "site_403_or_challenge", "fail_reason": f"User deferred at {gate}"}
                time.sleep(1.0)
                continue
            break
        else:
            return {"status": "deferred", "fail_stage": "site_403_or_challenge", "fail_reason": "Gate still active after retries"}

        cands = extract_pdf_urls(page.content(), page.url, doi)
        for pu in cands:
            try:
                resp = page.request.get(convert_url(pu), timeout=35000)
                ok, pg, vm, vn, fp, err = save_verified_pdf(resp.body(), staging_pub_dir, rec)
                if ok:
                    return {"status": "success", "staging_pdf": fp, "source_url": pu, "pages": pg, "verify_method": vm, "version_note": vn}
            except Exception:
                continue
        if interactive_probe:
            act = input(
                f"  [PROBE {rec['uid']}] Auto PDF extract missed. You may click Download PDF in browser then press [Enter], "
                "or type [n]o-sub (institution shown) / [c]ampus-not-recognized / [d]efer: "
            ).strip().lower()
            hit = cap.consume_verified(staging_pub_dir, rec)
            if hit:
                return hit
            if act == "n":
                return {"status": "failed", "fail_stage": "institution_no_subscription", "fail_reason": "Human probe confirmed no subscription"}
            if act == "c":
                return {"status": "failed", "fail_stage": "campus_not_recognized", "fail_reason": "Human probe confirmed campus identity not recognized"}
        return {"status": "deferred", "fail_stage": "pdf_entry_unrecognized", "fail_reason": f"No verified PDF from {len(cands)} candidate(s)"}
    finally:
        if hasattr(page, "remove_listener"):
            try:
                page.remove_listener("download", cap.on_download)
            except Exception:
                pass


def _record_outcome(led: Ledger | None, bucket: str, mode: str, rec: dict[str, Any], res: dict[str, Any]) -> None:
    ts = _now_iso()
    if not led:
        return
    if res["status"] == "success":
        led.record_rescue({
            "uid": rec["uid"], "doi": norm_doi(rec.get("doi")), "title": rec.get("title", ""),
            "group": rec.get("group", ""), "cite_key": rec.get("cite_key", ""),
            "publisher": rec.get("publisher") or "Other",
            "bucket": bucket, "wave": bucket, "source": f"InteractiveBrowser({mode})",
            "staging_pdf": res["staging_pdf"], "pdf_path": res["staging_pdf"],
            "source_url": res.get("source_url", ""), "pages": res["pages"],
            "verify_method": res["verify_method"], "version_note": res["version_note"], "ts": ts,
        })
    led.record_attempt({
        "uid": rec["uid"], "cite_key": rec.get("cite_key", ""), "doi": norm_doi(rec.get("doi")),
        "bucket": bucket, "wave": bucket, "channel": f"interactive_browser_{mode}",
        "status": res["status"], "fail_stage": res.get("fail_stage", ""),
        "fail_reason": res.get("fail_reason", ""), "pages": res.get("pages", 0), "ts": ts,
    })


def load_queue(args: argparse.Namespace, led: Ledger | None) -> list[dict[str, Any]]:
    if args.queue:
        recs = json.loads(Path(args.queue).read_text(encoding="utf-8"))
    elif led:
        recs = led.next_queue(args.bucket)
    else:
        raise ValueError("Provide either --queue or --state-dir")
    if args.publisher:
        want = args.publisher.strip().lower()
        recs = [r for r in recs if (r.get("publisher") or "Other").strip().lower() == want]
    excl = getattr(args, "exclude_publisher", "") or ""
    if excl:
        bad = {x.strip().lower() for x in excl.split(",") if x.strip()}
        recs = [r for r in recs if (r.get("publisher") or "Other").strip().lower() not in bad]
    return recs


def group_by_publisher(recs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    by_pub: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in recs:
        by_pub[r.get("publisher") or "Other"].append(r)
    return dict(sorted(by_pub.items(), key=lambda kv: (-len(kv[1]), kv[0])))


def run_interactive(args: argparse.Namespace) -> dict[str, Any]:
    preset = load_preset(args.preset) if args.preset and Path(args.preset).is_file() else {}
    net = preset.get("network", {})
    pacing = preset.get("pacing", {})
    bp = pacing.get("interactive_browser", {})
    dmin = float(args.delay_min if args.delay_min is not None else bp.get("delay_min_sec", 12.0))
    dmax = max(dmin, float(args.delay_max if args.delay_max is not None else bp.get("delay_max_sec", 25.0)))
    min_host = float(args.min_host_interval if args.min_host_interval is not None else bp.get("min_host_interval_sec", 40.0))
    breather_n = max(1, int(args.breather_every if args.breather_every is not None else bp.get("breather_every", 15)))
    breather_sec = int(args.breather_sec if args.breather_sec is not None else bp.get("breather_sec", 180))
    daily_cap = int(args.daily_cap if args.daily_cap is not None else pacing.get("daily_institutional_cap", 250))
    pub_cap = int(args.max_per_publisher_day if args.max_per_publisher_day is not None else pacing.get("max_per_publisher_per_day", 45))
    run_cap = int(args.max_per_run if args.max_per_run is not None else pacing.get("max_per_run", 60))

    rate_markers = tuple(net.get("webvpn_rate_limit_markers", DEFAULT_RATE_LIMIT_MARKERS))
    webvpn_base = (args.webvpn_base or net.get("webvpn_base_url", "")).strip().rstrip("/")
    cooldown_sec = int(net.get("webvpn_cooldown_check_sec", 1800))
    led = Ledger(args.state_dir) if args.state_dir else None
    done_uids = led.rescued_uids() if led else set()
    usage = led.today_institutional_usage() if led else {"total_rescued": 0, "by_publisher": {}}
    today_total = int(usage["total_rescued"])
    today_pub = defaultdict(int, usage["by_publisher"])
    recs = [r for r in load_queue(args, led) if r.get("uid") not in done_uids and r.get("uid") == r.get("canonical_uid", r.get("uid"))]
    grouped = group_by_publisher(recs)

    if args.dry_run:
        return {
            "dry_run": True, "bucket": args.bucket, "mode": args.mode, "total": len(recs),
            "publishers": {k: len(v) for k, v in grouped.items()}, "today_usage": usage,
            "limits": {"daily_cap": daily_cap, "max_per_publisher_day": pub_cap, "max_per_run": run_cap,
                       "delay_min": dmin, "delay_max": dmax, "min_host_interval": min_host},
        }

    from scansci_pdf.config import load_config
    cfg = load_config()
    convert_url = build_url_converter(args.mode, webvpn_base)
    profile_dir = Path(args.profile_dir) if args.profile_dir else (
        Path(args.state_dir).parent / "_browser_profile" if args.state_dir else Path.home() / ".scansci-pdf" / "interactive-profile"
    )
    stats = {"ok": 0, "failed": 0, "deferred": 0, "quota_stopped": False}
    approved_pool: list[dict[str, Any]] = []
    last_pub_at: dict[str, float] = {}
    ctx = launch_visible_context(profile_dir, config=cfg)
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        for pub, pub_recs in grouped.items():
            if today_total >= daily_cap or stats["ok"] >= run_cap:
                stats["quota_stopped"] = True
                break
            if today_pub[pub] >= pub_cap:
                print(f"\n[QUOTA SKIP] {pub} reached daily publisher cap ({today_pub[pub]}/{pub_cap}).", flush=True)
                continue
            pub_dir = Path(args.staging_dir) / safe_filename_part(pub)
            print(f"\n=== Probe Publisher: {pub} ({len(pub_recs)} papers) ===", flush=True)
            probe_n = min(args.probe_count, len(pub_recs))
            for rec in pub_recs[:probe_n]:
                res = fetch_paper_via_page(page, rec, pub_dir, convert_url, rate_markers, cooldown_sec, interactive_probe=True)
                last_pub_at[pub] = time.monotonic()
                _record_outcome(led, args.bucket, args.mode, rec, res)
                if res["status"] == "success":
                    stats["ok"] += 1
                    today_total += 1
                    today_pub[pub] += 1
                else:
                    stats[res["status"]] += 1
                time.sleep(random.uniform(dmin, dmax))
            rest = pub_recs[probe_n:]
            if not rest or args.probe_only:
                continue
            dec = input(
                f"  [{pub}] Probe done ({probe_n}/{len(pub_recs)}). Remaining {len(rest)}: "
                "[c]ontinue (add to interleaved gentle harvest) / [n]o-sub / [r]oute campus_not_recognized / [d]efer: "
            ).strip().lower()
            if dec == "n":
                for rec in rest:
                    _record_outcome(led, args.bucket, args.mode, rec, {"status": "failed", "fail_stage": "institution_no_subscription", "fail_reason": f"{pub} human probe confirmed no subscription"})
                    stats["failed"] += 1
            elif dec == "r":
                for rec in rest:
                    _record_outcome(led, args.bucket, args.mode, rec, {"status": "failed", "fail_stage": "campus_not_recognized", "fail_reason": f"{pub} human probe: campus not recognized"})
                    stats["failed"] += 1
            elif dec == "c":
                approved_pool.extend(rest)
            else:
                for rec in rest:
                    _record_outcome(led, args.bucket, args.mode, rec, {"status": "deferred", "fail_stage": "site_403_or_challenge", "fail_reason": f"{pub} human probe deferred"})
                    stats["deferred"] += 1

        # Interleaved gentle harvest across all approved publishers
        harvest_done = 0
        for rec in interleave_by_publisher(approved_pool):
            pub = rec.get("publisher") or "Other"
            if today_total >= daily_cap or stats["ok"] >= run_cap:
                stats["quota_stopped"] = True
                print(f"[QUOTA STOP] Reached gentle cap (run_ok={stats['ok']}/{run_cap}, today={today_total}/{daily_cap}).", flush=True)
                break
            if today_pub[pub] >= pub_cap:
                continue
            if pub in last_pub_at and min_host > 0:
                wait = min_host - (time.monotonic() - last_pub_at[pub])
                if wait > 0:
                    time.sleep(wait)
            pub_dir = Path(args.staging_dir) / safe_filename_part(pub)
            res = fetch_paper_via_page(page, rec, pub_dir, convert_url, rate_markers, cooldown_sec, interactive_probe=False)
            last_pub_at[pub] = time.monotonic()
            _record_outcome(led, args.bucket, args.mode, rec, res)
            if res["status"] == "success":
                stats["ok"] += 1
                today_total += 1
                today_pub[pub] += 1
            else:
                stats[res["status"]] += 1
            harvest_done += 1
            if harvest_done % breather_n == 0 and breather_sec > 0:
                print(f"[BROWSER BREATHER] {harvest_done} harvested; resting {breather_sec}s...", flush=True)
                time.sleep(breather_sec)
            else:
                time.sleep(random.uniform(dmin, dmax))
    except Exception as exc:
        if "has been closed" in str(exc).lower():
            print("\n[BROWSER CLOSED] 浏览器窗口被关闭或崩溃；本轮已完成的篇目结果已写入账本。", flush=True)
            print("  重新运行同一命令即可继续（未完成的篇目会重新处理）。", flush=True)
        else:
            raise
    finally:
        try:
            ctx.close()
        except Exception:
            pass
    return {"bucket": args.bucket, "mode": args.mode, "today_total": today_total, **stats}


def main() -> None:
    ap = argparse.ArgumentParser(description="Visible browser human-in-the-loop probe & gentle interleaved harvester.")
    ap.add_argument("--state-dir", default="", help="Workspace _state/ directory (reads queue & writes ledger)")
    ap.add_argument("--queue", default="", help="Optional explicit JSON queue file")
    ap.add_argument("--bucket", default="CF_PENDING", help="Target bucket name (e.g., CF_PENDING, B3, B4)")
    ap.add_argument("--mode", choices=("direct", "webvpn"), default="direct")
    ap.add_argument("--staging-dir", required=True, help="Staging directory for verified PDFs")
    ap.add_argument("--publisher", default="", help="Filter to a single publisher name")
    ap.add_argument("--exclude-publisher", default="", help="Comma-separated publisher names to skip (e.g. Elsevier)")
    ap.add_argument("--preset", default="", help="Optional local preset JSON (e.g., presets/my_school.local.json)")
    ap.add_argument("--webvpn-base", default="", help="Optional WebVPN gateway base URL")
    ap.add_argument("--profile-dir", default="", help="Persistent browser profile directory")
    ap.add_argument("--probe-count", type=int, default=2, help="Probe papers per publisher before confirmation")
    ap.add_argument("--delay-min", type=float, default=None, help="Min pacing seconds (default: 12.0)")
    ap.add_argument("--delay-max", type=float, default=None, help="Max pacing seconds (default: 25.0)")
    ap.add_argument("--min-host-interval", type=float, default=None, help="Min seconds between hits to same publisher (default: 40.0)")
    ap.add_argument("--breather-every", type=int, default=None, help="Rest after N harvested papers (default: 15)")
    ap.add_argument("--breather-sec", type=int, default=None, help="Breather pause seconds (default: 180)")
    ap.add_argument("--daily-cap", type=int, default=None, help="Daily institutional cap (default: 250)")
    ap.add_argument("--max-per-publisher-day", type=int, default=None, help="Per-publisher daily cap (default: 45)")
    ap.add_argument("--max-per-run", type=int, default=None, help="Max rescued per session run (default: 60)")
    ap.add_argument("--probe-only", action="store_true", help="Only run probe papers per publisher")
    ap.add_argument("--dry-run", action="store_true", help="Inspect queue, grouping & quotas without launching browser")
    print(json.dumps(run_interactive(ap.parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
