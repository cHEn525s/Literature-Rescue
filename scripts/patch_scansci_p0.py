"""Idempotent config hygiene & legacy patch restore helper for local `scansci-pdf`.

Trim dead Sci-Hub mirrors to 4 live ones, disable Tor, and set safe pacing defaults.
Retains `--restore` to revert historical `browser_login.py` / `sources/instsci.py` backups if present.
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

def locate_pkg() -> Path:
    import scansci_pdf
    return Path(scansci_pdf.__file__).resolve().parent

def _backup_path(p: Path) -> Path:
    return p.with_suffix(p.suffix + ".lit_rescue_bak")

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
    ap = argparse.ArgumentParser(description="Apply config hygiene or restore legacy backups for local scansci-pdf.")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Preview config hygiene changes without editing files")
    mode.add_argument("--apply", action="store_true", help="Apply safe scansci-pdf config hygiene")
    mode.add_argument("--restore", action="store_true", help="Restore original backed-up files if present")
    ap.add_argument("--fix-config", action="store_true", help="Accepted for compatibility (config hygiene always runs with --apply/--dry-run)")
    args = ap.parse_args()

    if args.restore:
        pkg = locate_pkg()
        print("Restored:", restore_backups(pkg))
        return
    print("  P0-0 config hygiene   :", fix_config(dry_run=args.dry_run))

if __name__ == "__main__":
    main()

