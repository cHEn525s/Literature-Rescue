"""10-second network, Campus/Split-Tunnel, Elsevier API full-text, and WebVPN probe.

Distinguishes FULL_CAMPUS vs SPLIT_TUNNEL_ELSEVIER_ONLY vs OFF_CAMPUS_OR_NO_ENTITLEMENT
so B2 never mislabels split-tunnel off-campus hits as `institution_no_subscription`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
import requests

from common import load_preset

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
PUBLISHER_PROBES: tuple[tuple[str, str], ...] = (
    ("springer", "https://link.springer.com/"),
    ("nature", "https://www.nature.com/"),
    ("oup", "https://academic.oup.com/"),
)
_GENERIC_INST_RES = (
    re.compile(r"access\s+provided\s+by\s+[a-z0-9\u4e00-\u9fff]", re.I),
    re.compile(r'"institution(?:name|Name)"\s*:\s*"[^"]{3,}"'),
    re.compile(r'class=["\'][^"\']*institution-name[^"\']*["\'][^>]*>\s*[^<\s]{3,}', re.I),
    re.compile(r'data-test=["\']institution-name["\'][^>]*>\s*[^<\s]{3,}', re.I),
)
_CF_MARKERS = ("just a moment", "cf-challenge", "verify you are human", "challenge-platform")
_EDU_EGRESS_RE = re.compile(r"(教育网|cernet|university|college|academy|institute|\.edu\b)", re.I)
_ISP_EGRESS_RE = re.compile(r"(移动|联通|电信|宽带|chinamobile|chinanet|unicom)", re.I)

def check_egress_ip() -> dict[str, str]:
    s = requests.Session()
    s.trust_env = False
    out = {}
    for name, url in (("cn_ip", "https://myip.ipip.net"), ("global_ip", "https://ipinfo.io/json")):
        try:
            r = s.get(url, timeout=8)
            out[name] = r.text.strip()[:160]
        except Exception as e:
            out[name] = f"ERR:{e}"
    return out

def check_elsevier_real(doi: str) -> dict[str, object]:
    try:
        from scansci_pdf.config import load_config
        from scansci_pdf.sources.elsevier_api import fetch_pdf
        import pymupdf
    except Exception as e:
        return {"status": "import_error", "error": str(e)}
    cfg = load_config()
    key = (cfg.get("elsevier_api_key") or "").strip()
    if not key:
        return {"status": "no_api_key", "hint": "Run scansci-pdf elsevier-setup first"}
    pdf_bytes = fetch_pdf(doi, key, cfg.get("elsevier_insttoken", ""), cfg)
    if not pdf_bytes:
        return {"status": "not_entitled_or_off_campus", "doi": doi, "bytes": 0, "pages": 0}
    pages = pymupdf.open(stream=pdf_bytes, filetype="pdf").page_count
    verdict = "FULL_TEXT_ENTITLED" if pages >= 2 else "PREVIEW_ONLY_1PAGE"
    return {"status": verdict, "doi": doi, "bytes": len(pdf_bytes), "pages": pages}

def _extract_preset_hints(preset_path: str) -> tuple[list[str], str]:
    p = Path(preset_path) if preset_path else (Path(__file__).resolve().parent.parent / "presets" / "my_school.local.json")
    if not p.is_file():
        return [], ""
    try:
        data = load_preset(p)
    except Exception:
        return [], ""
    markers: list[str] = []
    for k in ("school_name", "school_name_en"):
        v = str(data.get(k) or "").strip()
        if v and "填写你的高校" not in v and "your university" not in v.lower():
            markers.append(v)
    webvpn = str((data.get("network") or {}).get("webvpn_base_url") or "").strip().rstrip("/")
    if "example.edu.cn" in webvpn.lower():
        webvpn = ""
    return markers, webvpn

def check_publisher_split_tunnel(inst_markers: list[str] | None = None) -> dict[str, dict[str, Any]]:
    markers = [m.strip() for m in (inst_markers or []) if m and m.strip()]
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8"})
    results: dict[str, dict[str, Any]] = {}
    for name, url in PUBLISHER_PROBES:
        try:
            r = s.get(url, timeout=(6, 10), allow_redirects=True)
            head = r.text[:45000]
            low = head.lower()
            if r.status_code == 403 or any(k in low for k in _CF_MARKERS):
                results[name] = {"status": "cf_or_403", "http_status": r.status_code}
                continue
            matched = next((m for m in markers if m.lower() in low), "")
            if not matched:
                for pat in _GENERIC_INST_RES:
                    m = pat.search(head)
                    if m:
                        matched = m.group(0)[:80]
                        break
            results[name] = {
                "status": "institution_recognized" if matched else "not_recognized",
                "http_status": r.status_code,
                **({"matched": matched} if matched else {}),
            }
        except Exception as e:
            results[name] = {"status": "error", "error": str(e)[:120]}
    return results

def check_webvpn_gateway(webvpn_base: str) -> dict[str, Any]:
    url = (webvpn_base or "").strip().rstrip("/")
    if not url:
        return {"url": "", "reachable": False, "status": "not_configured"}
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": UA})
    try:
        r = s.get(url, timeout=(6, 10), allow_redirects=True)
        return {"url": url, "reachable": r.status_code < 500, "http_status": r.status_code, "final_url": r.url[:160]}
    except Exception as e:
        return {"url": url, "reachable": False, "error": str(e)[:120]}

def is_campus_egress(egress: dict[str, str]) -> bool:
    blob = " ".join(str(v) for v in (egress or {}).values() if not str(v).startswith("ERR:"))
    return bool(_EDU_EGRESS_RE.search(blob)) and not bool(_ISP_EGRESS_RE.search(blob))

def classify_network_mode(
    egress: dict[str, str],
    elsevier: dict[str, Any],
    publishers: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    elsevier_ok = elsevier.get("status") == "FULL_TEXT_ENTITLED"
    recognized = [k for k, v in publishers.items() if v.get("status") == "institution_recognized"]
    checked_ok = [k for k, v in publishers.items() if v.get("status") in ("institution_recognized", "not_recognized")]
    edu_egress = is_campus_egress(egress)
    if recognized or (elsevier_ok and edu_egress and not (checked_ok and not recognized)):
        return {
            "mode": "FULL_CAMPUS",
            "recognized_publishers": recognized,
            "campus_egress": edu_egress,
            "recommended_stage_b": "B1 -> B2 (2-paper probe) -> B3 (CARSI) -> B4 (WebVPN/Browser)",
        }
    if elsevier_ok:
        return {
            "mode": "SPLIT_TUNNEL_ELSEVIER_ONLY",
            "recognized_publishers": recognized,
            "campus_egress": edu_egress,
            "recommended_stage_b": "B1 (Elsevier API) -> B3 (CARSI) / B4 (WebVPN or interactive browser); avoid blind B2 HTTP runs for non-whitelisted publishers",
        }
    return {
        "mode": "OFF_CAMPUS_OR_NO_ENTITLEMENT",
        "recognized_publishers": recognized,
        "campus_egress": edu_egress,
        "recommended_stage_b": "Ensure proxy/TUN is OFF and Campus/EasyConnect is ON, or use B3 (CARSI) / B4 (WebVPN)",
    }

def check_webvpn_cookie() -> dict[str, object]:
    try:
        from scansci_pdf.config import load_config
        from scansci_pdf.sources.instsci import instsci_cookie_path, session_status
    except Exception as e:
        return {"status": "import_error", "error": str(e)}
    cfg = load_config()
    cp = instsci_cookie_path(cfg)
    has_ticket = False
    if cp.exists():
        try:
            cs = json.loads(cp.read_text(encoding="utf-8"))
            has_ticket = any("ticket" in (c.get("name", "").lower()) for c in cs)
        except Exception:
            pass
    return {"cookie_exists": cp.exists(), "has_ticket_cookie": has_ticket, "session_status": session_status(cfg)}

def main() -> None:
    ap = argparse.ArgumentParser(description="Diagnose egress IP, Campus/Split-Tunnel mode, Elsevier API, and WebVPN.")
    ap.add_argument("--elsevier-doi", default="10.1016/j.jss.2026.05.002", help="Non-OA subscribed Elsevier DOI")
    ap.add_argument("--preset", default="", help="Optional local preset JSON (defaults to presets/my_school.local.json if present)")
    ap.add_argument("--webvpn-base", default="", help="Optional WebVPN gateway base URL for reachability check")
    ap.add_argument("--inst-marker", action="append", default=[], help="Optional institution name marker(s) for publisher page check")
    ap.add_argument("--skip-publishers", action="store_true", help="Skip multi-publisher split-tunnel probe")
    ap.add_argument("--skip-webvpn", action="store_true", help="Skip WebVPN cookie & gateway check")
    args = ap.parse_args()

    preset_markers, preset_webvpn = _extract_preset_hints(args.preset)
    markers = [*preset_markers, *args.inst_marker]
    webvpn_base = (args.webvpn_base or preset_webvpn).strip()

    egress = check_egress_ip()
    elsevier = check_elsevier_real(args.elsevier_doi)
    publishers = {} if args.skip_publishers else check_publisher_split_tunnel(markers)
    verdict = classify_network_mode(egress, elsevier, publishers)

    report: dict[str, Any] = {
        "network_verdict": verdict,
        "egress": egress,
        "elsevier_real_fulltext": elsevier,
        "publisher_split_tunnel": publishers,
    }
    if not args.skip_webvpn:
        report["webvpn_gateway"] = check_webvpn_gateway(webvpn_base)
        report["webvpn"] = check_webvpn_cookie()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    mode = verdict["mode"]
    if mode == "FULL_CAMPUS":
        print("\n[OK] FULL_CAMPUS: 全局校园网出口已生效，可按 B1 -> B2 -> B3 -> B4 顺序推进。", file=sys.stderr)
    elif mode == "SPLIT_TUNNEL_ELSEVIER_ONLY":
        print("\n[WARN] SPLIT_TUNNEL_ELSEVIER_ONLY: 仅 Elsevier API 命中校园分流，非白名单出版商仍为校外出口！建议跑完 B1 后直奔 B3 CARSI / B4 浏览器 WebVPN，严禁将未识别页误判为无订阅。", file=sys.stderr)
    else:
        print("\n[INFO] OFF_CAMPUS_OR_NO_ENTITLEMENT: 未检测到校园网全文权限，请确认退出代理/TUN 并连接校园网，或使用 B3/B4。", file=sys.stderr)

if __name__ == "__main__":
    main()
