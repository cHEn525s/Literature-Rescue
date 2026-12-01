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
COVER_PAGE_MARKERS = (
    "downloaded from", "this content downloaded", "ebsco publishing",
    "terms of use", "terms and conditions", "copyright clearance",
    "your use of the jstor", "single-user download",
)

def _tokens(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", (s or "").lower()))

def _compact_alnum(s: str) -> str:
    joined = re.sub(r"(?<=\w)[\-\u2010]\s*\n\s*(?=\w)", "", s or "")
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", joined.lower())

def _match_identity(blob: str, doi: str, title: str) -> tuple[bool, float, bool]:
    low = (blob or "").lower()
    compact = re.sub(r"\s+", "", low)
    doi_hit = bool(doi and doi in compact)
    if not doi_hit and doi and "/" in doi:
        suf = doi.split("/", 1)[-1]
        doi_hit = len(suf) >= 8 and suf in compact
    t_toks, p_toks = _tokens(title), _tokens(blob)
    ov = (len(t_toks & p_toks) / len(t_toks)) if t_toks else 0.0
    t_alnum = _compact_alnum(title)
    sub_hit = len(t_alnum) >= 12 and t_alnum in _compact_alnum(blob)
    return doi_hit, ov, sub_hit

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
        second = (doc[1].get_text("text") or "") if pages > 1 else ""
        text = "\n".join((doc[i].get_text("text") or "") for i in range(min(3, pages)))
        meta_raw = doc.metadata or {}
        meta_text = " ".join(str(meta_raw.get(k) or "") for k in ("title", "subject", "keywords")).strip()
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
    doi_hit, overlap, _ = _match_identity(text, doi, title)
    is_suppl = ("suppl" in doi) or bool(re.search(r"\b(abstract|poster|meeting|suppl)\b", journal))

    is_scan = len(text.strip()) < 120
    if pages <= 2 and is_suppl:
        vnote = "会议摘要"
    elif any(k in low for k in MANUSCRIPT_MARKERS):
        vnote = "作者接受稿 / 机构存档"
    elif is_scan:
        vnote = "出版社 PDF（扫描版）"
    else:
        vnote = "出版社 PDF"

    if not doi and not title:
        return (False, pages, "", vnote, "missing_identity_metadata") if strict_first_page else (True, pages, "basic_pdf_only", vnote, "")

    if is_scan:
        m_doi, m_ov, m_sub = _match_identity(meta_text, doi, title)
        if m_doi or m_sub or m_ov >= 0.7:
            return True, pages, f"metadata_verified_scan(doi={m_doi},ov={m_ov:.2f})", vnote, ""
        if pages >= 2:
            return True, pages, "scan_needs_visual_check", vnote, ""
        return False, pages, "", "", "single_page_scan_unverified"

    if strict_first_page:
        front_low = front.lower()
        check_blob = (front + "\n" + second) if (pages >= 2 and any(k in front_low for k in COVER_PAGE_MARKERS)) else front
        f_doi, f_ov, f_sub = _match_identity(check_blob, doi, title)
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
