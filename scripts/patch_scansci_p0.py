"""Idempotent, backup-safe P0 patcher for local `scansci-pdf` installation.

Patches three verified real-world issues (all under MIT license):
  P0-1 (browser_login.py): Detect `wengine_vpn_ticket*` cookie & inspect all browser tabs.
  P0-2 (sources/instsci.py): Respect configurable delay (5.5-9.0s), detect WrdVPN
       `limited.png` / "没有权限访问该资源" soft-ban, avoid extra doi.org hop, and
       remove duplicate `_try_carsi` browser call.
  P0-0 (--fix-config): Trim dead Sci-Hub mirrors to 4 live ones & set safe defaults.
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

PATCH_MARK = "# [lit-rescue-kit P0]"

def locate_pkg() -> Path:
    import scansci_pdf
    return Path(scansci_pdf.__file__).resolve().parent

def _backup_path(p: Path) -> Path:
    return p.with_suffix(p.suffix + ".lit_rescue_bak")

def _apply_replace(path: Path, old: str, new: str, dry_run: bool) -> str:
    txt = path.read_text(encoding="utf-8")
    if PATCH_MARK in txt:
        return "ALREADY_PATCHED"
    if old not in txt:
        return "TARGET_NOT_FOUND"
    if dry_run:
        return "WOULD_PATCH"
    bak = _backup_path(path)
    if not bak.exists():
        shutil.copy2(path, bak)
    path.write_text(txt.replace(old, new, 1), encoding="utf-8")
    return "PATCHED"

def patch_browser_login(pkg: Path, dry_run: bool) -> str:
    p = pkg / "browser_login.py"
    old = """            cookies = context.cookies()
            if base_host and base_host in cur and ("/https/" in cur or "/http/" in cur) and len(cookies) >= 1:
                return True
            return len(cookies) > 3"""
    new = f"""            {PATCH_MARK}
            cookies = context.cookies()
            has_ticket = any("wengine_vpn_ticket" in (c.get("name") or "").lower() for c in cookies)
            if base_host and base_host in cur and has_ticket:
                return True
            for pg in getattr(context, "pages", [page]):
                u = (getattr(pg, "url", "") or "").lower()
                if base_host and base_host in u and ("/https/" in u or "/http/" in u) and len(cookies) >= 1:
                    return True
            return len(cookies) > 3"""
    return _apply_replace(p, old, new, dry_run)

def patch_instsci(pkg: Path, dry_run: bool) -> str:
    p = pkg / "sources" / "instsci.py"
    txt = p.read_text(encoding="utf-8")
    if PATCH_MARK in txt:
        return "ALREADY_PATCHED"
    old_delay = """_INSTSCI_DELAY_MIN = 2.0
_INSTSCI_DELAY_MAX = 5.0"""
    new_delay = f"""{PATCH_MARK}
_INSTSCI_DELAY_MIN = 5.5
_INSTSCI_DELAY_MAX = 9.0"""
    old_carsi = """        # Fallback to browser download
        log.info(f"   [CARSI] Trying browser download for {doi}...")
        result = client.download_via_browser(doi, resolved_url, output_path)
        if result:
            return result"""
    old_doi = '        doi_url = f"https://doi.org/{doi}"\n        resp = _fetch_via_webvpn(doi_url, config, stream=True)'
    new_doi = '        doi_url = resolved_url or f"https://doi.org/{doi}"\n        resp = _fetch_via_webvpn(doi_url, config, stream=True)'
    old_cf = '        # Check for Cloudflare block'
    new_cf = '        if "limited.png" in html_str[:4000] or "没有权限访问该资源" in html_str[:4000]:\n            log.warning("   [WebVPN] Rate limited (limited.png); aborting request for cooldown")\n            return None\n        # Check for Cloudflare block'
    if old_delay not in txt:
        return "TARGET_NOT_FOUND"
    if dry_run:
        return "WOULD_PATCH"
    bak = _backup_path(p)
    if not bak.exists():
        shutil.copy2(p, bak)
    txt = txt.replace(old_delay, new_delay, 1)
    if old_doi in txt:
        txt = txt.replace(old_doi, new_doi, 1)
    if old_cf in txt:
        txt = txt.replace(old_cf, new_cf, 1)
    if old_carsi in txt:
        txt = txt.replace(old_carsi, "        # duplicate CARSI retry removed by lit-rescue-kit P0", 1)
    p.write_text(txt, encoding="utf-8")
    return "PATCHED"

def restore_backups(pkg: Path) -> list[str]:
    restored = []
    for rel in ("browser_login.py", "sources/instsci.py"):
        p = pkg / rel
        bak = _backup_path(p)
        if bak.exists():
            shutil.copy2(bak, p)
            restored.append(rel)
    return restored

def fix_config(dry_run: bool) -> dict[str, object]:
    from scansci_pdf.config import load_config, save_config
    cfg = load_config()
    updates = {
        "scihub_domains": [
            "https://sci-hub.vg", "https://sci-hub.st",
            "https://sci-hub.al", "https://sci-hub.ee",
        ],
        "use_tor_for_scihub": False,
        "institutional_workers": 1,
        "request_delay_min": 5.5,
        "request_delay_max": 9.0,
        "fixed_request_delay_enabled": True,
    }
    if not dry_run:
        cfg.update(updates)
        save_config(cfg)
    return {"mode": "dry_run" if dry_run else "applied", "updates": updates}

def main() -> None:
    ap = argparse.ArgumentParser(description="Apply or restore P0 patches for local scansci-pdf.")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Preview patch status without editing files")
    mode.add_argument("--apply", action="store_true", help="Backup originals and apply P0 patches")
    mode.add_argument("--restore", action="store_true", help="Restore original backed-up files")
    ap.add_argument("--fix-config", action="store_true", help="Also apply safe scansci-pdf config hygiene")
    args = ap.parse_args()

    pkg = locate_pkg()
    if args.restore:
        print("Restored:", restore_backups(pkg))
        return
    print(f"scansci_pdf package: {pkg}")
    print("  P0-1 browser_login.py :", patch_browser_login(pkg, dry_run=args.dry_run))
    print("  P0-2 sources/instsci.py:", patch_instsci(pkg, dry_run=args.dry_run))
    if args.fix_config:
        print("  P0-0 config hygiene   :", fix_config(dry_run=args.dry_run))

if __name__ == "__main__":
    main()

