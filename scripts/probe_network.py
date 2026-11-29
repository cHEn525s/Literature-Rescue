"""10-second network, EasyConnect/Campus-IP, and real Elsevier API full-text probe.

Avoids the false-positive HEAD + OA-COVID sample trap by testing actual
`fetch_pdf()` (view=FULL -> main.pdf EID) against a real paywalled DOI.
"""

from __future__ import annotations

import argparse
import json
import sys
import requests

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
    ap = argparse.ArgumentParser(description="Diagnose egress IP, EasyConnect/Elsevier full-text API, and WebVPN.")
    ap.add_argument("--elsevier-doi", default="10.1016/j.jss.2026.05.002", help="Non-OA subscribed Elsevier DOI")
    ap.add_argument("--skip-webvpn", action="store_true")
    args = ap.parse_args()
    report = {
        "egress": check_egress_ip(),
        "elsevier_real_fulltext": check_elsevier_real(args.elsevier_doi),
    }
    if not args.skip_webvpn:
        report["webvpn"] = check_webvpn_cookie()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["elsevier_real_fulltext"].get("status") == "FULL_TEXT_ENTITLED":
        print("\n[OK] 校园网/EasyConnect 出口已生效：Elsevier API 极速通道可用（1-2s/篇）。", file=sys.stderr)

if __name__ == "__main__":
    main()
