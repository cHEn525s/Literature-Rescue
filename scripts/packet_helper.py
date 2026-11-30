"""Sub-batch delivery packet helper for Ego-Browser human-in-the-loop workflows.

Provides three subcommands:
  - export-brief   : Build a structured DSH / ego-browser execution prompt from sub-.bib files + local preset.
  - ingest-packet  : Independently verify a delivery packet (`pdfs/<UID>.pdf` + `results.jsonl`) and merge into `_state/`.
  - match-holdings : Cross-check pending ledger records against `library_portals` in local preset.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from common import load_preset, norm_doi, split_bib_blocks
from ledger import Ledger, prefix_of
from verify_pdf import verify_pdf

_FIELD_RE = re.compile(r"(?im)^\s*([a-zA-Z_][a-zA-Z0-9_-]*)\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]*)\"|(\d+))")
STATUS_MAP = {
    "成功": "success", "success": "success", "succeeded": "success", "ok": "success",
    "失败": "failed", "failed": "failed", "fail": "failed",
    "暂缓": "deferred", "deferred": "deferred", "pending": "deferred", "skipped": "deferred",
}


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def normalize_status(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    return STATUS_MAP.get(s, STATUS_MAP.get(str(raw or "").strip(), "deferred"))


def _parse_bib_records(bib_paths: list[Path]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    recs: list[dict[str, Any]] = []
    for bp in bib_paths:
        _, blocks = split_bib_blocks(bp.read_text(encoding="utf-8-sig"))
        for idx, (ck, blk) in enumerate(blocks, start=1):
            fields: dict[str, str] = {}
            for m in _FIELD_RE.finditer(blk):
                k = m.group(1).strip().lower()
                v = (m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else (m.group(4) or ""))).strip()
                v = re.sub(r"\s+", " ", v.replace("{", "").replace("}", ""))
                if k not in fields or not fields[k]:
                    fields[k] = v
            uid = fields.get("uid") or ck or f"{bp.stem}_{idx:04d}"
            if uid in seen:
                continue
            seen.add(uid)
            ym = re.search(r"(19|20)\d{2}", fields.get("year", ""))
            recs.append({
                "uid": uid,
                "cite_key": ck or uid,
                "source_group": fields.get("source_group") or fields.get("group") or bp.parent.name,
                "source_bib": fields.get("source_bib") or str(bp),
                "title": fields.get("title", ""),
                "journal": fields.get("journal") or fields.get("holdings_title") or "",
                "year": int(ym.group(0)) if ym else 0,
                "doi": norm_doi(fields.get("doi", "")),
                "channel": fields.get("holdings_database") or fields.get("publisher") or prefix_of(fields.get("doi", "")) or "Other",
                "holdings_journal_url": fields.get("holdings_journal_url", ""),
                "holdings_scope": fields.get("holdings_scope", ""),
            })
    return recs


def _iter_portals(preset: dict[str, Any]) -> list[dict[str, Any]]:
    lp = preset.get("library_portals") or {}
    out: list[dict[str, Any]] = []
    for section in ("aggregators", "publishers", "archives_and_backfiles"):
        for item in lp.get(section) or []:
            if isinstance(item, dict):
                out.append({**item, "_section": section})
    return out


def _find_portal_hint(channel: str, portals: list[dict[str, Any]]) -> dict[str, Any] | None:
    low = channel.lower()
    for p in portals:
        keys = [str(p.get("key") or ""), str(p.get("name") or ""), *(p.get("aliases") or [])]
        if any(k and (k.lower() in low or low in k.lower()) for k in keys):
            return p
    return None


def build_export_brief(
    bib_paths: list[Path],
    delivery_dir: str,
    preset: dict[str, Any],
    access_env: str = "campus_or_vpn",
) -> tuple[str, dict[str, Any]]:
    recs = _parse_bib_records(bib_paths)
    by_ch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in recs:
        by_ch[r["channel"]].append(r)
    ordered = sorted(by_ch.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    portals = _iter_portals(preset)
    ep = (preset.get("pacing") or {}).get("ego_browser_packet") or {}
    dmin = ep.get("delay_min_sec", 10)
    dmax = ep.get("delay_max_sec", 22)
    ch_cap = ep.get("max_per_channel_per_day", 50)
    daily_cap = (preset.get("pacing") or {}).get("daily_institutional_cap", 250)
    nav_url = (preset.get("library_portals") or {}).get("navigation_url", "")

    lines: list[str] = []
    for idx, (ch, items) in enumerate(ordered, start=1):
        hint = _find_portal_hint(ch, portals)
        top_j = Counter(x["journal"] for x in items if x["journal"]).most_common(1)
        probe_hint = f"优先用《{top_j[0][0]}》做探针。" if top_j else ""
        extra = ""
        if hint:
            u = hint.get("entry_url") or ""
            pb = hint.get("playbook") or ""
            nt = hint.get("note") or ""
            parts = [p for p in (f"入口：{u}" if u else "", f"攻略：{pb}" if pb else "", nt) if p]
            if parts:
                extra = " " + "；".join(parts) + "。"
        lines.append(f"{idx}. **{ch}**，{len(items)} 条。{probe_hint}{extra}")

    bib_block = "\n".join(str(p) for p in bib_paths)
    env_txt = (
        "我已关闭 TUN 和系统代理，当前处于真·校园内网环境（未开 EasyConnect）。"
        if access_env == "campus_direct"
        else "我已关闭 TUN 和系统代理，现在使用校园网客户端 VPN（或校园内网）。"
    )
    nav_line = f"\n学校数据库导航参考：{nav_url}\n" if nav_url and "example.edu.cn" not in nav_url else ""
    md = f"""{env_txt}请优先使用 `ego-browser` + `lit-rescue-execute`（参考 `references/ego_portal_playbooks.md`）按下面清单补抓正文 PDF，去重后共 **{len(recs)}** 个不同 UID。

{bib_block}
{nav_line}
执行规则（按渠道逐个推进 + 柔和防风控）：
- 先按渠道各选 1–2 条做真实全文探针，下载 PDF 并核对文章身份。
- 某渠道探针成功后，低频串行继续该渠道剩余条目（单篇间隔 {dmin}–{dmax}s，单渠道当日上限 {ch_cap} 篇，全机构当日上限 {daily_cap} 篇）。
- 若两条探针均因权限或通道问题失败，立即暂停该渠道并记录页面真实证据，切换下一渠道。
- 遇到登录页、限流、风控或人机验证时，保留 `ego-browser` 当前标签页并立即暂停通知我手动完成（严禁自动绕过验证码），我完成后回复你再继续。

依次走这些渠道：

{chr(10).join(lines)}

核验与交付要求：
- 每篇保留原 `cite_key`、`uid`、`source_group` 和 `source_bib`。确认文件可打开（`%PDF-`）且包含目标文章正文，并用 DOI 或题名/作者/卷期页码核对身份后，才记为成功；登录页、摘要、补充材料、错配及无法确认的 PDF 单独记录。
- 请新建交付目录：`{delivery_dir}`。
- 已核验正文存为 `pdfs\\<UID>.pdf`；交付 `results.jsonl`（每个 UID 一条最终记录，含原分类、题名、状态 `成功`/`失败`/`暂缓`、尝试过的渠道、来源 URL、PDF 相对路径或失败原因）；另附 `渠道汇总.md`，确保三种状态合计 **{len(recs)}** 条。
- 本轮只处理上述清单，原始目录和共享 `_state/` 账本仅作只读参考。完成后给我交付目录的绝对路径，我带回主工作区运行 `packet_helper.py ingest-packet` 一键回流归档。如需要拉起登录，我能够配合完成。
"""
    return md, {"total_uids": len(recs), "channels": {k: len(v) for k, v in ordered}, "delivery_dir": delivery_dir}


def match_holdings_records(recs: list[dict[str, Any]], preset: dict[str, Any]) -> dict[str, Any]:
    portals = _iter_portals(preset)
    matched: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unmatched = 0
    for r in recs:
        doi = norm_doi(r.get("doi"))
        pfx = prefix_of(doi)
        jlow = str(r.get("journal") or "").lower()
        year = int(r.get("year") or 0)
        hit = False
        for p in portals:
            if p.get("status") in ("not_subscribed", "trial_expired", "disabled"):
                continue
            pfxs = [str(x).strip() for x in (p.get("doi_prefixes") or [])]
            jkws = [str(x).lower().strip() for x in (p.get("journal_keywords") or []) if x]
            ymin = int(p.get("year_min") or 0)
            ymax = int(p.get("year_max") or 9999)
            year_ok = (not year) or (ymin <= year <= ymax)
            if not year_ok:
                continue
            by_pfx = bool(pfx and pfx in pfxs)
            by_j = bool(jlow and any(k in jlow for k in jkws))
            by_nodoi = bool(not doi and p.get("supports_no_doi") and p.get("_section") == "aggregators")
            if by_pfx or by_j or by_nodoi:
                matched[p.get("name") or p.get("key") or "Portal"].append(r)
                hit = True
        if not hit:
            unmatched += 1
    return {
        "total_checked": len(recs),
        "unmatched": unmatched,
        "portal_hits": {k: len(v) for k, v in sorted(matched.items(), key=lambda kv: (-len(kv[1]), kv[0]))},
    }


def ingest_delivery_packet(
    packet_dir: Path,
    state_dir: Path,
    staging_dir: Path,
    bucket: str = "EGO",
    receipt_dir: Path | None = None,
    strict_first_page: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    res_file = packet_dir / "results.jsonl"
    if not res_file.is_file():
        raise FileNotFoundError(f"results.jsonl not found in {packet_dir}")
    rows = [json.loads(l) for l in res_file.read_text(encoding="utf-8-sig").splitlines() if l.strip()]

    led = Ledger(state_dir)
    master = {r["uid"]: r for r in led.load_master()} if led.master_path.is_file() else {}
    already_rescued = led.rescued_uids()

    counts: Counter[str] = Counter()
    reconciled: list[dict[str, Any]] = []
    needs_review: list[dict[str, Any]] = []
    ts = _now_iso()

    for row in rows:
        uid = str(row.get("uid") or "").strip()
        st = normalize_status(row.get("status"))
        counts[f"raw_{st}"] += 1
        mrec = master.get(uid) or {}
        rec = {
            "uid": uid,
            "doi": norm_doi(row.get("doi") or mrec.get("doi")),
            "title": row.get("title") or mrec.get("title") or "",
            "journal": row.get("journal") or mrec.get("journal") or "",
            "group": row.get("source_group") or mrec.get("group") or "",
            "cite_key": row.get("cite_key") or mrec.get("cite_key") or "",
            "publisher": row.get("channel") or mrec.get("publisher") or "EGO",
        }
        ch_list = row.get("channels_attempted") or ([row.get("channel")] if row.get("channel") else [])
        channel_str = ",".join(str(c) for c in ch_list if c) or bucket

        if st == "success":
            rel_pdf = str(row.get("pdf_path") or f"pdfs/{uid}.pdf").replace("\\", "/")
            src_pdf = Path(rel_pdf) if Path(rel_pdf).is_absolute() else (packet_dir / rel_pdf)
            if not src_pdf.is_file():
                src_pdf = packet_dir / "pdfs" / f"{uid}.pdf"
            ok, pg, vm, vn, rej = verify_pdf(src_pdf, rec, strict_first_page=strict_first_page)
            if not ok:
                counts["verify_rejected"] += 1
                item = {"uid": uid, "status": "needs_review", "reason": rej, "pdf": str(src_pdf), "title": rec["title"]}
                needs_review.append(item)
                reconciled.append(item)
                if not dry_run:
                    led.record_attempt({
                        "uid": uid, "cite_key": rec["cite_key"], "doi": rec["doi"], "bucket": bucket, "wave": bucket,
                        "channel": channel_str, "status": "deferred", "fail_stage": "verify_rejected",
                        "fail_reason": f"Packet PDF rejected: {rej}", "pages": pg, "ts": ts,
                    })
                continue
            dst_pdf = staging_dir / f"{uid}.pdf"
            if vm == "scan_needs_visual_check":
                needs_review.append({"uid": uid, "status": "scan_needs_visual_check", "pdf": str(dst_pdf), "title": rec["title"]})
            if uid in already_rescued:
                counts["already_rescued_skipped"] += 1
            else:
                counts["newly_rescued"] += 1
                if not dry_run:
                    staging_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_pdf, dst_pdf)
                    led.record_rescue({
                        "uid": uid, "doi": rec["doi"], "title": rec["title"], "group": rec["group"],
                        "cite_key": rec["cite_key"], "publisher": rec["publisher"], "bucket": bucket, "wave": bucket,
                        "source": f"EgoPacket({row.get('channel') or channel_str})",
                        "staging_pdf": str(dst_pdf), "pdf_path": str(dst_pdf),
                        "source_url": row.get("source_url", ""), "pages": pg,
                        "verify_method": vm, "version_note": vn, "ts": ts,
                    })
                    led.record_attempt({
                        "uid": uid, "cite_key": rec["cite_key"], "doi": rec["doi"], "bucket": bucket, "wave": bucket,
                        "channel": channel_str, "status": "success", "fail_stage": "", "fail_reason": "",
                        "pages": pg, "ts": ts,
                    })
                already_rescued.add(uid)
            reconciled.append({"uid": uid, "status": "rescued", "pages": pg, "verify_method": vm, "staging_pdf": str(dst_pdf)})
        else:
            counts[f"logged_{st}"] += 1
            reason = str(row.get("failure_reason") or "").strip()
            stage = "institution_no_subscription" if (st == "failed" and any(k in reason.lower() for k in ("无订阅", "无权限", "purchase", "not entitled"))) else (
                "site_403_or_challenge" if any(k in reason.lower() for k in ("403", "cloudflare", "验证", "限流")) else (
                    "pdf_entry_unrecognized" if st == "failed" else "deferred_ego_packet"
                )
            )
            if not dry_run:
                led.record_attempt({
                    "uid": uid, "cite_key": rec["cite_key"], "doi": rec["doi"], "bucket": bucket, "wave": bucket,
                    "channel": channel_str, "status": st, "fail_stage": stage, "fail_reason": reason[:200],
                    "pages": 0, "ts": ts,
                })
            reconciled.append({"uid": uid, "status": st, "fail_stage": stage, "reason": reason[:140]})

    out_receipt = receipt_dir or (packet_dir / "_ingest_receipt")
    if not dry_run:
        out_receipt.mkdir(parents=True, exist_ok=True)
        (out_receipt / "reconciled_by_uid.jsonl").write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in reconciled) + ("\n" if reconciled else ""), encoding="utf-8"
        )
        (out_receipt / "needs_review.jsonl").write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in needs_review) + ("\n" if needs_review else ""), encoding="utf-8"
        )

    raw_sum = counts["raw_success"] + counts["raw_failed"] + counts["raw_deferred"]
    return {
        "packet_dir": str(packet_dir), "dry_run": dry_run, "total_rows": len(rows),
        "three_state_sum_ok": raw_sum == len(rows),
        "counts": dict(counts), "needs_review_count": len(needs_review),
        "receipt_dir": str(out_receipt),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Ego-Browser sub-batch brief exporter, holdings matcher & packet ingester.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export-brief", help="Generate structured DSH + ego-browser execution prompt from sub-.bib files.")
    p_exp.add_argument("--bib", action="append", required=True, help="One or more sub-.bib paths")
    p_exp.add_argument("--delivery-dir", required=True, help="Target isolated delivery directory for the sub-batch")
    p_exp.add_argument("--preset", default="", help="Optional local preset JSON (e.g., presets/my_school.local.json)")
    p_exp.add_argument("--access-env", choices=("campus_direct", "campus_or_vpn"), default="campus_or_vpn")
    p_exp.add_argument("--out", default="", help="Optional path to save the generated Markdown brief")

    p_ing = sub.add_parser("ingest-packet", help="Verify and merge a delivery packet (`pdfs/` + `results.jsonl`) into `_state/`.")
    p_ing.add_argument("--packet-dir", required=True)
    p_ing.add_argument("--state-dir", required=True)
    p_ing.add_argument("--staging-dir", required=True)
    p_ing.add_argument("--bucket", default="EGO")
    p_ing.add_argument("--receipt-dir", default="")
    p_ing.add_argument("--strict-first-page", action="store_true")
    p_ing.add_argument("--dry-run", action="store_true")

    p_mh = sub.add_parser("match-holdings", help="Match pending records against `library_portals` in local preset.")
    p_mh.add_argument("--preset", required=True, help="Local preset JSON containing `library_portals`")
    p_mh.add_argument("--state-dir", default="", help="Workspace _state/ dir (reads pending non-rescued records)")
    p_mh.add_argument("--bib", action="append", default=[], help="Or one or more .bib paths")
    args = ap.parse_args()

    if args.cmd == "export-brief":
        preset = load_preset(args.preset) if args.preset and Path(args.preset).is_file() else {}
        md, meta = build_export_brief([Path(b) for b in args.bib], args.delivery_dir, preset, args.access_env)
        if args.out:
            Path(args.out).write_text(md, encoding="utf-8")
            print(json.dumps({**meta, "brief_file": args.out}, ensure_ascii=False, indent=2))
        else:
            print(md)
    elif args.cmd == "ingest-packet":
        res = ingest_delivery_packet(
            Path(args.packet_dir), Path(args.state_dir), Path(args.staging_dir),
            bucket=args.bucket, receipt_dir=(Path(args.receipt_dir) if args.receipt_dir else None),
            strict_first_page=args.strict_first_page, dry_run=args.dry_run,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "match-holdings":
        preset = load_preset(args.preset)
        if args.bib:
            recs = _parse_bib_records([Path(b) for b in args.bib])
        elif args.state_dir:
            led = Ledger(args.state_dir)
            done = led.rescued_uids()
            recs = [r for r in led.load_master() if r["uid"] not in done and not r.get("terminal") and r["uid"] == r.get("canonical_uid", r["uid"])]
        else:
            raise ValueError("Provide --state-dir or --bib")
        print(json.dumps(match_holdings_records(recs, preset), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
