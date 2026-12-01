"""Generic multi-folder 4-deliverable generator & 4-equation dual-caliber reconciler.

Inputs (via CLI args, zero hardcoded paths):
  --manifest  JSON list: [{"group": "A1", "source_xlsx": "...", "source_bib": "...", "delivery_name": "交付A1-rescue"}]
  --state-dir Directory with triage_master.json, rescued_registry.jsonl, attempt_log.jsonl
  --out-root  Output root directory (NEVER writes into original source folders!)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
from collections import defaultdict
from copy import copy
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from common import classify_failure, norm_doi, norm_title, safe_filename_part, split_bib_blocks
from verify_pdf import verify_pdf

def detect_schema(ws) -> tuple[int, list[str], dict[str, int]]:
    for r in range(1, min(8, ws.max_row + 1)):
        vals = [str(ws.cell(r, c).value or "").strip() for c in range(1, ws.max_column + 1)]
        if "序号" in vals and "状态" in vals:
            cols: dict[str, int] = {}
            for idx, h in enumerate(vals, start=1):
                if h == "序号": cols["seq"] = idx
                elif "题名" in h: cols["title"] = idx
                elif h == "DOI": cols["doi"] = idx
                elif h == "状态": cols["status"] = idx
                elif "实际来源" in h: cols["source"] = idx
                elif h == "版本": cols["version"] = idx
                elif h == "PDF 相对路径或未取得原因": cols["pdf_or_reason"] = idx
                elif "相对路径" in h: cols["pdf_path"] = idx
                elif "失败原因" in h or "版本说明" in h: cols["reason_or_ver"] = idx
                elif "页数" in h: cols["pages"] = idx
                elif "备注" in h: cols["remark"] = idx
            return r, vals, cols
    raise ValueError("Header row containing 序号 and 状态 not found")

def match_non_acquired(tm_recs: list[dict[str, Any]], ws, hdr_row: int, cols: dict[str, int]):
    pool, hist_ok, total_rows = [], 0, 0
    for r in range(hdr_row + 1, ws.max_row + 1):
        seq = ws.cell(r, cols["seq"]).value
        st = str(ws.cell(r, cols["status"]).value or "").strip()
        if seq is None and not st:
            continue
        total_rows += 1
        if st == "已取得":
            hist_ok += 1
            continue
        pool.append({
            "row": r, "seq": int(seq),
            "doi": str(ws.cell(r, cols["doi"]).value or "").strip(),
            "ndoi": norm_doi(ws.cell(r, cols["doi"]).value),
            "ntitle": norm_title(ws.cell(r, cols["title"]).value),
        })
    used, matched = set(), {}
    for rec in tm_recs:
        rd, rt = norm_doi(rec.get("doi")), norm_title(rec.get("title"))
        cand = None
        if rd and rt:
            hits = [p for p in pool if p["row"] not in used and p["ndoi"] == rd and p["ntitle"] == rt]
            if hits: cand = hits[0]
        if not cand and rd:
            hits = [p for p in pool if p["row"] not in used and p["ndoi"] == rd]
            if len(hits) == 1: cand = hits[0]
        if not cand and rt:
            hits = [p for p in pool if p["row"] not in used and p["ntitle"] == rt]
            if hits: cand = hits[0]
        if not cand:
            raise ValueError(f"Unmatched record {rec['uid']}")
        used.add(cand["row"])
        matched[rec["uid"]] = cand
    return matched, hist_ok, total_rows

def deliver_group(entry: dict[str, Any], tm_recs: list[dict[str, Any]],
                  rr_by_uid: dict[str, Any], al_by_uid: dict[str, list[dict[str, Any]]],
                  out_root: Path, strict_first_page: bool = False) -> dict[str, Any]:
    grp = entry["group"]
    out_dir = out_root / entry.get("delivery_name", f"交付{grp}-rescue")
    pdf_dir = out_dir / "正文 PDF"
    if pdf_dir.exists():
        shutil.rmtree(pdf_dir)
    pdf_dir.mkdir(parents=True, exist_ok=True)
    for old_bib in out_dir.glob("*.bib"):
        old_bib.unlink()

    wb = openpyxl.load_workbook(entry["source_xlsx"])
    ws = wb.worksheets[0]
    hdr_row, _, cols = detect_schema(ws)
    styles = {}
    for r in range(hdr_row + 1, ws.max_row + 1):
        v = str(ws.cell(r, cols["status"]).value or "").strip()
        if v and v not in styles:
            styles[v] = (copy(ws.cell(r, cols["status"]).fill), copy(ws.cell(r, cols["status"]).font))
    uses_binary = ("未取得" in styles) and ("订阅/付费" not in styles)
    is_combined_col = "pdf_or_reason" in cols

    matched, hist_ok, total_rows = match_non_acquired(tm_recs, ws, hdr_row, cols)
    archived_by_uid: dict[str, str] = {}
    rescued_keys: set[str] = set()
    new_ok, still_miss = 0, 0

    # Pre-verify all staged PDFs for this group so any mismatches are reported together
    verified_cache: dict[str, tuple[int, str, str, str]] = {}
    bad_pdfs: list[str] = []
    for rec in tm_recs:
        uid = rec["uid"]
        canon_uid = rec.get("canonical_uid") or uid
        rrec = rr_by_uid.get(uid) or rr_by_uid.get(canon_uid)
        if rrec:
            pdf_src = rrec.get("staging_pdf") or rrec.get("pdf_path") or rrec.get("pdf") or ""
            ok, pg, vm, vn, rej = verify_pdf(pdf_src, rec, strict_first_page=strict_first_page)
            if not ok:
                bad_pdfs.append(f"{uid} ({rej}): {pdf_src}")
            else:
                verified_cache[uid] = (pg, vm, vn, pdf_src)
    if bad_pdfs:
        raise RuntimeError(
            f"Group {grp}: {len(bad_pdfs)} staged PDF(s) failed verify_pdf:\n  - " + "\n  - ".join(bad_pdfs)
        )

    for rec in tm_recs:
        uid = rec["uid"]
        canon_uid = rec.get("canonical_uid") or uid
        m = matched[uid]
        r, seq, excel_doi = m["row"], m["seq"], m["doi"]
        rrec = rr_by_uid.get(uid) or rr_by_uid.get(canon_uid)
        if rrec:
            pg, vm, vn, pdf_src = verified_cache[uid]
            rdoi = (rrec.get("doi") or "").strip()
            if not excel_doi and rdoi:
                ws.cell(r, cols["doi"]).value = rdoi
            eff_doi = excel_doi or rdoi
            pdf_name = f"{seq:03d}-{safe_filename_part(eff_doi or rec['cite_key'])}.pdf"
            rel_pdf = f"正文 PDF/{pdf_name}"
            shutil.copy2(pdf_src, pdf_dir / pdf_name)
            archived_by_uid[uid] = rel_pdf
            rescued_keys.add(rec["cite_key"])
            new_ok += 1

            st_cell = ws.cell(r, cols["status"])
            st_cell.value = "已取得"
            if "已取得" in styles:
                st_cell.fill, st_cell.font = copy(styles["已取得"][0]), copy(styles["已取得"][1])
            ws.cell(r, cols["source"]).value = rrec.get("source", "")
            ver_txt = f"{rrec.get('version_note') or vn} [{rrec.get('wave', 'Rescue')}]"
            if is_combined_col:
                ws.cell(r, cols["version"]).value = ver_txt
                ws.cell(r, cols["pdf_or_reason"]).value = rel_pdf
            else:
                ws.cell(r, cols["pdf_path"]).value = rel_pdf
                ws.cell(r, cols["reason_or_ver"]).value = ver_txt
                if "pages" in cols:
                    ws.cell(r, cols["pages"]).value = int(pg)
        else:
            still_miss += 1
            atts = al_by_uid.get(uid) or al_by_uid.get(canon_uid) or []
            last = atts[-1] if atts else {}
            stage, reason = last.get("fail_stage", "unknown"), last.get("fail_reason", "")
            cat, native_st = classify_failure(stage)
            st_cell = ws.cell(r, cols["status"])
            if uses_binary:
                if str(st_cell.value or "").strip() != "题录待核":
                    st_cell.value = "未取得"
            elif native_st in styles:
                st_cell.value = native_st
                st_cell.fill, st_cell.font = copy(styles[native_st][0]), copy(styles[native_st][1])
            detail = f"{cat} [{last.get('wave', '')}/{stage}]：{reason}"
            ws.cell(r, cols["pdf_or_reason"] if is_combined_col else cols["reason_or_ver"]).value = detail

    # Export chronological 下载日志.jsonl and append 补抓日志 sheet
    grp_logs = sorted(
        [dict(a, uid=rec["uid"], seq=matched[rec["uid"]]["seq"], archived_pdf=archived_by_uid.get(rec["uid"], ""))
         for rec in tm_recs
         for a in (al_by_uid.get(rec["uid"]) or al_by_uid.get(rec.get("canonical_uid") or rec["uid"], []))],
        key=lambda x: (x.get("ts", ""), x.get("uid", "")),
    )
    (out_dir / "下载日志.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in grp_logs) + ("\n" if grp_logs else ""),
        encoding="utf-8",
    )
    sheet_name = "补抓日志"
    if sheet_name in wb.sheetnames:
        del wb[sheet_name]
    ls = wb.create_sheet(title=sheet_name)
    hdrs = ["时间", "波次", "原表序号", "UID", "引用键", "DOI", "通道", "状态", "失败阶段", "失败原因", "页数", "归档文件名"]
    ls.append(hdrs)
    for c in range(1, len(hdrs) + 1):
        ls.cell(1, c).fill = PatternFill("solid", fgColor="1F4E78")
        ls.cell(1, c).font = Font(bold=True, color="FFFFFF")
        ls.cell(1, c).alignment = Alignment(horizontal="center")
    for lr in grp_logs:
        ls.append([lr.get("ts",""), lr.get("wave",""), lr.get("seq",""), lr.get("uid",""), lr.get("cite_key",""),
                   lr.get("doi",""), lr.get("channel",""), lr.get("status",""), lr.get("fail_stage",""),
                   lr.get("fail_reason",""), lr.get("pages","") or "", lr.get("archived_pdf","")])
    ls.freeze_panes = "A2"
    wb.save(out_dir / "下载情况.xlsx")

    # Verbatim BibTeX filtering
    src_bib = Path(entry["source_bib"])
    pre, blocks = split_bib_blocks(src_bib.read_text(encoding="utf-8-sig"))
    kept = [blk for key, blk in blocks if key not in rescued_keys]
    bib_name = f"{src_bib.stem}-{new_ok}-{still_miss}.bib"
    (out_dir / bib_name).write_text(pre + "".join(kept), encoding="utf-8")

    # 4-equation check
    ok_eq = (new_ok + still_miss == len(tm_recs)) and (len(list(pdf_dir.glob("*.pdf"))) == new_ok) and (len(kept) == still_miss) and (hist_ok + new_ok + still_miss == total_rows)
    return {
        "group": grp, "excel_total": total_rows, "hist_acquired": hist_ok,
        "input_missing": len(tm_recs), "new_acquired": new_ok,
        "cum_acquired": hist_ok + new_ok, "remaining_missing": still_miss,
        "completion_rate": f"{(hist_ok + new_ok) / max(1, total_rows) * 100:.2f}%",
        "bib_file": bib_name, "log_rows": len(grp_logs), "status": "PASS" if ok_eq else "FAIL",
    }

def verify_delivered_group(
    entry: dict[str, Any], input_missing: int, out_root: Path, strict_first_page: bool = False,
) -> dict[str, Any]:
    """Independently audit delivered 4-piece bundle on disk without modifying files."""
    grp = entry["group"]
    out_dir = out_root / entry.get("delivery_name", f"交付{grp}-rescue")
    pdf_dir = out_dir / "正文 PDF"
    errs: list[str] = []

    wb0 = openpyxl.load_workbook(entry["source_xlsx"], data_only=False)
    wb1 = openpyxl.load_workbook(out_dir / "下载情况.xlsx", data_only=False)
    for s in wb0.sheetnames:
        if s not in wb1.sheetnames:
            errs.append(f"missing_sheet:{s}")
    ws0, ws1 = wb0.worksheets[0], wb1.worksheets[0]
    h0, _, c0 = detect_schema(ws0)
    h1, _, c1 = detect_schema(ws1)
    pdf_col = c1.get("pdf_path") or c1.get("pdf_or_reason")

    hist_ok, new_ok, still_miss, total_rows = 0, 0, 0, 0
    seen_rels: set[str] = set()
    for r in range(h1 + 1, ws1.max_row + 1):
        seq1 = ws1.cell(r, c1["seq"]).value
        st1 = str(ws1.cell(r, c1["status"]).value or "").strip()
        if seq1 is None and not st1:
            continue
        total_rows += 1
        st0 = str(ws0.cell(r, c0["status"]).value or "").strip()
        if st0 == "已取得":
            hist_ok += 1
            if st1 != "已取得" or ws0.cell(r, pdf_col).value != ws1.cell(r, pdf_col).value:
                errs.append(f"historical_row_modified:{r}")
        elif st1 == "已取得":
            new_ok += 1
            rel = str(ws1.cell(r, pdf_col).value or "").strip()
            seen_rels.add(rel)
            fp = out_dir / rel.replace("/", os.sep)
            rec_hint = {
                "doi": str(ws1.cell(r, c1["doi"]).value or "").strip() if "doi" in c1 else "",
                "title": str(ws1.cell(r, c1["title"]).value or "").strip() if "title" in c1 else "",
            }
            ok, _, _, _, rej = verify_pdf(fp, rec_hint, strict_first_page=strict_first_page)
            if not rel.startswith("正文 PDF/") or not ok:
                errs.append(f"row_{r}_bad_pdf:{rel}({rej})")
        else:
            still_miss += 1

    disk_pdfs = sorted(pdf_dir.glob("*.pdf")) if pdf_dir.is_dir() else []
    if len(disk_pdfs) != new_ok or len(seen_rels) != new_ok:
        errs.append(f"pdf_count_mismatch(disk={len(disk_pdfs)},excel={new_ok},uniq={len(seen_rels)})")

    bibs = sorted(out_dir.glob("*.bib"))
    bib_name = bibs[0].name if len(bibs) == 1 else ""
    if len(bibs) != 1:
        errs.append(f"expected_1_bib_got_{len(bibs)}")
    else:
        _, orig_blks = split_bib_blocks(Path(entry["source_bib"]).read_text(encoding="utf-8-sig"))
        _, rem_blks = split_bib_blocks(bibs[0].read_text(encoding="utf-8-sig"))
        if len(rem_blks) != still_miss:
            errs.append(f"bib_count_mismatch({len(rem_blks)}!={still_miss})")
        it = iter([k for k, _ in orig_blks])
        if not all(k in it for k, _ in rem_blks):
            errs.append("bib_order_mismatch")

    log_path = out_dir / "下载日志.jsonl"
    logs = [json.loads(l) for l in log_path.read_text(encoding="utf-8").splitlines() if l.strip()] if log_path.is_file() else []
    tss = [x.get("ts", "") for x in logs]
    if tss != sorted(tss):
        errs.append("log_not_sorted")
    if new_ok + still_miss != input_missing:
        errs.append(f"eq1_fail:{new_ok}+{still_miss}!={input_missing}")
    if hist_ok + new_ok + still_miss != total_rows:
        errs.append(f"eq4_fail:{hist_ok}+{new_ok}+{still_miss}!={total_rows}")

    return {
        "group": grp, "excel_total": total_rows, "hist_acquired": hist_ok,
        "input_missing": input_missing, "new_acquired": new_ok,
        "cum_acquired": hist_ok + new_ok, "remaining_missing": still_miss,
        "completion_rate": f"{(hist_ok + new_ok) / max(1, total_rows) * 100:.2f}%",
        "bib_file": bib_name, "log_rows": len(logs),
        "status": "PASS" if not errs else "FAIL", "errors": "; ".join(errs),
    }

def main() -> None:
    ap = argparse.ArgumentParser(description="Multi-folder 4-deliverable generator & dual reconciler.")
    ap.add_argument("--manifest", default="", help="Optional manifest JSON (defaults to <state-dir>/manifest.json)")
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--out-root", required=True)
    ap.add_argument("--verify-only", action="store_true", help="Independently audit delivered outputs on disk without writing deliverables")
    ap.add_argument("--strict-first-page", action="store_true", help="Enforce strict first-page DOI/title identity check during delivery")
    args = ap.parse_args()
    sd, out_root = Path(args.state_dir), Path(args.out_root)
    manifest_path = Path(args.manifest) if args.manifest else (sd / "manifest.json")
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}. Pass --manifest or run Stage 0 triage_runner.py.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    tm = json.loads((sd / "triage_master.json").read_text(encoding="utf-8"))
    tm_by_grp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for x in tm:
        tm_by_grp[x["group"]].append(x)

    if args.verify_only:
        rows = [
            verify_delivered_group(e, len(tm_by_grp[e["group"]]), out_root, strict_first_page=args.strict_first_page)
            for e in manifest
        ]
    else:
        rr_path = sd / "rescued_registry.jsonl"
        al_path = sd / "attempt_log.jsonl"
        rr = {
            r["uid"]: r
            for r in (json.loads(l) for l in (rr_path.read_text(encoding="utf-8").splitlines() if rr_path.is_file() else []) if l.strip())
        }
        al_by_uid: dict[str, list[dict[str, Any]]] = defaultdict(list)
        if al_path.is_file():
            for l in al_path.read_text(encoding="utf-8").splitlines():
                if l.strip():
                    a = json.loads(l)
                    al_by_uid[a["uid"]].append(a)
        rows = [deliver_group(e, tm_by_grp[e["group"]], rr, al_by_uid, out_root, strict_first_page=args.strict_first_page) for e in manifest]

    csv_path = out_root / "final_reconciliation.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    all_pass = all(r["status"] == "PASS" for r in rows)
    print(json.dumps({"mode": "verify_only" if args.verify_only else "deliver", "groups": len(rows), "all_pass": all_pass, "csv": str(csv_path), "rows": rows}, ensure_ascii=False, indent=2))
    if not all_pass:
        raise SystemExit(1)

if __name__ == "__main__":
    main()

