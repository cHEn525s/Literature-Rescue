"""Global state ledger & DAG cross-bucket router (single source of truth).

Manages three files under a workspace `_state/` directory:
  - triage_master.json      : Master record list with `current_bucket` & `terminal`
  - rescued_registry.jsonl  : Append-only verified PDFs (locked once rescued)
  - attempt_log.jsonl       : Append-only chronological attempt log
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Any

from common import load_preset, norm_doi

INSTITUTIONAL_BUCKETS = frozenset({"B1", "B2", "B3", "B_AGG", "BROWSER_PENDING"})

TERMINAL_STAGES = frozenset({
    "no_online_pdf_found", "no_pdf_html_only", "no_doi_pmid_no_online_pdf",
    "doi_not_found_404",
})

CARSI_PREFIXES = frozenset({
    "10.1016", "10.1002", "10.1111", "10.1007", "10.1038",
    "10.1080", "10.1177", "10.1109", "10.1061",
})

PURE_OA_PREFIXES = frozenset({
    "10.3390",   # MDPI
    "10.3389",   # Frontiers
    "10.1371",   # PLOS
    "10.1186",   # BMC / SpringerOpen
    "10.1155",   # Hindawi
    "10.7554",   # eLife
    "10.7759",   # Cureus
    "10.1101",   # bioRxiv / medRxiv
    "10.48550",  # arXiv
})

def pure_oa_prefixes_from_preset(preset: dict[str, Any] | None) -> frozenset[str]:
    extra = ((preset or {}).get("channels") or {}).get("pure_oa_prefixes") or []
    return PURE_OA_PREFIXES | frozenset(str(x).strip().lower() for x in extra if str(x).strip())

def carsi_prefixes_from_preset(preset: dict[str, Any] | None) -> frozenset[str]:
    ch = (preset or {}).get("channels") or {}
    routing = ch.get("biomedical_prefix_routing") or {}
    if not routing:
        return CARSI_PREFIXES
    platforms = set(ch.get("carsi_platforms") or [])
    found = {
        str(pfx).strip().lower()
        for pfx, info in routing.items()
        if isinstance(info, dict) and info.get("carsi_key")
        and (not platforms or info["carsi_key"] in platforms)
    }
    return frozenset(found) if found else CARSI_PREFIXES

def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]

def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")

def prefix_of(doi: str) -> str:
    d = norm_doi(doi)
    return d.split("/", 1)[0] if "/" in d else ""

def interleave_by_publisher(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Round-robin interleave records across publishers to avoid consecutive same-host bursts."""
    buckets: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
    for r in recs:
        buckets[r.get("publisher") or "Other"].append(r)
    order = sorted(buckets.keys(), key=lambda k: (-len(buckets[k]), k))
    out: list[dict[str, Any]] = []
    while True:
        progressed = False
        for k in order:
            if buckets[k]:
                out.append(buckets[k].popleft())
                progressed = True
        if not progressed:
            break
    return out

def _journal_matches_keywords(journal: str, keywords: list[str]) -> bool:
    jl = re.sub(r"\s+", " ", (journal or "").strip().lower())
    if not jl:
        return False
    for raw in keywords or []:
        kw = str(raw).strip().lower()
        if not kw:
            continue
        if len(kw) <= 4:
            if jl == kw or jl.startswith((f"{kw}-", f"{kw}:", f"{kw} (", f"{kw}—")):
                return True
        elif re.search(rf"\b{re.escape(kw)}\b", jl):
            return True
    return False

def evaluate_holding(rec: dict[str, Any], preset: dict[str, Any] | None) -> dict[str, Any]:
    """Evaluate local library portal holdings from preset (zero hardcoded institution rules)."""
    default = {
        "holding_status": "unknown", "holding_portal": "",
        "recommended_portal": "", "skip_b2_direct": False,
    }
    portals = (preset or {}).get("library_portals") or {}
    if not portals:
        return default
    pfx = prefix_of(rec.get("doi") or "")
    year = int(rec.get("year") or 0)
    journal = str(rec.get("journal") or "")
    pubs = [p for p in (portals.get("publishers") or []) if isinstance(p, dict)]
    archs = [a for a in (portals.get("archives_and_backfiles") or []) if isinstance(a, dict)]

    matched = next((p for p in pubs if pfx and pfx in [str(x).lower() for x in (p.get("doi_prefixes") or [])]), None)
    if not matched and journal:
        matched = next((p for p in pubs if p.get("journal_keywords") and _journal_matches_keywords(journal, p["journal_keywords"])), None)
    if matched:
        st = str(matched.get("status") or "subscribed")
        key = str(matched.get("key") or "")
        ymin = int(matched.get("year_min") or 0)
        kws = matched.get("journal_keywords") or []
        if st == "trial_expired":
            return {"holding_status": "trial_expired", "holding_portal": key, "recommended_portal": "aggregator_or_doc_delivery", "skip_b2_direct": True}
        if ymin and 0 < year < ymin:
            return {"holding_status": "before_subscription_start", "holding_portal": key, "recommended_portal": "aggregator_or_doc_delivery", "skip_b2_direct": True}
        if st == "partial_subscribed" and kws and journal:
            if not _journal_matches_keywords(journal, kws):
                return {"holding_status": "not_in_subscribed_subset", "holding_portal": key, "recommended_portal": "aggregator_or_doc_delivery", "skip_b2_direct": True}
            return {"holding_status": "subscribed", "holding_portal": key, "recommended_portal": matched.get("playbook") or "campus_direct", "skip_b2_direct": False}
        return {"holding_status": st, "holding_portal": key, "recommended_portal": matched.get("playbook") or "campus_direct", "skip_b2_direct": False}

    arch = next((a for a in archs if pfx and pfx in [str(x).lower() for x in (a.get("doi_prefixes") or [])]), None)
    if arch:
        st = str(arch.get("status") or "backfile_only")
        key = str(arch.get("key") or "")
        ymax = int(arch.get("year_max") or 0)
        if st == "not_subscribed":
            return {"holding_status": "not_subscribed_direct", "holding_portal": key, "recommended_portal": "aggregator_or_doc_delivery", "skip_b2_direct": True}
        if ymax and 0 < year <= ymax:
            if st == "backfile_interlibrary_only":
                return {"holding_status": st, "holding_portal": key, "recommended_portal": "aggregator_or_doc_delivery", "skip_b2_direct": True}
            return {"holding_status": "backfile_in_range", "holding_portal": key, "recommended_portal": arch.get("playbook") or "nstl_archive", "skip_b2_direct": False}
        return {"holding_status": "not_subscribed_direct", "holding_portal": key, "recommended_portal": "aggregator_or_doc_delivery", "skip_b2_direct": True}
    return default

def assign_initial_bucket(rec: dict[str, Any], preset: dict[str, Any] | None = None) -> str:
    doi = norm_doi(rec.get("doi"))
    year = int(rec.get("year") or 0)
    if not doi:
        return "A3"
    pfx = prefix_of(doi)
    if rec.get("oa_hit") or pfx in pure_oa_prefixes_from_preset(preset):
        return "A1"
    if 0 < year <= 2022:
        return "A2"
    if pfx == "10.1016":
        return "B1"
    skip_b2 = rec.get("skip_b2_direct")
    if skip_b2 is None and preset:
        skip_b2 = evaluate_holding(rec, preset).get("skip_b2_direct", False)
    if skip_b2:
        return "B_AGG"
    return "B2"

def next_bucket_for_failure(
    rec: dict[str, Any],
    cur_bucket: str,
    fail_stage: str,
    preset: dict[str, Any] | None = None,
) -> tuple[str, bool]:
    """Return (next_bucket, is_terminal) enforcing strict DAG ordering & terminal gatekeeping."""
    doi = norm_doi(rec.get("doi"))
    pfx = prefix_of(doi)
    year = int(rec.get("year") or 0)
    carsi_pfx = carsi_prefixes_from_preset(preset)
    skip_b2 = rec.get("skip_b2_direct")
    if skip_b2 is None and preset:
        skip_b2 = evaluate_holding(rec, preset).get("skip_b2_direct", False)
    b2_or_agg = "B_AGG" if skip_b2 else "B2"

    if fail_stage in TERMINAL_STAGES:
        return cur_bucket, True
    if cur_bucket == "A1":
        if 0 < year <= 2022:
            return "A2", False
        return ("B1" if pfx == "10.1016" else b2_or_agg), False
    if cur_bucket == "A2":
        return ("B1" if pfx == "10.1016" else (b2_or_agg if doi else "A3")), False
    if cur_bucket == "A3":
        if fail_stage == "a3_public_miss_needs_aggregator" and str(rec.get("title") or "").strip():
            return "B_AGG", False
        return "A3", True
    if cur_bucket == "B1":
        if fail_stage == "institution_no_subscription":
            return "B3", False
        return "B1", False
    if cur_bucket == "B2":
        if fail_stage == "institution_no_subscription":
            return "B2", True
        if fail_stage == "campus_not_recognized":
            return ("B3" if pfx in carsi_pfx else "BROWSER_PENDING"), False
        if fail_stage in ("site_403_cloudflare", "cloudflare_stop_loss_skipped", "site_403_or_challenge"):
            return ("B3" if pfx in carsi_pfx else "BROWSER_PENDING"), False
        return ("B3" if pfx in carsi_pfx else "BROWSER_PENDING"), False
    if cur_bucket == "B3":
        if fail_stage == "institution_no_subscription":
            return "B3", True
        if fail_stage in ("carsi_session_error", "rate_limited", "timeout"):
            return "B3", False
        return "BROWSER_PENDING", False
    if cur_bucket == "BROWSER_PENDING":
        if fail_stage in ("rate_limited", "timeout", "session_expired"):
            return "BROWSER_PENDING", False
        return "BROWSER_PENDING", True
    if cur_bucket == "B_AGG":
        if fail_stage in ("rate_limited", "timeout", "session_expired"):
            return "B_AGG", False
        return "B_AGG", True
    return cur_bucket, True

class Ledger:
    def __init__(self, state_dir: str | Path):
        self.dir = Path(state_dir)
        self.master_path = self.dir / "triage_master.json"
        self.rescued_path = self.dir / "rescued_registry.jsonl"
        self.attempts_path = self.dir / "attempt_log.jsonl"

    def load_master(self) -> list[dict[str, Any]]:
        return json.loads(self.master_path.read_text(encoding="utf-8"))

    def save_master(self, items: list[dict[str, Any]]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.master_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

    def rescued_uids(self) -> set[str]:
        return {r["uid"] for r in _read_jsonl(self.rescued_path) if r.get("uid")}

    def record_rescue(self, row: dict[str, Any]) -> None:
        _append_jsonl(self.rescued_path, row)

    def record_attempt(self, row: dict[str, Any]) -> None:
        _append_jsonl(self.attempts_path, row)

    def today_institutional_usage(self, today_str: str = "") -> dict[str, Any]:
        """Count today's rescued institutional PDFs (excludes OA A1 & grey A2) globally and per publisher."""
        day = today_str or datetime.datetime.now().astimezone().date().isoformat()
        pub_by_uid: dict[str, str] = {}
        if self.master_path.exists():
            for r in self.load_master():
                pub_by_uid[r["uid"]] = r.get("publisher") or "Other"
        total = 0
        by_pub: Counter[str] = Counter()
        for row in _read_jsonl(self.rescued_path):
            b = row.get("bucket") or row.get("wave") or ""
            ts = str(row.get("ts") or "")
            if b in INSTITUTIONAL_BUCKETS and ts.startswith(day):
                total += 1
                pub = row.get("publisher") or pub_by_uid.get(row.get("uid", ""), "Other")
                by_pub[pub] += 1
        return {"date": day, "total_rescued": total, "by_publisher": dict(by_pub)}

    def next_queue(self, bucket: str, canonical_only: bool = True) -> list[dict[str, Any]]:
        done = self.rescued_uids()
        out = []
        for rec in self.load_master():
            uid = rec["uid"]
            canon = rec.get("canonical_uid") or uid
            if canonical_only and uid != canon:
                continue
            if uid in done or canon in done or rec.get("terminal"):
                continue
            cur = rec.get("current_bucket") or assign_initial_bucket(rec)
            if cur == bucket:
                out.append(rec)
        return out

    def route_failures(self, from_bucket: str, preset: dict[str, Any] | None = None) -> dict[str, int]:
        done = self.rescued_uids()
        latest_in_bucket: dict[str, dict[str, Any]] = {}
        for a in _read_jsonl(self.attempts_path):
            uid = a.get("uid")
            bucket = a.get("bucket") or a.get("wave") or ""
            if uid and bucket == from_bucket:
                latest_in_bucket[uid] = a
        items = self.load_master()
        moved: Counter[str] = Counter()
        canon_updates: dict[str, tuple[str, bool]] = {}
        for rec in items:
            uid = rec["uid"]
            canon = rec.get("canonical_uid") or uid
            if uid != canon:
                continue
            if uid in done or rec.get("terminal"):
                continue
            cur = rec.get("current_bucket") or assign_initial_bucket(rec, preset)
            rec["current_bucket"] = cur
            if cur != from_bucket:
                continue
            att = latest_in_bucket.get(uid)
            if not att or att.get("status") != "failed":
                continue
            nxt, term = next_bucket_for_failure(rec, cur, att.get("fail_stage", ""), preset)
            rec["current_bucket"] = nxt
            rec["terminal"] = term
            canon_updates[uid] = (nxt, term)
            moved[f"{'TERM:' if term else ''}{nxt}"] += 1
        for rec in items:
            uid = rec["uid"]
            canon = rec.get("canonical_uid") or uid
            if uid != canon and canon in canon_updates:
                rec["current_bucket"], rec["terminal"] = canon_updates[canon]
        self.save_master(items)
        return dict(moved)

def preferred_python_exe(kit_root: Path | None = None) -> str:
    """Return best available Python 3.11+ path (workspace .venv -> ~/.scansci-pdf/venv -> sys.executable)."""
    root = kit_root or Path(__file__).resolve().parent.parent
    cands: list[Path] = []
    if os.name == "nt":
        cands.extend([
            root / ".venv" / "Scripts" / "python.exe",
            root.parent / ".venv" / "Scripts" / "python.exe",
            Path.home() / ".scansci-pdf" / "venv" / "Scripts" / "python.exe",
        ])
    else:
        cands.extend([
            root / ".venv" / "bin" / "python",
            root.parent / ".venv" / "bin" / "python",
            Path.home() / ".scansci-pdf" / "venv" / "bin" / "python",
        ])
    for c in cands:
        try:
            if c.is_file():
                return str(c)
        except OSError:
            continue
    return sys.executable


def write_handoff_to_stage_c(
    state_dir: Path,
    work_dir: Path | None = None,
    out_root: Path | None = None,
    manifest_path: Path | None = None,
    kit_root: Path | None = None,
) -> Path:
    sd = state_dir.resolve()
    wd = (work_dir or (sd.parent if sd.name == "_state" else sd)).resolve()
    kr = (kit_root or Path(__file__).resolve().parent.parent).resolve()
    mf = (manifest_path or (sd / "manifest.json")).resolve()
    deliver_out = (out_root or (wd / "deliver_final")).resolve()

    led = Ledger(sd)
    items = led.load_master() if led.master_path.is_file() else []
    canonical = [r for r in items if r["uid"] == r.get("canonical_uid", r["uid"])]
    rescued_rows = _read_jsonl(led.rescued_path)
    done = {r["uid"] for r in rescued_rows if r.get("uid")}
    by_src: Counter[str] = Counter()
    for row in rescued_rows:
        if row.get("uid"):
            by_src[str(row.get("bucket") or row.get("wave") or row.get("source") or "Other")] += 1
    rem_b: Counter[str] = Counter()
    for r in canonical:
        if r["uid"] not in done:
            k = f"TERM:{r.get('current_bucket', '?')}" if r.get("terminal") else (r.get("current_bucket") or "?")
            rem_b[k] += 1

    py_exe = preferred_python_exe(kr)
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    src_rows = "\n".join(f"| `{k}` | {v} |" for k, v in by_src.most_common()) or "| （无） | 0 |"
    rem_rows = "\n".join(f"| `{k}` | {v} |" for k, v in rem_b.most_common()) or "| （无剩余） | 0 |"
    mf_arg = f' --manifest "{mf}"' if mf.is_file() else ""
    mf_note = f"`{mf}`（已自动就绪）" if mf.is_file() else f"`{mf}`（未检测到，请先准备 manifest.json）"
    md = f"""# 阶段 C 封箱交付交接单（HANDOFF_TO_STAGE_C）

> 生成时间：{now} ｜ 工作目录：`{wd}` ｜ 账本目录：`{sd}` ｜ Manifest：{mf_note}

## 1. 阶段 A + B 累计战绩（唯一规范题录）
| 指标 | 篇数 |
|---|---:|
| 总原始记录（含跨目录重复） | {len(items)} |
| 唯一规范题录 | {len(canonical)} |
| 已验真入账 PDF | {len(done)} |
| 剩余未取得（含终态与暂缓） | {max(0, len(canonical) - len(done))} |

### 各桶 / 通道救回分布
| 桶 / 来源 | 已入账篇数 |
|---|---:|
{src_rows}

### 剩余未取得分布
| 桶 / 状态 | 篇数 |
|---|---:|
{rem_rows}

## 2. 阶段 C 纯本地离线交付与四等式验收命令（AGY / DSH / Codex 均可执行）
```powershell
& "{py_exe}" "{kr / 'scripts' / 'deliver_reconcile.py'}" --state-dir "{sd}"{mf_arg} --out-root "{deliver_out}" --strict-first-page
& "{py_exe}" "{kr / 'scripts' / 'deliver_reconcile.py'}" --verify-only --state-dir "{sd}"{mf_arg} --out-root "{deliver_out}" --strict-first-page
```

## 3. 复制给 AGY / DSH / Codex 的阶段 C 启动口令
```text
请先读取 {wd / 'HANDOFF_TO_STAGE_C.md'}，按照 literature-rescue-deliver 技能执行阶段 C 纯本地离线交付：
1. 对账本 {sd} 运行 deliver_reconcile.py（自动读取 manifest），输出 4 件套到独立新目录 {deliver_out}（原目录 0 修改）；
2. 运行 --verify-only --strict-first-page 做四等式双口径验收，只汇报各组 PASS/FAIL 汇总表与 final_reconciliation.csv 路径。
Python 解释器：{py_exe}
```
"""
    out = wd / "HANDOFF_TO_STAGE_C.md"
    out.write_text(md, encoding="utf-8")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Global state ledger & DAG bucket router.")
    ap.add_argument("--state-dir", required=True, help="Path to workspace _state/ directory")
    ap.add_argument("--preset", default="", help="Optional preset JSON for CARSI/holding routing")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("summary")
    p_q = sub.add_parser("next-queue")
    p_q.add_argument("--bucket", required=True)
    p_q.add_argument("--out", default="", help="Optional JSON output path")
    p_r = sub.add_parser("route-failures")
    p_r.add_argument("--from-bucket", required=True)
    p_hc = sub.add_parser("handoff-c", help="Generate HANDOFF_TO_STAGE_C.md for cross-agent Stage C delivery")
    p_hc.add_argument("--work-dir", default="", help="Workspace root (default: parent of _state)")
    p_hc.add_argument("--out-root", default="", help="Target Stage C delivery directory")
    p_hc.add_argument("--manifest", default="", help="Optional manifest JSON override")
    args = ap.parse_args()

    preset = load_preset(args.preset) if args.preset and Path(args.preset).is_file() else None
    led = Ledger(args.state_dir)
    if args.cmd == "summary":
        done = led.rescued_uids()
        items = led.load_master()
        canonical = [r for r in items if r["uid"] == r.get("canonical_uid", r["uid"])]
        by_b = Counter()
        for r in canonical:
            if r["uid"] in done:
                by_b["RESCUED"] += 1
            elif r.get("terminal"):
                by_b[f"TERM:{r.get('current_bucket', '?')}"] += 1
            else:
                by_b[r.get("current_bucket") or assign_initial_bucket(r, preset)] += 1
        print(json.dumps({
            "total": len(items), "canonical_unique": len(canonical),
            "rescued": len(done), "buckets": dict(by_b),
            "today_institutional": led.today_institutional_usage(),
        }, ensure_ascii=False, indent=2))
    elif args.cmd == "next-queue":
        q = led.next_queue(args.bucket)
        if args.out:
            Path(args.out).write_text(json.dumps(q, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"bucket": args.bucket, "count": len(q)}, ensure_ascii=False))
    elif args.cmd == "route-failures":
        print(json.dumps({"from": args.from_bucket, "routed": led.route_failures(args.from_bucket, preset)}, ensure_ascii=False, indent=2))
    elif args.cmd == "handoff-c":
        out = write_handoff_to_stage_c(
            Path(args.state_dir),
            work_dir=(Path(args.work_dir) if args.work_dir else None),
            out_root=(Path(args.out_root) if args.out_root else None),
            manifest_path=(Path(args.manifest) if args.manifest else None),
        )
        print(json.dumps({"handoff_file": str(out)}, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()

