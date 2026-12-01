"""One-command cross-agent installer & environment bootstrapper for Literature-Rescue.

Pure Python stdlib (no external deps). Auto-discovers Python 3.11+ (preferring
workspace `.venv` or `~/.scansci-pdf/venv`), verifies dependencies, initializes local
school preset, cleans legacy `lit-rescue-kit` installs, and registers skills/plugins
for Codex, DSH, Claude Code, and AGY.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_NAME = "literature-rescue"
LEGACY_PKG_NAMES = ("lit-rescue-kit",)
SKILLS = ("literature-rescue-triage", "literature-rescue-execute", "literature-rescue-deliver")
LEGACY_SKILLS = ("lit-rescue-triage", "lit-rescue-execute", "lit-rescue-deliver")
REQUIRED_PKGS = ("scansci_pdf", "pymupdf", "openpyxl", "requests")

def _probe_python(py_path: Path) -> dict[str, Any] | None:
    try:
        if not py_path.is_file() or "windowsapps" in str(py_path).lower():
            return None
    except OSError:
        return None
    code = (
        "import importlib, json, sys; "
        "pkgs=['scansci_pdf','pymupdf','openpyxl','requests']; "
        "ok={}; "
        "\nfor p in pkgs:\n"
        "  try:\n"
        "    m=importlib.import_module(p); ok[p]=getattr(m,'__version__','ok')\n"
        "  except Exception:\n"
        "    ok[p]=None\n"
        "print(json.dumps({'exe':sys.executable,'ver':list(sys.version_info[:3]),'pkgs':ok}))"
    )
    try:
        r = subprocess.run([str(py_path), "-c", code], capture_output=True, text=True, timeout=15)
        if r.returncode != 0 or not r.stdout.strip():
            return None
        info = json.loads(r.stdout.strip().splitlines()[-1])
        info["is_311_plus"] = tuple(info["ver"][:2]) >= (3, 11)
        info["missing"] = [k for k, v in info["pkgs"].items() if not v]
        return info
    except Exception:
        return None

def discover_python() -> dict[str, Any] | None:
    home = Path.home()
    cands: list[Path] = []
    if os.name == "nt":
        cands.extend([
            REPO_ROOT / ".venv" / "Scripts" / "python.exe",
            REPO_ROOT.parent / ".venv" / "Scripts" / "python.exe",
            home / ".scansci-pdf" / "venv" / "Scripts" / "python.exe",
        ])
        local_py = os.environ.get("LOCALAPPDATA", "")
        if local_py:
            for p in sorted(glob.glob(os.path.join(local_py, "Programs", "Python", "Python3*", "python.exe")), reverse=True):
                cands.append(Path(p))
    else:
        cands.extend([
            REPO_ROOT / ".venv" / "bin" / "python",
            REPO_ROOT.parent / ".venv" / "bin" / "python",
            home / ".scansci-pdf" / "venv" / "bin" / "python",
        ])
    cands.append(Path(sys.executable))

    seen: set[str] = set()
    best: dict[str, Any] | None = None
    for cp in cands:
        key = str(cp).lower()
        if key in seen:
            continue
        seen.add(key)
        info = _probe_python(cp)
        if not info or not info["is_311_plus"]:
            continue
        if not info["missing"]:
            return info
        if best is None or len(info["missing"]) < len(best["missing"]):
            best = info
    return best

def _runtime_note(py_exe: str) -> str:
    outside = False
    try:
        Path(py_exe).resolve().relative_to(REPO_ROOT.parent.resolve())
    except ValueError:
        outside = True
    sandbox_tip = (
        "\n> - 跨 Agent 沙箱提示：该解释器位于工作区外；在沙箱受限的 Agent（如 AGY）中执行需放行单条命令沙箱，或在工作区根目录下创建 `.venv` 即可沙箱内直跑。"
        if outside else ""
    )
    return (
        f"\n> **本机安装根目录**：`{REPO_ROOT}`\n"
        f"> - 脚本目录：`{REPO_ROOT / 'scripts'}`\n"
        f"> - 本地学校预设：`{REPO_ROOT / 'presets' / 'my_school.local.json'}`\n"
        f"> - 已验证 Python 3.11+ 解释器：`{py_exe}`{sandbox_tip}\n\n"
    )

def _inject_note(md_path: Path, note: str) -> None:
    txt = md_path.read_text(encoding="utf-8")
    txt = re.sub(r"\n> \*\*本机安装根目录\*\*：[\s\S]*?\n\n", "\n", txt, count=1)
    m = re.match(r"^(---\r?\n[\s\S]*?\r?\n---[ \t]*\r?\n)", txt)
    if m:
        md_path.write_text(m.group(1) + note + txt[m.end():], encoding="utf-8")

def detect_agents() -> dict[str, Path]:
    home = Path.home()
    found: dict[str, Path] = {}
    if (home / ".codex").is_dir(): found["codex"] = home / ".codex" / "skills"
    if (home / ".gemini" / "config").is_dir(): found["agy"] = home / ".gemini" / "config" / "plugins" / PKG_NAME
    if (home / ".claude").is_dir(): found["claude"] = home / ".claude" / "skills"
    if (home / ".dsh" / "profiles" / "desktop" / "package.json").is_file():
        found["dsh"] = home / ".dsh" / "profiles" / "desktop"
    return found

def install_skills_dir(dst_root: Path, note: str) -> list[str]:
    dst_root.mkdir(parents=True, exist_ok=True)
    for old_name in LEGACY_SKILLS:
        old_dst = dst_root / old_name
        if old_dst.exists(): shutil.rmtree(old_dst)
    installed = []
    for name in SKILLS:
        dst = dst_root / name
        if dst.exists(): shutil.rmtree(dst)
        shutil.copytree(REPO_ROOT / "skills" / name, dst)
        _inject_note(dst / "SKILL.md", note)
        installed.append(str(dst))
    return installed

def install_agy_plugin(dst: Path, note: str) -> str:
    for old_pkg in LEGACY_PKG_NAMES:
        old_dir = dst.parent / old_pkg
        if old_dir.exists() and old_dir != dst:
            shutil.rmtree(old_dir)
    if dst.exists(): shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    for fn in ("plugin.json", "README.md", "LICENSE"):
        shutil.copy2(REPO_ROOT / fn, dst / fn)
    for sub in ("skills", "scripts", "presets"):
        shutil.copytree(REPO_ROOT / sub, dst / sub)
    (dst / "rules").mkdir(exist_ok=True)
    (dst / "rules" / "AGENTS.md").write_text((REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8") + "\n" + note.strip() + "\n", encoding="utf-8")
    for name in SKILLS:
        _inject_note(dst / "skills" / name / "SKILL.md", note)
    return str(dst)

def install_dsh_bundle(profile_dir: Path) -> str:
    pkg_path = profile_dir / "package.json"
    pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    bundles = pkg.setdefault("dsh", {}).setdefault("profile", {}).setdefault("bundles", [])
    deps = pkg.setdefault("dependencies", {})
    pnpm_cjs = Path.home() / ".dsh" / "dsh-runtimes" / "dsh-primary-runtime" / "dependencies" / "pnpm" / "bin" / "pnpm.cjs"

    changed = False
    for old_pkg in LEGACY_PKG_NAMES:
        if old_pkg in bundles:
            bundles[:] = [b for b in bundles if b != old_pkg]
            changed = True
        if old_pkg in deps:
            deps.pop(old_pkg, None)
            changed = True
        old_nm = profile_dir / "node_modules" / old_pkg
        if old_nm.is_symlink() or old_nm.exists():
            try:
                old_nm.unlink() if old_nm.is_symlink() else shutil.rmtree(old_nm)
            except OSError:
                pass
    if changed:
        pkg_path.write_text(json.dumps(pkg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    link_spec = "link:" + str(REPO_ROOT).replace("\\", "/")
    nm_dst = profile_dir / "node_modules" / PKG_NAME
    if deps.get(PKG_NAME) != link_spec or not nm_dst.exists():
        bak = profile_dir / f"package.json.before-{PKG_NAME}.bak"
        if not bak.exists(): shutil.copy2(pkg_path, bak)
        linked_via_pnpm = False
        if pnpm_cjs.is_file():
            r = subprocess.run(
                ["node", str(pnpm_cjs), "--dir", str(profile_dir), "add", link_spec, "--offline"],
                capture_output=True, text=True,
            )
            linked_via_pnpm = (r.returncode == 0)
        if not linked_via_pnpm:
            # Fallback for zero-dependency local bundle when DSH profile has private registry deps
            nm_dst.parent.mkdir(parents=True, exist_ok=True)
            if nm_dst.is_symlink() or nm_dst.exists():
                nm_dst.unlink() if nm_dst.is_symlink() else shutil.rmtree(nm_dst)
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(nm_dst), str(REPO_ROOT)], check=True, capture_output=True)
            else:
                os.symlink(str(REPO_ROOT), str(nm_dst))
            deps[PKG_NAME] = link_spec
            pkg_path.write_text(json.dumps(pkg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        bundles = pkg.setdefault("dsh", {}).setdefault("profile", {}).setdefault("bundles", [])
    if PKG_NAME not in bundles:
        bundles.append(PKG_NAME)
        pkg_path.write_text(json.dumps(pkg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return "linked_and_registered (restart DSH to take effect)"

def main() -> None:
    ap = argparse.ArgumentParser(description="One-command bootstrapper for Literature-Rescue.")
    ap.add_argument("--check", action="store_true", help="Only inspect Python, deps, agents, and preset")
    ap.add_argument("--install", action="store_true", help="Install skills/plugins into detected agents")
    ap.add_argument("--install-deps", action="store_true", help="Install missing Python packages via pip")
    ap.add_argument("--apply-p0", action="store_true", help="Apply local scansci-pdf P0 patches and config hygiene")
    ap.add_argument("--agents", default="auto", help="auto or comma-separated subset of codex,agy,claude,dsh")
    args = ap.parse_args()

    py = discover_python()
    agents = detect_agents()
    preset = REPO_ROOT / "presets" / "my_school.local.json"
    report: dict[str, Any] = {"repo": str(REPO_ROOT), "python": py, "detected_agents": {k: str(v) for k, v in agents.items()}, "local_preset_exists": preset.is_file()}

    if args.check and not (args.install or args.install_deps or args.apply_p0):
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    if not py:
        print(json.dumps({**report, "error": "No Python 3.11+ found. Install Python 3.11+ or scansci-pdf first."}, ensure_ascii=False, indent=2))
        raise SystemExit(1)

    py_exe = py["exe"]
    if args.install_deps and py["missing"]:
        pip_names = {"scansci_pdf": "scansci-pdf", "pymupdf": "pymupdf", "openpyxl": "openpyxl", "requests": "requests"}
        to_inst = [pip_names[m] for m in py["missing"]]
        subprocess.run([py_exe, "-m", "pip", "install", "-U", *to_inst], check=True)
        py = discover_python() or py
        report["python"] = py

    if args.install:
        if not preset.exists():
            shutil.copy2(REPO_ROOT / "presets" / "university_biomedical.example.json", preset)
            report["local_preset_created"] = str(preset)
        note = _runtime_note(py_exe)
        chosen = list(agents.keys()) if args.agents == "auto" else [x.strip().lower() for x in args.agents.split(",") if x.strip()]
        done: dict[str, Any] = {}
        for ag in chosen:
            if ag not in agents: continue
            if ag in ("codex", "claude"): done[ag] = install_skills_dir(agents[ag], note)
            elif ag == "agy": done[ag] = install_agy_plugin(agents[ag], note)
            elif ag == "dsh": done[ag] = install_dsh_bundle(agents[ag])
        report["installed"] = done

    if args.apply_p0:
        r = subprocess.run([py_exe, str(REPO_ROOT / "scripts" / "patch_scansci_p0.py"), "--apply", "--fix-config"], capture_output=True, text=True)
        report["p0_patch"] = r.stdout.strip() or r.stderr.strip()

    print(json.dumps(report, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()

