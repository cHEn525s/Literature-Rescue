"""Sub-batch delivery packet helper for Ego-Browser human-in-the-loop workflows.

Provides three subcommands:
  - export-brief   : Build a structured DSH / ego-browser execution prompt from sub-.bib files + local preset.
  - ingest-packet  : Independently verify a delivery packet (`pdfs/<UID>.pdf` + `results.jsonl`) and merge into `_state/`.
  - match-holdings : Cross-check pending ledger records against `library_portals` in local preset.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import json
import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from common import load_preset, norm_doi, safe_filename_part, split_bib_blocks
from ledger import Ledger, carsi_prefixes_from_preset, evaluate_holding, prefix_of
from verify_pdf import verify_pdf

_ISSN_RE = re.compile(r"\b(\d{4}-?\d{3}[\dxX])\b")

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
        parts: list[str] = []
        if ch.upper().startswith("CARSI"):
            parts.append("攻略：carsi_ego_login（出版商页选 Institutional Login / CARSI 联邦认证，遇学校统一认证登录页或 CF 验证请保留标签页并暂停通知我手动完成）")
        if hint:
            u = hint.get("entry_url") or ""
            pb = hint.get("playbook") or ""
            nt = hint.get("note") or ""
            for p in (f"入口：{u}" if u else "", (f"攻略：{pb}" if pb and not ch.upper().startswith("CARSI") else ""), nt):
                if p:
                    parts.append(p)
        extra = (" " + "；".join(parts) + "。") if parts else ""
        lines.append(f"{idx}. **{ch}**，{len(items)} 条。{probe_hint}{extra}")

    bib_block = "\n".join(str(p) for p in bib_paths)
    env_txt = (
        "我已关闭 TUN 和系统代理，当前处于真·校园内网环境（未开 EasyConnect）。"
        if access_env == "campus_direct"
        else "我已关闭 TUN 和系统代理，现在使用校园网客户端 VPN（或校园内网）。"
    )
    nav_line = f"\n学校数据库导航参考：{nav_url}\n" if nav_url and "example.edu.cn" not in nav_url else ""
    md = f"""{env_txt}请优先使用 `ego-browser` + `literature-rescue-execute`（参考 `references/ego_portal_playbooks.md`）按下面清单补抓正文 PDF，去重后共 **{len(recs)}** 个不同 UID。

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


def _norm_issn(raw: Any) -> str:
    m = _ISSN_RE.search(str(raw or ""))
    if not m:
        return ""
    s = m.group(1).upper().replace("-", "")
    return f"{s[:4]}-{s[4:]}" if len(s) == 8 else ""


def _load_journal_list(path: Path) -> list[dict[str, Any]]:
    """Load local CSV/JSON journal holdings table (issn/eissn/journal/database/year_min/year_max)."""
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        rows = data if isinstance(data, list) else data.get("journals", [])
    else:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    out: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        low = {str(k).strip().lower(): v for k, v in raw.items() if k is not None}
        issns = {x for x in (_norm_issn(low.get("issn")), _norm_issn(low.get("eissn")), _norm_issn(low.get("pissn"))) if x}
        jname = re.sub(r"\s+", " ", str(low.get("journal") or low.get("title") or low.get("publication_title") or "").strip().lower())
        db = str(low.get("database") or low.get("channel") or low.get("portal") or path.stem).strip()
        if not issns and not jname:
            continue
        ymin = int(low["year_min"]) if str(low.get("year_min") or "").isdigit() else 0
        ymax = int(low["year_max"]) if str(low.get("year_max") or "").isdigit() else 9999
        out.append({"issns": issns, "journal": jname, "database": db, "year_min": ymin, "year_max": ymax})
    return out


def export_channel_bibs(matched: dict[str, list[dict[str, Any]]], out_dir: Path) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for ch, items in sorted(matched.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if not items:
            continue
        fp = out_dir / f"{safe_filename_part(ch)[:60]}_{len(items)}.bib"
        blocks: list[str] = []
        for r in items:
            ck = r.get("cite_key") or r.get("uid") or "entry"
            fields = [
                ("uid", r.get("uid", "")),
                ("source_group", r.get("group") or r.get("source_group") or ""),
                ("source_bib", r.get("source_bib", "")),
                ("title", r.get("title", "")),
                ("author", r.get("author", "")),
                ("journal", r.get("journal", "")),
                ("issn", r.get("issn", "")),
                ("year", str(r.get("year") or "")),
                ("doi", norm_doi(r.get("doi"))),
                ("pmid", r.get("pmid", "")),
                ("holdings_database", ch),
            ]
            body = ",\n".join(f"  {k} = {{{str(v).replace('{', '').replace('}', '')}}}" for k, v in fields if str(v).strip())
            blocks.append(f"@article{{{ck},\n{body}\n}}")
        fp.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
        written.append(str(fp))
    return written


def match_holdings_records(
    recs: list[dict[str, Any]],
    preset: dict[str, Any],
    journal_entries: list[dict[str, Any]] | None = None,
    export_dir: Path | None = None,
) -> dict[str, Any]:
    portals = _iter_portals(preset)
    by_key = {str(p.get("key") or ""): p for p in portals}
    active_aggs = [
        p for p in portals
        if p.get("_section") == "aggregators" and p.get("status") not in ("not_subscribed", "trial_expired", "disabled")
    ]
    default_agg = (active_aggs[0].get("name") or active_aggs[0].get("key")) if active_aggs else "Aggregator_Fallback"
    carsi_pfx = carsi_prefixes_from_preset(preset)

    by_issn: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_jname: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for je in (journal_entries or []):
        for issn in je["issns"]:
            by_issn[issn].append(je)
        if je["journal"]:
            by_jname[je["journal"]].append(je)

    matched: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unmatched = 0
    for r in recs:
        doi = norm_doi(r.get("doi"))
        pfx = prefix_of(doi)
        jlow = re.sub(r"\s+", " ", str(r.get("journal") or "").strip().lower())
        year = int(r.get("year") or 0)
        rec_issns = {x for x in (_norm_issn(r.get("issn")), _norm_issn(r.get("eissn"))) if x}

        # 1) Exact local journal-list match (ISSN first, then exact normalized journal title)
        j_hit = None
        for issn in rec_issns:
            for cand in by_issn.get(issn, []):
                if (not year) or (cand["year_min"] <= year <= cand["year_max"]):
                    j_hit = cand
                    break
            if j_hit:
                break
        if not j_hit and jlow:
            for cand in by_jname.get(jlow, []):
                if (not year) or (cand["year_min"] <= year <= cand["year_max"]):
                    j_hit = cand
                    break
        if j_hit:
            matched[j_hit["database"]].append(r)
            continue

        # 2) Bucket & preset library_portals evaluation (reusing ledger.evaluate_holding)
        cur_b = str(r.get("current_bucket") or "")
        if not doi or cur_b == "B_AGG" or r.get("skip_b2_direct"):
            matched[default_agg].append(r)
            continue
        if cur_b == "B3" or (cur_b == "CF_PENDING" and pfx in carsi_pfx):
            matched[f"CARSI ({r.get('publisher') or pfx})"].append(r)
            continue
        h = evaluate_holding(r, preset)
        if h.get("skip_b2_direct"):
            matched[default_agg].append(r)
        elif h.get("holding_portal") and h["holding_portal"] in by_key:
            p = by_key[h["holding_portal"]]
            matched[p.get("name") or p.get("key") or "Portal"].append(r)
        elif pfx in carsi_pfx:
            matched[f"CARSI ({r.get('publisher') or pfx})"].append(r)
        else:
            unmatched += 1

    exported = export_channel_bibs(matched, export_dir) if export_dir else []
    res: dict[str, Any] = {
        "total_checked": len(recs),
        "unmatched": unmatched,
        "portal_hits": {k: len(v) for k, v in sorted(matched.items(), key=lambda kv: (-len(kv[1]), kv[0]))},
    }
    if export_dir:
        res["exported_bibs"] = exported
    return res


def _write_reconciliation_md(
    out_path: Path, packet_dir: Path, total_rows: int, counts: Counter[str],
    ch_stats: dict[str, Counter[str]], needs_review: list[dict[str, Any]], master_terminated: int,
) -> None:
    raw_sum = counts["raw_success"] + counts["raw_failed"] + counts["raw_deferred"]
    ch_lines = [
        f"| {ch} | {c['success']} | {c['failed']} | {c['deferred']} |"
        for ch, c in sorted(ch_stats.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))
    ] or ["| （无） | 0 | 0 | 0 |"]
    rev_lines = [
        f"- `{x['uid']}` [{x['status']}] {x.get('reason', '')} — {x.get('title', '')[:80]}"
        for x in needs_review[:50]
    ] or ["- （无人工复核项）"]
    md = f"""# 交付包回流验收对账单（RECONCILIATION）

> 验收时间：{_now_iso()} ｜ 交付包：`{packet_dir}`

## 1. 三态对账与入账汇总
| 指标 | 数量 |
|---|---:|
| 交付包总记录数 | {total_rows} |
| 原始三态合计（成功 {counts['raw_success']} + 失败 {counts['raw_failed']} + 暂缓 {counts['raw_deferred']}） | {raw_sum}（{'PASS' if raw_sum == total_rows else 'MISMATCH'}） |
| 独立 PyMuPDF 验真新入账 | {counts['newly_rescued']} |
| 已入账重复跳过 | {counts['already_rescued_skipped']} |
| 验真拦截（退回 `needs_review`） | {counts['verify_rejected']} |
| 同步回写主账本终态（`--update-master`） | {master_terminated} |

## 2. 按渠道分布
| 渠道 | 成功 | 失败 | 暂缓 |
|---|---:|---:|---:|
{chr(10).join(ch_lines)}

## 3. 需人工复核列表（最多显示前 50 条）
{chr(10).join(rev_lines)}
"""
    out_path.write_text(md, encoding="utf-8")


def ingest_delivery_packet(
    packet_dir: Path,
    state_dir: Path,
    staging_dir: Path,
    bucket: str = "EGO",
    receipt_dir: Path | None = None,
    strict_first_page: bool = False,
    update_master: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    res_file = packet_dir / "results.jsonl"
    if not res_file.is_file():
        raise FileNotFoundError(f"results.jsonl not found in {packet_dir}")
    rows = [json.loads(l) for l in res_file.read_text(encoding="utf-8-sig").splitlines() if l.strip()]

    led = Ledger(state_dir)
    master_list = led.load_master() if led.master_path.is_file() else []
    master = {r["uid"]: r for r in master_list}
    already_rescued = led.rescued_uids()

    counts: Counter[str] = Counter()
    ch_stats: dict[str, Counter[str]] = defaultdict(Counter)
    reconciled: list[dict[str, Any]] = []
    needs_review: list[dict[str, Any]] = []
    terminal_uids: set[str] = set()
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
        ch_key = str(row.get("channel") or channel_str)
        ch_stats[ch_key][st] += 1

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
            low_r = reason.lower()
            stage = "institution_no_subscription" if (st == "failed" and any(k in low_r for k in ("无订阅", "无权限", "purchase", "not entitled"))) else (
                "aggregator_miss" if (st == "failed" and any(k in low_r for k in ("未收录", "查无", "aggregator_miss", "not found in ebsco"))) else (
                    "site_403_or_challenge" if any(k in low_r for k in ("403", "cloudflare", "验证", "限流")) else (
                        "pdf_entry_unrecognized" if st == "failed" else "deferred_ego_packet"
                    )
                )
            )
            if st == "failed" and stage in ("institution_no_subscription", "aggregator_miss"):
                terminal_uids.add(uid)
            if not dry_run:
                led.record_attempt({
                    "uid": uid, "cite_key": rec["cite_key"], "doi": rec["doi"], "bucket": bucket, "wave": bucket,
                    "channel": channel_str, "status": st, "fail_stage": stage, "fail_reason": reason[:200],
                    "pages": 0, "ts": ts,
                })
            reconciled.append({"uid": uid, "status": st, "fail_stage": stage, "reason": reason[:140]})

    master_terminated = 0
    if update_master and not dry_run and master_list and terminal_uids:
        for r in master_list:
            canon = r.get("canonical_uid") or r["uid"]
            if (r["uid"] in terminal_uids or canon in terminal_uids) and r["uid"] not in already_rescued and canon not in already_rescued:
                if not r.get("terminal"):
                    r["terminal"] = True
                    if r["uid"] == canon:
                        master_terminated += 1
        led.save_master(master_list)

    out_receipt = receipt_dir or (packet_dir / "_ingest_receipt")
    if not dry_run:
        out_receipt.mkdir(parents=True, exist_ok=True)
        (out_receipt / "reconciled_by_uid.jsonl").write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in reconciled) + ("\n" if reconciled else ""), encoding="utf-8"
        )
        (out_receipt / "needs_review.jsonl").write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in needs_review) + ("\n" if needs_review else ""), encoding="utf-8"
        )
        _write_reconciliation_md(
            out_receipt / "RECONCILIATION.md", packet_dir, len(rows), counts, ch_stats, needs_review, master_terminated,
        )

    raw_sum = counts["raw_success"] + counts["raw_failed"] + counts["raw_deferred"]
    return {
        "packet_dir": str(packet_dir), "dry_run": dry_run, "total_rows": len(rows),
        "three_state_sum_ok": raw_sum == len(rows),
        "counts": dict(counts), "needs_review_count": len(needs_review),
        "master_terminated": master_terminated,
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
    p_ing.add_argument("--update-master", action="store_true", help="Sync confirmed terminal failures back to triage_master.json")
    p_ing.add_argument("--dry-run", action="store_true")

    p_mh = sub.add_parser("match-holdings", help="Match pending records against `library_portals` and optional CSV/JSON journal list.")
    p_mh.add_argument("--preset", required=True, help="Local preset JSON containing `library_portals`")
    p_mh.add_argument("--state-dir", default="", help="Workspace _state/ dir (reads pending non-rescued records)")
    p_mh.add_argument("--buckets", default="", help="Optional comma-separated buckets filter (e.g. B_AGG,A3,B3,CF_PENDING)")
    p_mh.add_argument("--journal-list", action="append", default=[], help="Optional local CSV/JSON journal holdings table(s)")
    p_mh.add_argument("--export-dir", default="", help="Optional output dir to export per-channel sub-.bib files")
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
            strict_first_page=args.strict_first_page, update_master=args.update_master, dry_run=args.dry_run,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "match-holdings":
        preset = load_preset(args.preset)
        if args.bib:
            recs = _parse_bib_records([Path(b) for b in args.bib])
        elif args.state_dir:
            led = Ledger(args.state_dir)
            done = led.rescued_uids()
            want_b = {b.strip().upper() for b in args.buckets.split(",") if b.strip()}
            recs = [
                r for r in led.load_master()
                if r["uid"] not in done and not r.get("terminal") and r["uid"] == r.get("canonical_uid", r["uid"])
                and (not want_b or str(r.get("current_bucket") or "").upper() in want_b)
            ]
        else:
            raise ValueError("Provide --state-dir or --bib")
        j_entries: list[dict[str, Any]] = []
        for jp in args.journal_list:
            if Path(jp).is_file():
                j_entries.extend(_load_journal_list(Path(jp)))
        exp_dir = Path(args.export_dir) if args.export_dir else None
        print(json.dumps(match_holdings_records(recs, preset, j_entries, exp_dir), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
