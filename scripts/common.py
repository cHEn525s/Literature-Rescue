"""Shared normalization, BibTeX verbatim splitter, and 7-class failure taxonomy."""

from __future__ import annotations

import html
import json
import re
import unicodedata
from pathlib import Path
from typing import Any

DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$", re.I)
_DIRTY_DOI_TAIL_RE = re.compile(
    r"(?:</?[a-z][^>]*>?|/?pt-article|\s*\[(?:doi|pii)\]|(?:\?|#)\S*)+$",
    re.I,
)

FAIL_TAXONOMY: dict[str, tuple[str, str]] = {
    "institution_no_subscription": ("机构无订阅", "订阅/付费"),
    "grey_miss_needs_inst": ("机构无订阅", "订阅/付费"),
    "site_403_cloudflare": ("站点 403/Cloudflare 验证未完成", "会话/网络"),
    "cloudflare_stop_loss_skipped": ("站点 403/Cloudflare 验证未完成", "会话/网络"),
    "site_403_or_challenge": ("站点 403/Cloudflare 验证未完成", "会话/网络"),
    "pmc_antibot_pow_gate": ("站点 403/Cloudflare 验证未完成", "会话/网络"),
    "pmc_pow_or_cf_blocked": ("站点 403/Cloudflare 验证未完成", "会话/网络"),
    "cloudflare_403_and_grey_miss": ("站点 403/Cloudflare 验证未完成", "会话/网络"),
    "cloudflare_blocked": ("站点 403/Cloudflare 验证未完成", "会话/网络"),
    "publisher_http_403_blocked": ("站点 403/Cloudflare 验证未完成", "会话/网络"),
    "turnstile_or_not_found": ("站点 403/Cloudflare 验证未完成", "会话/网络"),
    "no_online_pdf_found": ("无 DOI/PMID 或无在线 PDF 版本", "未识别"),
    "no_pdf_html_only": ("无 DOI/PMID 或无在线 PDF 版本", "未识别"),
    "no_doi_pmid_no_online_pdf": ("无 DOI/PMID 或无在线 PDF 版本", "未识别"),
    "site_ssl_eof_error": ("PDF 下载/查看器失败", "会话/网络"),
    "ovid_pdf_entry_unrecognized": ("PDF 下载/查看器失败", "未识别"),
    "pdf_entry_unrecognized": ("PDF 下载/查看器失败", "未识别"),
    "pdfft_download_timeout": ("PDF 下载/查看器失败", "超时"),
    "oa_link_dead_or_no_pdf": ("PDF 下载/查看器失败", "未识别"),
    "network_error": ("PDF 下载/查看器失败", "超时"),
    "verify_mismatch": ("候选 PDF 不符", "未识别"),
    "verify_rejected": ("候选 PDF 不符", "未识别"),
    "verify_placeholder": ("候选 PDF 不符", "未识别"),
    "doi_not_found_404": ("题录未定位", "未识别"),
    "campus_not_recognized": ("校园网身份未识别（待转 CARSI/WebVPN）", "会话/网络"),
    "a3_unconfirmed_pdf_availability": ("无 DOI 文献访问受限待复核", "会话/网络"),
    "a3_public_miss_needs_aggregator": ("无 DOI 公开网未命中（转聚合库）", "未识别"),
    "aggregator_miss": ("机构无订阅", "订阅/付费"),
    "deferred_wave5c_part2": ("长尾出版商暂缓（WebVPN 冷却停损）", "会话/网络"),
}

def norm_doi(doi: Any) -> str:
    if not doi:
        return ""
    s = html.unescape(str(doi))
    s = re.sub(r"[\u200b-\u200d\ufeff]", "", s).strip()
    s = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)", "", s, flags=re.I).strip()
    s = s.lower()
    for _ in range(4):
        prev = s
        s = _DIRTY_DOI_TAIL_RE.sub("", s).strip()
        s = re.sub(r"[.,;:'\"\\]+$", "", s).strip()
        while s.endswith(")") and s.count(")") > s.count("("):
            s = s[:-1].strip()
        while s.endswith("]") and s.count("]") > s.count("["):
            s = s[:-1].strip()
        if s == prev:
            break
    if not DOI_RE.match(s):
        return ""
    return s

def is_valid_doi(doi: Any) -> bool:
    return bool(norm_doi(doi))

def norm_title(title: Any) -> str:
    if not title:
        return ""
    s = unicodedata.normalize("NFKC", str(title)).lower()
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", s)

def safe_filename_part(text: Any) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", str(text or "").strip())

def classify_failure(stage: str) -> tuple[str, str]:
    return FAIL_TAXONOMY.get(stage or "", ("PDF 下载/查看器失败", "会话/网络"))

def split_bib_blocks(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Losslessly split BibTeX text into (preamble, [(cite_key, raw_block), ...])."""
    blocks, preamble, i, n, first_at = [], "", 0, len(text), True
    while i < n:
        m = re.search(r"(?m)^\s*@([a-zA-Z]+)\s*\{", text[i:])
        if not m:
            break
        start = i + m.start()
        if first_at and start > 0:
            preamble = text[:start]
        first_at = False
        depth, j = 0, i + m.end() - 1
        while j < n:
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    j += 1
                    break
            j += 1
        while j < n and text[j] in "\r\n":
            j += 1
        blk = text[start:j]
        km = re.match(r"\s*@[a-zA-Z]+\s*\{\s*([^,\s]+)\s*,", blk)
        blocks.append((km.group(1) if km else "", blk))
        i = j
    return preamble, blocks

def load_preset(preset_path: str | Path) -> dict[str, Any]:
    return json.loads(Path(preset_path).read_text(encoding="utf-8-sig"))
