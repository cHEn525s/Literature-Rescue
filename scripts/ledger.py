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
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Any

from common import norm_doi

INSTITUTIONAL_BUCKETS = frozenset({"B1", "B2", "B3", "B4", "CF_PENDING"})

TERMINAL_STAGES = frozenset({
    "no_online_pdf_found", "no_pdf_html_only", "no_doi_pmid_no_online_pdf",
    "doi_not_found_404",
})

CARSI_PREFIXES = frozenset({
    "10.1016", "10.1002", "10.1111", "10.1007", "10.1038",
    "10.1080", "10.1177", "10.1109", "10.1061",
})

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

def assign_initial_bucket(rec: dict[str, Any]) -> str:
    doi = norm_doi(rec.get("doi"))
    year = int(rec.get("year") or 0)
    if not doi:
        return "A3"
    if rec.get("oa_hit") or prefix_of(doi) == "10.3390":
        return "A1"
    if 0 < year <= 2022:
        return "A2"
    if prefix_of(doi) == "10.1016":
        return "B1"
    return "B2"

def next_bucket_for_failure(rec: dict[str, Any], cur_bucket: str, fail_stage: str) -> tuple[str, bool]:
    """Return (next_bucket, is_terminal) enforcing strict DAG ordering & terminal gatekeeping."""
    doi = norm_doi(rec.get("doi"))
    pfx = prefix_of(doi)
    year = int(rec.get("year") or 0)

    if fail_stage in TERMINAL_STAGES:
        return cur_bucket, True
    if cur_bucket == "A1":
        if 0 < year <= 2022:
            return "A2", False
        return ("B1" if pfx == "10.1016" else "B2"), False
    if cur_bucket == "A2":
        return ("B1" if pfx == "10.1016" else ("B2" if doi else "A3")), False
    if cur_bucket == "A3":
        return "A3", True
    if cur_bucket == "B1":
        if fail_stage == "institution_no_subscription":
            return "B3", False
        return "B1", False
    if cur_bucket == "B2":
        if fail_stage == "institution_no_subscription":
            return "B2", True
        if fail_stage == "campus_not_recognized":
            return ("B3" if pfx in CARSI_PREFIXES else "B4"), False
        if fail_stage in ("site_403_cloudflare", "cloudflare_stop_loss_skipped", "site_403_or_challenge"):
            return ("B3" if pfx in CARSI_PREFIXES else "CF_PENDING"), False
        return ("B3" if pfx in CARSI_PREFIXES else "B4"), False
    if cur_bucket == "B3":
        if fail_stage == "institution_no_subscription":
            return "B3", True
        if fail_stage in ("site_403_cloudflare", "cloudflare_stop_loss_skipped", "site_403_or_challenge"):
            return "CF_PENDING", False
        return "B4", False
    return cur_bucket, (fail_stage != "webvpn_rate_limited")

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

    def next_queue(self, bucket: str) -> list[dict[str, Any]]:
        done = self.rescued_uids()
        out = []
        for rec in self.load_master():
            if rec["uid"] in done or rec.get("terminal"):
                continue
            cur = rec.get("current_bucket") or assign_initial_bucket(rec)
            if cur == bucket:
                out.append(rec)
        return out

    def route_failures(self, from_bucket: str) -> dict[str, int]:
        done = self.rescued_uids()
        latest_in_bucket: dict[str, dict[str, Any]] = {}
        for a in _read_jsonl(self.attempts_path):
            uid = a.get("uid")
            bucket = a.get("bucket") or a.get("wave") or ""
            if uid and bucket == from_bucket:
                latest_in_bucket[uid] = a
        items = self.load_master()
        moved: Counter[str] = Counter()
        for rec in items:
            uid = rec["uid"]
            if uid in done or rec.get("terminal"):
                continue
            cur = rec.get("current_bucket") or assign_initial_bucket(rec)
            rec["current_bucket"] = cur
            if cur != from_bucket:
                continue
            att = latest_in_bucket.get(uid)
            if not att or att.get("status") != "failed":
                continue
            nxt, term = next_bucket_for_failure(rec, cur, att.get("fail_stage", ""))
            rec["current_bucket"] = nxt
            rec["terminal"] = term
            moved[f"{'TERM:' if term else ''}{nxt}"] += 1
        self.save_master(items)
        return dict(moved)

def main() -> None:
    ap = argparse.ArgumentParser(description="Global state ledger & DAG bucket router.")
    ap.add_argument("--state-dir", required=True, help="Path to workspace _state/ directory")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("summary")
    p_q = sub.add_parser("next-queue")
    p_q.add_argument("--bucket", required=True)
    p_q.add_argument("--out", default="", help="Optional JSON output path")
    p_r = sub.add_parser("route-failures")
    p_r.add_argument("--from-bucket", required=True)
    args = ap.parse_args()

    led = Ledger(args.state_dir)
    if args.cmd == "summary":
        done = led.rescued_uids()
        items = led.load_master()
        by_b = Counter()
        for r in items:
            if r["uid"] in done:
                by_b["RESCUED"] += 1
            elif r.get("terminal"):
                by_b[f"TERM:{r.get('current_bucket', '?')}"] += 1
            else:
                by_b[r.get("current_bucket") or assign_initial_bucket(r)] += 1
        print(json.dumps({
            "total": len(items), "rescued": len(done), "buckets": dict(by_b),
            "today_institutional": led.today_institutional_usage(),
        }, ensure_ascii=False, indent=2))
    elif args.cmd == "next-queue":
        q = led.next_queue(args.bucket)
        if args.out:
            Path(args.out).write_text(json.dumps(q, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"bucket": args.bucket, "count": len(q)}, ensure_ascii=False))
    elif args.cmd == "route-failures":
        print(json.dumps({"from": args.from_bucket, "routed": led.route_failures(args.from_bucket)}, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()

