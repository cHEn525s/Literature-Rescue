"""Strict PyMuPDF PDF quality, preview-rejection, and DOI/title identity verifier."""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

import pymupdf

PREVIEW_MARKERS = (
    "limited to first page", "preview only", "get access",
    "purchase access", "sign in to view", "subscribe to read",
    "buy this article", "el texto completo no esta disponible",
)
MANUSCRIPT_MARKERS = (
    "author manuscript", "accepted manuscript", "nih-pa author",
    "europe pmc funders", "accepted article", "archived peer-reviewed",
)

def _tokens(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", (s or "").lower()))

def _compact_alnum(s: str) -> str:
    joined = re.sub(r"(?<=\w)[\-\u2010]\s*\n\s*(?=\w)", "", s or "")
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", joined.lower())

def verify_pdf(pdf_path: str | Path, rec: dict[str, Any] | None = None,
               min_bytes: int = 10240, max_pages: int = 150,
               strict_first_page: bool = False) -> tuple[bool, int, str, str, str]:
    """Return (ok, pages, verify_method, version_note, reject_reason)."""
    p = Path(pdf_path)
    if not p.is_file():
        return False, 0, "", "", "file_missing"
    sz = p.stat().st_size
    if sz < min_bytes:
        return False, 0, "", "", f"too_small({sz}B)"
    with p.open("rb") as f:
        if not f.read(5).startswith(b"%PDF-"):
            return False, 0, "", "", "not_pdf_magic"
    try:
        doc = pymupdf.open(str(p))
        pages = doc.page_count
        front = (doc[0].get_text("text") or "") if pages > 0 else ""
        text = "\n".join((doc[i].get_text("text") or "") for i in range(min(3, pages)))
        doc.close()
    except Exception as e:
        return False, 0, "", "", f"pymupdf_error:{e}"

    if pages <= 0:
        return False, 0, "", "", "zero_pages"
    if pages > max_pages:
        return False, pages, "", "", f"whole_issue_too_many_pages({pages})"
    low = text.lower()
    if pages == 1 and any(k in low for k in PREVIEW_MARKERS):
        return False, pages, "", "", "single_page_preview"

    rec = rec or {}
    doi = (rec.get("doi") or "").strip().lower()
    title = (rec.get("title") or "").strip()
    journal = (rec.get("journal") or "").lower()
    compact = re.sub(r"\s+", "", low)
    doi_hit = bool(doi and doi in compact)
    if not doi_hit and doi and "/" in doi:
        suf = doi.split("/", 1)[-1]
        doi_hit = len(suf) >= 8 and suf in compact

    t_toks, p_toks = _tokens(title), _tokens(text)
    overlap = (len(t_toks & p_toks) / len(t_toks)) if t_toks else 0.0
    is_suppl = ("suppl" in doi) or bool(re.search(r"\b(abstract|poster|meeting|suppl)\b", journal))

    if pages <= 2 and is_suppl:
        vnote = "会议摘要"
    elif any(k in low for k in MANUSCRIPT_MARKERS):
        vnote = "作者接受稿 / 机构存档"
    elif len(text.strip()) < 120:
        vnote = "出版社 PDF（扫描版）"
    else:
        vnote = "出版社 PDF"

    if not doi and not title:
        return (False, pages, "", vnote, "missing_identity_metadata") if strict_first_page else (True, pages, "basic_pdf_only", vnote, "")
    if strict_first_page:
        front_compact = re.sub(r"\s+", "", front.lower())
        f_doi = bool(doi and (doi in front_compact or ("/" in doi and len(doi.split("/", 1)[-1]) >= 8 and doi.split("/", 1)[-1] in front_compact)))
        f_toks = _tokens(front)
        f_ov = (len(t_toks & f_toks) / len(t_toks)) if t_toks else 0.0
        t_alnum = _compact_alnum(title)
        f_sub = len(t_alnum) >= 12 and t_alnum in _compact_alnum(front)
        if f_doi and (f_ov >= 0.4 or f_sub):
            return True, pages, f"first_page_doi+title({f_ov:.2f})", vnote, ""
        if f_doi:
            return True, pages, "first_page_doi", vnote, ""
        if f_sub or f_ov >= 0.6:
            return True, pages, f"first_page_title({f_ov:.2f})", vnote, ""
        return False, pages, "", "", f"first_page_identity_mismatch(doi={f_doi},overlap={f_ov:.2f})"
    if doi_hit and overlap >= 0.4:
        return True, pages, f"doi+title({overlap:.2f})", vnote, ""
    if doi_hit:
        return True, pages, "doi_exact", vnote, ""
    if overlap >= 0.55:
        return True, pages, f"title({overlap:.2f})", vnote, ""
    if len(text.strip()) < 120 and pages >= 2:
        return True, pages, "scan_needs_visual_check", vnote, ""
    return False, pages, "", "", f"identity_mismatch(doi={doi_hit},overlap={overlap:.2f})"

def main() -> None:
    ap = argparse.ArgumentParser(description="Verify PDF files with PyMuPDF.")
    ap.add_argument("paths", nargs="+", help="PDF files or directories to check")
    args = ap.parse_args()
    files = []
    for raw in args.paths:
        p = Path(raw)
        files.extend(sorted(p.rglob("*.pdf")) if p.is_dir() else [p])
    ok_n, bad = 0, []
    for f in files:
        ok, pg, vm, vn, rej = verify_pdf(f)
        if ok:
            ok_n += 1
        else:
            bad.append({"file": str(f), "pages": pg, "reason": rej})
    print(json.dumps({"total": len(files), "ok": ok_n, "bad": len(bad), "failures": bad[:20]}, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
