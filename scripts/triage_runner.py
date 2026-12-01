"""Stage 0 built-in triage runner: mix, clean dirty DOIs, repair SICI, recover No-DOI, and bucket.

Pure HTTP metadata sniffing only (zero PDF downloads, zero logins). Writes
`_state/triage_master.json` and `_state/triage_summary.json` and prints a concise summary.
"""

from __future__ import annotations

import argparse
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests

from common import load_preset, norm_doi, norm_title, split_bib_blocks
from ledger import assign_initial_bucket, evaluate_holding, prefix_of

DEFAULT_CONTACT_EMAIL = "research@example.org"
_PMID_URL_RE = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d{5,9})", re.I)
_PMCID_RE = re.compile(r"\b(PMC\d{5,9})\b", re.I)
_ISSN_RE = re.compile(r"\b(\d{4}-?\d{3}[\dxX])\b")
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


def _norm_issn(raw: str) -> str:
    m = _ISSN_RE.search(raw or "")
    if not m:
        return ""
    s = m.group(1).upper().replace("-", "")
    return f"{s[:4]}-{s[4:]}" if len(s) == 8 else ""


def parse_bib_fields(raw_block: str) -> dict[str, str]:
    """Parse BibTeX fields with arbitrary nested braces."""
    out: dict[str, str] = {}
    first_comma = raw_block.find(",")
    if first_comma < 0:
        return out
    i, n = first_comma + 1, len(raw_block)
    while i < n:
        m = re.match(r"\s*([a-zA-Z_][a-zA-Z0-9_-]*)\s*=\s*", raw_block[i:])
        if not m:
            i += 1
            continue
        key = m.group(1).strip().lower()
        i += m.end()
        if i >= n:
            break
        val = ""
        if raw_block[i] == "{":
            depth, start = 1, i + 1
            i += 1
            while i < n and depth > 0:
                if raw_block[i] == "{":
                    depth += 1
                elif raw_block[i] == "}":
                    depth -= 1
                i += 1
            val = raw_block[start:max(start, i - 1)]
        elif raw_block[i] == '"':
            start = i + 1
            i += 1
            while i < n and not (raw_block[i] == '"' and raw_block[i - 1] != "\\"):
                i += 1
            val = raw_block[start:i]
            i += 1
        else:
            start = i
            while i < n and raw_block[i] not in ",}\r\n":
                i += 1
            val = raw_block[start:i]
        val = re.sub(r"\s+", " ", val.replace("{", "").replace("}", "")).strip()
        if key not in out or not out[key]:
            out[key] = val
    return out


def parse_bib_file(bib_path: Path, group: str) -> list[dict[str, Any]]:
    _, blocks = split_bib_blocks(bib_path.read_text(encoding="utf-8-sig"))
    recs: list[dict[str, Any]] = []
    for idx, (cite_key, blk) in enumerate(blocks, start=1):
        f = parse_bib_fields(blk)
        raw_doi = f.get("doi", "")
        doi = norm_doi(raw_doi)
        ym = re.search(r"(19|20)\d{2}", f.get("year", ""))
        year = int(ym.group(0)) if ym else 0
        url = f.get("url", "")
        pmid = re.sub(r"\D+", "", f.get("pmid", ""))
        if not pmid and url:
            pm = _PMID_URL_RE.search(url)
            if pm:
                pmid = pm.group(1)
        pmcid = ""
        pm_m = _PMCID_RE.search(f.get("pmcid", "") + " " + url + " " + f.get("note", ""))
        if pm_m:
            pmcid = pm_m.group(1).upper()
        issn = _norm_issn(f.get("issn", "")) or _norm_issn(f.get("eissn", ""))
        eissn = _norm_issn(f.get("eissn", ""))
        recs.append({
            "uid": f"{group}_{idx:04d}",
            "canonical_uid": f"{group}_{idx:04d}",
            "group": group,
            "source_bib": str(bib_path),
            "cite_key": cite_key or f"{group}_{idx:04d}",
            "title": f.get("title", ""),
            "author": f.get("author", ""),
            "journal": f.get("journal") or f.get("booktitle") or "",
            "issn": issn,
            "eissn": eissn,
            "volume": f.get("volume", ""),
            "pages": f.get("pages", ""),
            "year": year,
            "doi": doi,
            "original_doi": raw_doi,
            "doi_cleaned": bool(raw_doi.strip() and doi and raw_doi.strip().lower() != doi),
            "doi_source": "bib" if doi else "",
            "pmid": pmid,
            "pmcid": pmcid,
            "url": url,
            "oa_hit": False,
            "oa_links": [],
            "publisher": "",
            "holding_status": "unknown",
            "holding_portal": "",
            "recommended_portal": "",
            "skip_b2_direct": False,
            "initial_bucket": "",
            "current_bucket": "",
            "terminal": False,
        })
    return recs


def _title_overlap(a: str, b: str) -> float:
    ta = set(re.findall(r"[a-z0-9]{3,}", (a or "").lower()))
    tb = set(re.findall(r"[a-z0-9]{3,}", (b or "").lower()))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(len(ta), len(tb))


def _make_session(proxy: str = "", contact_email: str = "") -> requests.Session:
    email = (contact_email or "").strip() or DEFAULT_CONTACT_EMAIL
    s = requests.Session()
    s.headers.update({"User-Agent": f"literature-rescue/1.2 (mailto:{email})"})
    if proxy:
        s.proxies.update({"http": proxy, "https": proxy})
    return s


def _request_with_retry(
    sess: requests.Session,
    method: str,
    url: str,
    retries: int = 3,
    base_delay: float = 1.5,
    **kwargs: Any,
) -> requests.Response | None:
    for attempt in range(retries):
        try:
            r = sess.request(method, url, **kwargs)
            if r.ok:
                return r
            if r.status_code not in _RETRY_STATUS:
                return r
            ra = r.headers.get("Retry-After", "")
            wait = float(ra) if ra.replace(".", "", 1).isdigit() else base_delay * (2 ** attempt)
            time.sleep(min(wait, 15.0))
        except Exception:
            if attempt + 1 < retries:
                time.sleep(base_delay * (2 ** attempt))
    return None


def _apply_meta_backfill(rec: dict[str, Any], meta: dict[str, Any]) -> None:
    if meta.get("year") and not rec.get("year"):
        rec["year"] = int(meta["year"])
    if meta.get("issn") and not rec.get("issn"):
        rec["issn"] = _norm_issn(meta["issn"])
    if meta.get("pmcid") and not rec.get("pmcid"):
        pmc = str(meta["pmcid"]).strip().upper()
        rec["pmcid"] = pmc if pmc.startswith("PMC") else f"PMC{pmc}"
    if meta.get("pmid") and not rec.get("pmid"):
        rec["pmid"] = re.sub(r"\D+", "", str(meta["pmid"]))


def _crossref_lookup_title(
    sess: requests.Session, title: str, year: int, prefix_hint: str = "", stats: Counter[str] | None = None,
) -> dict[str, Any]:
    if not title or len(title.strip()) < 10:
        return {}
    params: dict[str, Any] = {"query.title": title[:250], "rows": 3}
    if prefix_hint:
        params["filter"] = f"prefix:{prefix_hint}"
    r = _request_with_retry(sess, "GET", "https://api.crossref.org/works", params=params, timeout=(6, 12))
    if not r or not r.ok:
        if stats is not None:
            stats["crossref_lookup_errors"] += 1
        return {}
    try:
        for item in (r.json().get("message") or {}).get("items", []):
            cand_title = " ".join(item.get("title") or [])
            cand_doi = norm_doi(item.get("DOI"))
            if not cand_doi:
                continue
            ov = _title_overlap(title, cand_title)
            if ov < 0.85 and norm_title(title) != norm_title(cand_title):
                continue
            parts = ((item.get("issued") or {}).get("date-parts") or [[]])[0]
            cy = int(parts[0]) if parts and parts[0] else 0
            if year and cy and abs(year - cy) > 1:
                continue
            issns = item.get("ISSN") or []
            return {"doi": cand_doi, "year": cy, "issn": issns[0] if issns else ""}
    except Exception:
        if stats is not None:
            stats["crossref_lookup_errors"] += 1
    return {}


def _epmc_lookup_by_pmids(
    sess: requests.Session, recs: list[dict[str, Any]], stats: Counter[str],
) -> int:
    by_pmid: dict[str, list[dict[str, Any]]] = {}
    for rec in recs:
        if not rec["doi"] and rec.get("pmid"):
            by_pmid.setdefault(rec["pmid"], []).append(rec)
    pmids = list(by_pmid.keys())
    recovered = 0
    for i in range(0, len(pmids), 25):
        batch = pmids[i:i + 25]
        q = "(" + " OR ".join(f"EXT_ID:{p}" for p in batch) + ") AND SRC:MED"
        r = _request_with_retry(
            sess, "GET", "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
            params={"query": q, "format": "json", "resultType": "core", "pageSize": len(batch) + 5},
            timeout=(8, 15),
        )
        if not r or not r.ok:
            stats["epmc_pmid_failed_batches"] += 1
            continue
        try:
            for item in ((r.json().get("resultList") or {}).get("result") or []):
                pmid = re.sub(r"\D+", "", str(item.get("pmid") or item.get("id") or ""))
                doi = norm_doi(item.get("doi"))
                if pmid not in by_pmid:
                    continue
                jinfo = (item.get("journalInfo") or {}).get("journal") or {}
                meta = {
                    "year": int(item.get("pubYear") or 0) if str(item.get("pubYear") or "").isdigit() else 0,
                    "issn": jinfo.get("issn") or jinfo.get("essn") or "",
                    "pmcid": item.get("pmcid") or "",
                }
                for rec in by_pmid[pmid]:
                    _apply_meta_backfill(rec, meta)
                    if doi and not rec["doi"]:
                        rec["doi"] = doi
                        rec["doi_source"] = "epmc_pmid_recovery"
                        recovered += 1
        except Exception:
            stats["epmc_pmid_failed_batches"] += 1
    return recovered


def _epmc_lookup_title(sess: requests.Session, title: str, year: int, stats: Counter[str]) -> dict[str, Any]:
    if not title or len(title.strip()) < 10:
        return {}
    clean_q = re.sub(r'["()]+', " ", title[:200]).strip()
    r = _request_with_retry(
        sess, "GET", "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        params={"query": f'TITLE:"{clean_q}"', "format": "json", "resultType": "core", "pageSize": 3},
        timeout=(6, 12),
    )
    if not r or not r.ok:
        stats["epmc_title_lookup_errors"] += 1
        return {}
    try:
        for item in ((r.json().get("resultList") or {}).get("result") or []):
            cand_doi = norm_doi(item.get("doi"))
            cand_title = str(item.get("title") or "")
            if not cand_doi:
                continue
            if _title_overlap(title, cand_title) < 0.85 and norm_title(title) != norm_title(cand_title):
                continue
            cy = int(item.get("pubYear") or 0) if str(item.get("pubYear") or "").isdigit() else 0
            if year and cy and abs(year - cy) > 1:
                continue
            jinfo = (item.get("journalInfo") or {}).get("journal") or {}
            return {"doi": cand_doi, "year": cy, "issn": jinfo.get("issn") or jinfo.get("essn") or "", "pmcid": item.get("pmcid") or "", "pmid": item.get("pmid") or ""}
    except Exception:
        stats["epmc_title_lookup_errors"] += 1
    return {}


def _openalex_lookup_title(sess: requests.Session, title: str, year: int, stats: Counter[str]) -> dict[str, Any]:
    if not title or len(title.strip()) < 10:
        return {}
    r = _request_with_retry(
        sess, "GET", "https://api.openalex.org/works",
        params={"search": title[:220], "per-page": 3, "select": "doi,title,publication_year,primary_location,ids"},
        timeout=(6, 12),
    )
    if not r or not r.ok:
        stats["openalex_title_lookup_errors"] += 1
        return {}
    try:
        for item in r.json().get("results", []):
            cand_doi = norm_doi(item.get("doi"))
            cand_title = str(item.get("title") or "")
            if not cand_doi:
                continue
            if _title_overlap(title, cand_title) < 0.85 and norm_title(title) != norm_title(cand_title):
                continue
            cy = int(item.get("publication_year") or 0)
            if year and cy and abs(year - cy) > 1:
                continue
            src = ((item.get("primary_location") or {}).get("source") or {})
            return {"doi": cand_doi, "year": cy, "issn": src.get("issn_l") or (src.get("issn") or [""])[0]}
    except Exception:
        stats["openalex_title_lookup_errors"] += 1
    return {}


def repair_sici_and_recover_missing_dois(
    recs: list[dict[str, Any]], sess: requests.Session, stats: Counter[str] | None = None,
) -> tuple[int, int]:
    st = stats if stats is not None else Counter()
    sici_fixed = 0
    recovered = _epmc_lookup_by_pmids(sess, recs, st)
    for rec in recs:
        doi = rec["doi"]
        if doi and "(sici)" in doi and ";2-" not in doi:
            hit = _crossref_lookup_title(sess, rec["title"], rec["year"], prefix_of(doi), st)
            if hit.get("doi") and hit["doi"] != doi:
                rec["doi"] = hit["doi"]
                rec["doi_source"] = "crossref_sici_repair"
                _apply_meta_backfill(rec, hit)
                sici_fixed += 1
        elif not doi and rec["title"]:
            for src_name, fn in (
                ("crossref_title_recovery", lambda: _crossref_lookup_title(sess, rec["title"], rec["year"], "", st)),
                ("epmc_title_recovery", lambda: _epmc_lookup_title(sess, rec["title"], rec["year"], st)),
                ("openalex_title_recovery", lambda: _openalex_lookup_title(sess, rec["title"], rec["year"], st)),
            ):
                hit = fn()
                if hit.get("doi"):
                    rec["doi"] = hit["doi"]
                    rec["doi_source"] = src_name
                    _apply_meta_backfill(rec, hit)
                    recovered += 1
                    break
    return sici_fixed, recovered


def _sniff_epmc_by_dois(
    by_doi: dict[str, list[dict[str, Any]]], sess: requests.Session, stats: Counter[str],
) -> None:
    dois = list(by_doi.keys())
    for i in range(0, len(dois), 25):
        batch = dois[i:i + 25]
        q = " OR ".join(f'DOI:"{d}"' for d in batch)
        resp = _request_with_retry(
            sess, "GET", "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
            params={"query": q, "format": "json", "resultType": "core", "pageSize": len(batch) + 5},
            timeout=(8, 18),
        )
        if not resp or not resp.ok:
            stats["epmc_failed_batches"] += 1
            continue
        try:
            for item in ((resp.json().get("resultList") or {}).get("result") or []):
                d = norm_doi(item.get("doi"))
                if d not in by_doi:
                    continue
                jinfo = (item.get("journalInfo") or {}).get("journal") or {}
                meta = {
                    "year": int(item.get("pubYear") or 0) if str(item.get("pubYear") or "").isdigit() else 0,
                    "issn": jinfo.get("issn") or jinfo.get("essn") or "",
                    "pmcid": item.get("pmcid") or "",
                    "pmid": item.get("pmid") or "",
                }
                pdf_urls = [
                    str(u.get("url") or "").strip()
                    for u in ((item.get("fullTextUrlList") or {}).get("fullTextUrl") or [])
                    if isinstance(u, dict) and str(u.get("availabilityCode") or "").upper() == "OA"
                    and str(u.get("documentStyle") or "").lower() == "pdf" and u.get("url")
                ]
                is_oa = str(item.get("isOpenAccess") or "").upper() == "Y" or bool(pdf_urls)
                for rec in by_doi[d]:
                    _apply_meta_backfill(rec, meta)
                    if is_oa:
                        rec["oa_hit"] = True
                        for u in pdf_urls:
                            if u not in rec["oa_links"]:
                                rec["oa_links"].append(u)
        except Exception:
            stats["epmc_failed_batches"] += 1


def sniff_oa_and_publishers(
    recs: list[dict[str, Any]],
    sess: requests.Session,
    unpaywall_email: str = "",
    stats: Counter[str] | None = None,
) -> dict[str, int]:
    st = stats if stats is not None else Counter()
    by_doi: dict[str, list[dict[str, Any]]] = {}
    for r in recs:
        if r["doi"] and r["uid"] == r["canonical_uid"]:
            by_doi.setdefault(r["doi"], []).append(r)
    dois = list(by_doi.keys())
    for i in range(0, len(dois), 100):
        batch = dois[i:i + 100]
        resp = _request_with_retry(
            sess, "POST", "https://api.semanticscholar.org/graph/v1/paper/batch",
            params={"fields": "externalIds,isOpenAccess,openAccessPdf,year"},
            json={"ids": [f"DOI:{d}" for d in batch]}, timeout=(8, 20),
        )
        if not resp or not resp.ok:
            st["s2_failed_batches"] += 1
            continue
        try:
            for d, item in zip(batch, resp.json()):
                if not isinstance(item, dict):
                    continue
                pdf_url = ((item.get("openAccessPdf") or {}).get("url") or "").strip()
                ext = item.get("externalIds") or {}
                meta = {"pmcid": ext.get("PubMedCentral") or "", "pmid": ext.get("PubMed") or "", "year": item.get("year") or 0}
                for rec in by_doi[d]:
                    _apply_meta_backfill(rec, meta)
                    if item.get("isOpenAccess") or pdf_url:
                        rec["oa_hit"] = True
                        if pdf_url and pdf_url not in rec["oa_links"]:
                            rec["oa_links"].append(pdf_url)
        except Exception:
            st["s2_failed_batches"] += 1

    for i in range(0, len(dois), 40):
        batch = dois[i:i + 40]
        filt = "|".join(f"https://doi.org/{d}" for d in batch)
        resp = _request_with_retry(
            sess, "GET", "https://api.openalex.org/works",
            params={"filter": f"doi:{filt}", "per-page": 50, "select": "doi,publication_year,ids,open_access,best_oa_location,primary_location"},
            timeout=(8, 20),
        )
        if not resp or not resp.ok:
            st["openalex_failed_batches"] += 1
            continue
        try:
            for item in resp.json().get("results", []):
                d = norm_doi(item.get("doi"))
                if d not in by_doi:
                    continue
                oa, best, prim = item.get("open_access") or {}, item.get("best_oa_location") or {}, item.get("primary_location") or {}
                src = prim.get("source") or {}
                pub = (src.get("host_organization_name") or "").strip()
                pdf_u = (best.get("pdf_url") or oa.get("oa_url") or "").strip()
                ids = item.get("ids") or {}
                meta = {
                    "year": item.get("publication_year") or 0,
                    "issn": src.get("issn_l") or (src.get("issn") or [""])[0],
                    "pmid": ids.get("pmid") or "",
                    "pmcid": ids.get("pmcid") or "",
                }
                for rec in by_doi[d]:
                    _apply_meta_backfill(rec, meta)
                    if pub and not rec["publisher"]:
                        rec["publisher"] = pub
                    if oa.get("is_oa") or pdf_u:
                        rec["oa_hit"] = True
                        if pdf_u and pdf_u not in rec["oa_links"]:
                            rec["oa_links"].append(pdf_u)
        except Exception:
            st["openalex_failed_batches"] += 1

    _sniff_epmc_by_dois(by_doi, sess, st)

    if unpaywall_email and "@" in unpaywall_email and "example." not in unpaywall_email.lower():
        pending = [d for d, gr in by_doi.items() if not any(r["oa_hit"] for r in gr)]
        proxies = dict(sess.proxies)
        headers = dict(sess.headers)

        def _query_unpaywall(d: str) -> tuple[str, bool, str, bool]:
            time.sleep(0.08)
            s = requests.Session()
            s.headers.update(headers)
            if proxies:
                s.proxies.update(proxies)
            r = _request_with_retry(s, "GET", f"https://api.unpaywall.org/v2/{d}", params={"email": unpaywall_email}, retries=2, timeout=(5, 10))
            if not r:
                return d, False, "", True
            if not r.ok:
                return d, False, "", (r.status_code != 404)
            try:
                data = r.json()
                best = data.get("best_oa_location") or {}
                pdf_u = (best.get("url_for_pdf") or best.get("url") or "").strip()
                return d, bool(data.get("is_oa") or pdf_u), pdf_u, False
            except Exception:
                return d, False, "", True

        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(_query_unpaywall, d) for d in pending]
            for f in as_completed(futs):
                d, is_oa, pdf_u, err = f.result()
                if err:
                    st["unpaywall_failed"] += 1
                elif is_oa:
                    for rec in by_doi[d]:
                        rec["oa_hit"] = True
                        if pdf_u and pdf_u not in rec["oa_links"]:
                            rec["oa_links"].append(pdf_u)
    return dict(st)


def _merge_fields_to_canon(canon: dict[str, Any], dup: dict[str, Any]) -> None:
    for k in ("pmid", "pmcid", "issn", "eissn", "author", "journal", "volume", "pages", "publisher"):
        if not canon.get(k) and dup.get(k):
            canon[k] = dup[k]
    if not canon.get("year") and dup.get("year"):
        canon["year"] = dup["year"]
    if dup.get("oa_hit"):
        canon["oa_hit"] = True
    for u in dup.get("oa_links") or []:
        if u and u not in canon["oa_links"]:
            canon["oa_links"].append(u)


def deduplicate_and_bucket(recs: list[dict[str, Any]], preset: dict[str, Any]) -> dict[str, Any]:
    prefix_map = (preset.get("channels") or {}).get("biomedical_prefix_routing") or {}
    first_by_doi: dict[str, dict[str, Any]] = {}
    dup_count = 0
    for rec in recs:
        doi = rec["doi"]
        if doi:
            if doi in first_by_doi:
                canon = first_by_doi[doi]
                rec["canonical_uid"] = canon["uid"]
                _merge_fields_to_canon(canon, rec)
                dup_count += 1
            else:
                rec["canonical_uid"] = rec["uid"]
                first_by_doi[doi] = rec

    for rec in recs:
        doi = rec["doi"]
        if doi and rec["uid"] != rec["canonical_uid"]:
            canon = first_by_doi[doi]
            for k in ("pmid", "pmcid", "issn", "eissn", "year", "oa_hit", "publisher"):
                if canon.get(k) and not rec.get(k):
                    rec[k] = canon[k]
            rec["oa_hit"] = bool(canon["oa_hit"])
            rec["oa_links"] = list(canon["oa_links"])
        pfx = prefix_of(doi)
        if pfx in prefix_map:
            rec["publisher"] = prefix_map[pfx].get("publisher") or rec["publisher"] or pfx
        elif not rec["publisher"]:
            rec["publisher"] = pfx or "NoDOI"
        rec.update(evaluate_holding(rec, preset))
        b = assign_initial_bucket(rec, preset)
        rec["initial_bucket"] = b
        rec["current_bucket"] = b

    canonical = [r for r in recs if r["uid"] == r["canonical_uid"]]
    return {
        "total_records": len(recs),
        "canonical_unique": len(canonical),
        "duplicate_dois": dup_count,
        "doi_cleaned": sum(1 for r in recs if r.get("doi_cleaned")),
        "buckets_canonical": dict(Counter(r["initial_bucket"] for r in canonical)),
        "holding_summary": dict(Counter(r.get("holding_status") or "unknown" for r in canonical)),
        "top_publishers": dict(Counter(r["publisher"] for r in canonical).most_common(10)),
    }


def collect_inputs(args: argparse.Namespace) -> list[tuple[str, Path]]:
    raw_pairs: list[tuple[str, Path]] = []
    if args.manifest:
        for e in json.loads(Path(args.manifest).read_text(encoding="utf-8-sig")):
            raw_pairs.append((str(e["group"]), Path(e["source_bib"])))
    for raw in args.input or []:
        p = Path(raw)
        if p.is_file() and p.suffix.lower() == ".bib":
            raw_pairs.append((p.parent.name or p.stem, p))
        elif p.is_dir():
            for bp in sorted(p.rglob("*.bib")):
                raw_pairs.append((bp.parent.name or bp.stem, bp))
    counts = Counter(g for g, _ in raw_pairs)
    seen: Counter[str] = Counter()
    pairs: list[tuple[str, Path]] = []
    for g, bp in raw_pairs:
        if counts[g] > 1:
            cand = f"{g}__{bp.stem}"
            seen[cand] += 1
            grp = f"{cand}_{seen[cand]}" if seen[cand] > 1 else cand
        else:
            grp = g
        pairs.append((grp, bp))
    return pairs


def _find_group_xlsx(bib_path: Path) -> str:
    parent = bib_path.parent
    preferred = parent / "下载情况.xlsx"
    if preferred.is_file():
        return str(preferred.resolve())
    cands = sorted(p for p in parent.glob("*.xlsx") if not p.name.startswith("~$"))
    return str(cands[0].resolve()) if cands else ""


def _build_auto_manifest(pairs: list[tuple[str, Path]], orig_manifest: str = "") -> tuple[list[dict[str, str]], list[str]]:
    orig_by_grp: dict[str, dict[str, Any]] = {}
    if orig_manifest and Path(orig_manifest).is_file():
        for e in json.loads(Path(orig_manifest).read_text(encoding="utf-8-sig")):
            if isinstance(e, dict) and e.get("group"):
                orig_by_grp[str(e["group"])] = e
    manifest: list[dict[str, str]] = []
    missing_xlsx: list[str] = []
    for grp, bp in pairs:
        oe = orig_by_grp.get(grp, {})
        xlsx = str(oe.get("source_xlsx") or "").strip() or _find_group_xlsx(bp)
        if not xlsx:
            missing_xlsx.append(grp)
        manifest.append({
            "group": grp,
            "source_bib": str(bp.resolve()),
            "source_xlsx": xlsx,
            "delivery_name": str(oe.get("delivery_name") or f"交付{grp}-rescue"),
        })
    return manifest, missing_xlsx


def run_triage(args: argparse.Namespace) -> dict[str, Any]:
    pairs = collect_inputs(args)
    if not pairs:
        raise ValueError("No .bib inputs found. Pass --manifest or --input <file-or-dir>.")
    preset_path = Path(args.preset) if args.preset else (Path(__file__).resolve().parent.parent / "presets" / "university_biomedical.example.json")
    preset = load_preset(preset_path) if preset_path.is_file() else {}

    recs: list[dict[str, Any]] = []
    for grp, bp in pairs:
        recs.extend(parse_bib_file(bp, grp))

    sici_fixed, no_doi_recovered = 0, 0
    sniff_stats: Counter[str] = Counter()
    if not args.offline:
        contact = getattr(args, "contact_email", "") or args.unpaywall_email
        sess = _make_session(args.proxy, contact)
        sici_fixed, no_doi_recovered = repair_sici_and_recover_missing_dois(recs, sess, sniff_stats)
        # Preliminary dedup before OA sniff so duplicate DOIs are only queried once
        seen: dict[str, str] = {}
        for r in recs:
            if r["doi"]:
                r["canonical_uid"] = seen.setdefault(r["doi"], r["uid"])
        sniff_oa_and_publishers(recs, sess, args.unpaywall_email, sniff_stats)

    summary = deduplicate_and_bucket(recs, preset)
    summary["sici_repaired"] = sici_fixed
    summary["no_doi_recovered"] = no_doi_recovered
    summary["sniff_errors"] = dict(sniff_stats)

    sd = Path(args.state_dir)
    sd.mkdir(parents=True, exist_ok=True)
    manifest_rows, missing_xlsx = _build_auto_manifest(pairs, args.manifest)
    manifest_path = sd / "manifest.json"
    manifest_path.write_text(json.dumps(manifest_rows, ensure_ascii=False, indent=2), encoding="utf-8")
    summary["manifest_file"] = str(manifest_path)
    summary["manifest_missing_xlsx"] = missing_xlsx
    (sd / "triage_master.json").write_text(json.dumps(recs, ensure_ascii=False, indent=2), encoding="utf-8")
    (sd / "triage_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage 0 triage: mix, clean dirty DOIs, repair SICI, recover No-DOI, and bucket.")
    ap.add_argument("--state-dir", required=True, help="Output workspace _state/ directory")
    ap.add_argument("--manifest", default="", help="Optional manifest JSON ([{group, source_bib, ...}])")
    ap.add_argument("--input", action="append", default=[], help="One or more .bib files or directories")
    ap.add_argument("--preset", default="", help="Optional preset JSON for publisher/holding routing")
    ap.add_argument("--proxy", default="", help="Optional HTTP/SOCKS proxy URL for Stage 0 sniffing")
    ap.add_argument("--contact-email", default="", help="Optional contact email for Crossref/OpenAlex Polite Pool")
    ap.add_argument("--unpaywall-email", default="", help="Optional real email for Unpaywall OA lookup")
    ap.add_argument("--offline", action="store_true", help="Skip network lookups (local parse, clean & bucket only)")
    print(json.dumps(run_triage(ap.parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
