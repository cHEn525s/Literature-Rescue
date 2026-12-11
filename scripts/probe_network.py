"""10-second network, Campus/EasyConnect split-tunnel, and Elsevier API full-text probe.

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

def _extract_preset_markers(preset_path: str) -> list[str]:
    p = Path(preset_path) if preset_path else (Path(__file__).resolve().parent.parent / "presets" / "my_school.local.json")
    if not p.is_file():
        return []
    try:
        data = load_preset(p)
    except Exception:
        return []
    markers: list[str] = []
    for k in ("school_name", "school_name_en"):
        v = str(data.get(k) or "").strip()
        if v and "填写你的高校" not in v and "your university" not in v.lower():
            markers.append(v)
    return markers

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
            "recommended_stage_b": "B1 -> B2 (2-paper probe) -> B3 (CARSI) / BROWSER_PENDING (ego-browser)",
        }
    if elsevier_ok:
        return {
            "mode": "SPLIT_TUNNEL_ELSEVIER_ONLY",
            "recognized_publishers": recognized,
            "campus_egress": edu_egress,
            "recommended_stage_b": "B1 (Elsevier API) -> B3 (CARSI) / BROWSER_PENDING (ego-browser); avoid blind B2 HTTP runs for non-whitelisted publishers",
        }
    return {
        "mode": "OFF_CAMPUS_OR_NO_ENTITLEMENT",
        "recognized_publishers": recognized,
        "campus_egress": edu_egress,
        "recommended_stage_b": "Ensure proxy/TUN is OFF and Campus Wi-Fi or EasyConnect is ON",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Diagnose egress IP, Campus/EasyConnect split-tunnel mode, and Elsevier API.")
    ap.add_argument("--elsevier-doi", default="10.1016/j.jss.2026.05.002", help="Non-OA subscribed Elsevier DOI")
    ap.add_argument("--preset", default="", help="Optional local preset JSON (defaults to presets/my_school.local.json if present)")
    ap.add_argument("--inst-marker", action="append", default=[], help="Optional institution name marker(s) for publisher page check")
    ap.add_argument("--skip-publishers", action="store_true", help="Skip multi-publisher split-tunnel probe")
    args = ap.parse_args()

    markers = [*_extract_preset_markers(args.preset), *args.inst_marker]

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
    print(json.dumps(report, ensure_ascii=False, indent=2))
    mode = verdict["mode"]
    if mode == "FULL_CAMPUS":
        print("\n[OK] FULL_CAMPUS: 全局校园网/EasyConnect 出口已生效，可按 B1 -> B2 -> B3 / BROWSER_PENDING 顺序推进。", file=sys.stderr)
    elif mode == "SPLIT_TUNNEL_ELSEVIER_ONLY":
        print("\n[WARN] SPLIT_TUNNEL_ELSEVIER_ONLY: 仅 Elsevier API 命中校园分流，非白名单出版商仍为校外出口！建议跑完 B1 后直奔 B3 CARSI / BROWSER_PENDING（ego-browser），严禁将未识别页误判为无订阅。", file=sys.stderr)
    else:
        print("\n[INFO] OFF_CAMPUS_OR_NO_ENTITLEMENT: 未检测到校园网全文权限，请确认退出代理/TUN 并连接校园内网或 EasyConnect。", file=sys.stderr)

if __name__ == "__main__":
    main()
