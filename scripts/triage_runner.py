"""Stage 0 built-in triage runner: mix, clean dirty DOIs, repair SICI, recover No-DOI, and bucket.

Pure HTTP metadata sniffing only (zero PDF downloads, zero logins). Writes
`_state/triage_master.json` and `_state/triage_summary.json` and prints a concise summary.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import requests

from common import load_preset, norm_doi, norm_title, split_bib_blocks
from ledger import assign_initial_bucket, prefix_of

UA = "lit-rescue-kit/1.1 (mailto:research@example.org)"
_FIELD_RE = re.compile(r"(?im)^\s*([a-zA-Z_][a-zA-Z0-9_-]*)\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]*)\"|(\d+))")
_PMID_URL_RE = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d{5,9})", re.I)
_PMCID_RE = re.compile(r"\b(PMC\d{5,9})\b", re.I)


def parse_bib_fields(raw_block: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _FIELD_RE.finditer(raw_block):
        k = m.group(1).strip().lower()
        v = (m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else (m.group(4) or ""))).strip()
        v = re.sub(r"\s+", " ", v.replace("{", "").replace("}", ""))
        if k not in out or not out[k]:
            out[k] = v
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
        recs.append({
            "uid": f"{group}_{idx:04d}",
            "canonical_uid": f"{group}_{idx:04d}",
            "group": group,
            "source_bib": str(bib_path),
            "cite_key": cite_key or f"{group}_{idx:04d}",
            "title": f.get("title", ""),
            "journal": f.get("journal") or f.get("booktitle") or "",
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


def _make_session(proxy: str = "") -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
    if proxy:
        s.proxies.update({"http": proxy, "https": proxy})
    return s


def _crossref_lookup_title(sess: requests.Session, title: str, year: int, prefix_hint: str = "") -> str:
    if not title or len(title.strip()) < 10:
        return ""
    try:
        params: dict[str, Any] = {"query.title": title[:250], "rows": 3}
        if prefix_hint:
            params["filter"] = f"prefix:{prefix_hint}"
        r = sess.get("https://api.crossref.org/works", params=params, timeout=(6, 12))
        if not r.ok:
            return ""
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
            return cand_doi
    except Exception:
        pass
    return ""


def repair_sici_and_recover_missing_dois(recs: list[dict[str, Any]], sess: requests.Session) -> tuple[int, int]:
    sici_fixed, recovered = 0, 0
    for rec in recs:
        doi = rec["doi"]
        if doi and "(sici)" in doi and ";2-" not in doi:
            fixed = _crossref_lookup_title(sess, rec["title"], rec["year"], prefix_of(doi))
            if fixed and fixed != doi:
                rec["doi"] = fixed
                rec["doi_source"] = "crossref_sici_repair"
                sici_fixed += 1
        elif not doi and rec["title"]:
            found = _crossref_lookup_title(sess, rec["title"], rec["year"])
            if found:
                rec["doi"] = found
                rec["doi_source"] = "crossref_title_recovery"
                recovered += 1
    return sici_fixed, recovered


def sniff_oa_and_publishers(
    recs: list[dict[str, Any]],
    sess: requests.Session,
    unpaywall_email: str = "",
) -> None:
    by_doi: dict[str, list[dict[str, Any]]] = {}
    for r in recs:
        if r["doi"] and r["uid"] == r["canonical_uid"]:
            by_doi.setdefault(r["doi"], []).append(r)
    dois = list(by_doi.keys())
    for i in range(0, len(dois), 100):
        batch = dois[i:i + 100]
        try:
            resp = sess.post(
                "https://api.semanticscholar.org/graph/v1/paper/batch",
                params={"fields": "externalIds,isOpenAccess,openAccessPdf"},
                json={"ids": [f"DOI:{d}" for d in batch]},
                timeout=(8, 20),
            )
            if resp.ok:
                for d, item in zip(batch, resp.json()):
                    if not isinstance(item, dict):
                        continue
                    pdf_url = ((item.get("openAccessPdf") or {}).get("url") or "").strip()
                    pmcid = ((item.get("externalIds") or {}).get("PubMedCentral") or "").strip()
                    for rec in by_doi[d]:
                        if pmcid and not rec["pmcid"]:
                            rec["pmcid"] = pmcid if pmcid.upper().startswith("PMC") else f"PMC{pmcid}"
                        if item.get("isOpenAccess") or pdf_url:
                            rec["oa_hit"] = True
                            if pdf_url and pdf_url not in rec["oa_links"]:
                                rec["oa_links"].append(pdf_url)
        except Exception:
            pass
    for i in range(0, len(dois), 40):
        batch = dois[i:i + 40]
        filt = "|".join(f"https://doi.org/{d}" for d in batch)
        try:
            resp = sess.get(
                "https://api.openalex.org/works",
                params={"filter": f"doi:{filt}", "per-page": 50, "select": "doi,open_access,best_oa_location,primary_location"},
                timeout=(8, 20),
            )
            if resp.ok:
                for item in resp.json().get("results", []):
                    d = norm_doi(item.get("doi"))
                    if d not in by_doi:
                        continue
                    oa = item.get("open_access") or {}
                    best = item.get("best_oa_location") or {}
                    prim = item.get("primary_location") or {}
                    pub = ((prim.get("source") or {}).get("host_organization_name") or "").strip()
                    pdf_u = (best.get("pdf_url") or oa.get("oa_url") or "").strip()
                    for rec in by_doi[d]:
                        if pub and not rec["publisher"]:
                            rec["publisher"] = pub
                        if oa.get("is_oa") or pdf_u:
                            rec["oa_hit"] = True
                            if pdf_u and pdf_u not in rec["oa_links"]:
                                rec["oa_links"].append(pdf_u)
        except Exception:
            pass
    if unpaywall_email and "@" in unpaywall_email and "example." not in unpaywall_email.lower():
        for d, group_recs in by_doi.items():
            if any(r["oa_hit"] for r in group_recs):
                continue
            try:
                resp = sess.get(f"https://api.unpaywall.org/v2/{d}", params={"email": unpaywall_email}, timeout=(5, 10))
                if resp.ok:
                    data = resp.json()
                    best = data.get("best_oa_location") or {}
                    pdf_u = (best.get("url_for_pdf") or best.get("url") or "").strip()
                    if data.get("is_oa") or pdf_u:
                        for rec in group_recs:
                            rec["oa_hit"] = True
                            if pdf_u and pdf_u not in rec["oa_links"]:
                                rec["oa_links"].append(pdf_u)
            except Exception:
                pass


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
                rec["oa_hit"] = canon["oa_hit"]
                rec["oa_links"] = list(canon["oa_links"])
                rec["pmcid"] = rec["pmcid"] or canon["pmcid"]
                dup_count += 1
            else:
                first_by_doi[doi] = rec
        pfx = prefix_of(doi)
        if pfx in prefix_map:
            rec["publisher"] = prefix_map[pfx].get("publisher") or rec["publisher"] or pfx
        elif not rec["publisher"]:
            rec["publisher"] = pfx or "NoDOI"
        b = assign_initial_bucket(rec)
        rec["initial_bucket"] = b
        rec["current_bucket"] = b

    canonical = [r for r in recs if r["uid"] == r["canonical_uid"]]
    return {
        "total_records": len(recs),
        "canonical_unique": len(canonical),
        "duplicate_dois": dup_count,
        "doi_cleaned": sum(1 for r in recs if r.get("doi_cleaned")),
        "buckets_canonical": dict(Counter(r["initial_bucket"] for r in canonical)),
        "top_publishers": dict(Counter(r["publisher"] for r in canonical).most_common(10)),
    }


def collect_inputs(args: argparse.Namespace) -> list[tuple[str, Path]]:
    pairs: list[tuple[str, Path]] = []
    if args.manifest:
        for e in json.loads(Path(args.manifest).read_text(encoding="utf-8-sig")):
            pairs.append((str(e["group"]), Path(e["source_bib"])))
    for raw in args.input or []:
        p = Path(raw)
        if p.is_file() and p.suffix.lower() == ".bib":
            pairs.append((p.parent.name or p.stem, p))
        elif p.is_dir():
            for bp in sorted(p.rglob("*.bib")):
                pairs.append((bp.parent.name or bp.stem, bp))
    return pairs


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
    if not args.offline:
        sess = _make_session(args.proxy)
        sici_fixed, no_doi_recovered = repair_sici_and_recover_missing_dois(recs, sess)
        # Preliminary dedup before OA sniff so duplicate DOIs are only queried once
        seen: dict[str, str] = {}
        for r in recs:
            if r["doi"]:
                r["canonical_uid"] = seen.setdefault(r["doi"], r["uid"])
        sniff_oa_and_publishers(recs, sess, args.unpaywall_email)

    summary = deduplicate_and_bucket(recs, preset)
    summary["sici_repaired"] = sici_fixed
    summary["no_doi_recovered"] = no_doi_recovered

    sd = Path(args.state_dir)
    sd.mkdir(parents=True, exist_ok=True)
    (sd / "triage_master.json").write_text(json.dumps(recs, ensure_ascii=False, indent=2), encoding="utf-8")
    (sd / "triage_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage 0 triage: mix, clean dirty DOIs, repair SICI, recover No-DOI, and bucket.")
    ap.add_argument("--state-dir", required=True, help="Output workspace _state/ directory")
    ap.add_argument("--manifest", default="", help="Optional manifest JSON ([{group, source_bib, ...}])")
    ap.add_argument("--input", action="append", default=[], help="One or more .bib files or directories")
    ap.add_argument("--preset", default="", help="Optional preset JSON for publisher prefix mapping")
    ap.add_argument("--proxy", default="", help="Optional HTTP/SOCKS proxy URL for Stage 0 sniffing")
    ap.add_argument("--unpaywall-email", default="", help="Optional real email for Unpaywall OA lookup")
    ap.add_argument("--offline", action="store_true", help="Skip network lookups (local parse, clean & bucket only)")
    print(json.dumps(run_triage(ap.parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
