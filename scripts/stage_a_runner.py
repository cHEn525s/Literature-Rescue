"""Stage A built-in runner (Proxy Mode): A1 (OA/MDPI) -> A2 (<=2022 Grey) -> A3 (No-DOI) + Handoff Seal.

Runs single-lane buckets sequentially without switching networks, writes verified PDFs
to `_staging/<bucket>/` and `_state/`, routes failures via `Ledger`, and automatically
generates `<work-dir>/HANDOFF_TO_STAGE_B.md` for seamless Stage B handoff.
"""

from __future__ import annotations

import argparse
import datetime
import json
import random
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

import requests

from common import load_preset, norm_doi, safe_filename_part
from ledger import Ledger, _read_jsonl, assign_initial_bucket
from verify_pdf import verify_pdf

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
DEFAULT_SCIHUB_MIRRORS = ("https://sci-hub.vg", "https://sci-hub.st", "https://sci-hub.al", "https://sci-hub.ee")
_WALL_RE = re.compile(r"just a moment|cf-challenge|verify you are human|challenge-platform|turnstile|radware", re.I)
_PDF_HREF_RE = re.compile(
    r'(?:name=["\']citation_pdf_url["\']\s+content=["\']([^"\']+)|'
    r'content=["\']([^"\']+)["\']\s+name=["\']citation_pdf_url["\']|'
    r'(?:href|src|data)=["\']([^"\']*(?:\.pdf(?:\?[^"\']*)?|/article-pdf/|/doi/pdf|/pdfft)[^"\']*)["\'])',
    re.I,
)


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _make_session(proxy: str = "") -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    if proxy:
        s.proxies.update({"http": proxy, "https": proxy})
    return s


def _extract_links(html: str, base_url: str) -> list[str]:
    out: list[str] = []
    for groups in _PDF_HREF_RE.findall(html or ""):
        raw = next((g for g in groups if g), "").strip()
        if not raw or re.search(r"suppl|supporting|cover|issuepdf|\.js$", raw, re.I):
            continue
        u = urljoin(base_url, raw.replace("&amp;", "&"))
        if u not in out:
            out.append(u)
    return out[:4]


def _fetch_and_verify(
    sess: requests.Session,
    url: str,
    staging_dir: Path,
    rec: dict[str, Any],
    strict_first_page: bool = False,
    referer: str = "",
) -> tuple[str, dict[str, Any], str]:
    """Return (kind: 'pdf'|'html'|'blocked'|'error', payload_or_info, final_url)."""
    hdrs = {"Referer": referer} if referer else {}
    try:
        r = sess.get(url, headers=hdrs, timeout=(8, 25), allow_redirects=True)
    except requests.exceptions.SSLError as exc:
        return ("ssl_eof" if "EOF" in str(exc) else "error"), {"err": str(exc)[:100]}, url
    except requests.RequestException as exc:
        return "error", {"err": str(exc)[:100]}, url

    if r.status_code in (401, 403, 429):
        return "blocked", {"http": r.status_code}, r.url
    if r.status_code >= 400:
        return "error", {"http": r.status_code}, r.url
    if r.content[:5] == b"%PDF-" and len(r.content) >= 10240:
        staging_dir.mkdir(parents=True, exist_ok=True)
        fp = staging_dir / f"{rec['uid']}_{safe_filename_part(rec.get('doi') or rec.get('cite_key') or 'paper')}.pdf"
        fp.write_bytes(r.content)
        ok, pg, vm, vn, rej = verify_pdf(fp, rec, strict_first_page=strict_first_page)
        if ok:
            return "pdf", {"staging_pdf": str(fp), "pages": pg, "verify_method": vm, "version_note": vn, "source_url": r.url}, r.url
        fp.unlink(missing_ok=True)
        return "error", {"err": f"verify_rejected:{rej}"}, r.url
    head = r.text[:15000]
    if _WALL_RE.search(head):
        return "blocked", {"http": r.status_code, "wall": True}, r.url
    return "html", {"html": r.text[:250000]}, r.url


def _record(led: Ledger, bucket: str, channel: str, rec: dict[str, Any], status: str,
            info: dict[str, Any] | None = None, fail_stage: str = "", fail_reason: str = "") -> None:
    ts = _now_iso()
    info = info or {}
    if status == "success":
        led.record_rescue({
            "uid": rec["uid"], "doi": norm_doi(rec.get("doi")), "title": rec.get("title", ""),
            "group": rec.get("group", ""), "cite_key": rec.get("cite_key", ""),
            "bucket": bucket, "wave": bucket, "source": channel,
            "staging_pdf": info["staging_pdf"], "pdf_path": info["staging_pdf"],
            "source_url": info.get("source_url", ""), "pages": info["pages"],
            "verify_method": info["verify_method"], "version_note": info["version_note"], "ts": ts,
        })
    led.record_attempt({
        "uid": rec["uid"], "cite_key": rec.get("cite_key", ""), "doi": norm_doi(rec.get("doi")),
        "bucket": bucket, "wave": bucket, "channel": channel, "status": status,
        "fail_stage": fail_stage, "fail_reason": fail_reason, "pages": info.get("pages", 0), "ts": ts,
    })


def _try_crawl(sess: requests.Session, urls: list[str], staging_dir: Path, rec: dict[str, Any],
               strict_first_page: bool, sleep_sec: float = 0.0) -> tuple[dict[str, Any] | None, list[str]]:
    seen_kinds: list[str] = []
    for u in urls:
        if not u or not u.startswith(("http://", "https://")):
            continue
        if sleep_sec > 0:
            time.sleep(sleep_sec)
        kind, payload, final_url = _fetch_and_verify(sess, u, staging_dir, rec, strict_first_page)
        seen_kinds.append(kind)
        if kind == "pdf":
            return payload, seen_kinds
        if kind == "html":
            for child in _extract_links(payload.get("html", ""), final_url)[:3]:
                ck, cp, _ = _fetch_and_verify(sess, child, staging_dir, rec, strict_first_page, referer=final_url)
                seen_kinds.append(ck)
                if ck == "pdf":
                    return cp, seen_kinds
    return None, seen_kinds


def _run_a1(led: Ledger, sess: requests.Session, staging: Path, strict: bool) -> dict[str, int]:
    q = [r for r in led.next_queue("A1") if r["uid"] == r.get("canonical_uid", r["uid"])]
    counts: Counter[str] = Counter()
    mdpi_cd = 0.0
    for rec in q:
        doi = norm_doi(rec.get("doi"))
        urls: list[str] = []
        if doi.startswith("10.3390/"):
            if time.monotonic() < mdpi_cd:
                urls.extend(rec.get("oa_links") or [])
            else:
                try:
                    from scansci_pdf.pipeline import _mdpi_variants
                    urls.extend(_mdpi_variants(doi))
                except Exception:
                    pass
        if rec.get("pmcid"):
            pmcid = rec["pmcid"].upper()
            urls.append(f"https://pmc-oa-opendata.s3.amazonaws.com/{pmcid}.1/{pmcid}.1.pdf")
            urls.append(f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/pdf/")
        urls.extend(rec.get("oa_links") or [])
        if doi and not urls:
            urls.append(f"https://doi.org/{quote(doi, safe='/')}")
        hit, kinds = _try_crawl(sess, list(dict.fromkeys(urls))[:8], staging / "A1", rec, strict,
                                sleep_sec=0.4 if doi.startswith("10.3390/") else 0.0)
        if "ssl_eof" in kinds and doi.startswith("10.3390/"):
            mdpi_cd = time.monotonic() + 600
        if hit:
            _record(led, "A1", "StageA_OA", rec, "success", hit)
            counts["success"] += 1
        else:
            stage = "pmc_antibot_pow_gate" if "blocked" in kinds else "oa_link_dead_or_no_pdf"
            _record(led, "A1", "StageA_OA", rec, "failed", fail_stage=stage, fail_reason=",".join(kinds[:4]))
            counts["failed"] += 1
    return dict(counts)


def _run_a2(led: Ledger, sess: requests.Session, staging: Path, mirrors: tuple[str, ...], strict: bool) -> dict[str, int]:
    try:
        from scansci_pdf.config import is_legal_only_profile
        if is_legal_only_profile():
            return {"skipped_legal_only": 1}
    except Exception:
        pass
    q = [r for r in led.next_queue("A2") if r["uid"] == r.get("canonical_uid", r["uid"])]
    counts: Counter[str] = Counter()
    for rec in q:
        doi = norm_doi(rec.get("doi"))
        year = int(rec.get("year") or 0)
        if not doi or year <= 0 or year > 2022:
            _record(led, "A2", "StageA_Grey", rec, "failed", fail_stage="grey_miss_needs_inst", fail_reason="Out of <=2022 grey scope")
            counts["failed"] += 1
            continue
        urls = [f"{m.rstrip('/')}/{quote(doi, safe='/')}" for m in mirrors]
        hit, kinds = _try_crawl(sess, urls, staging / "A2", rec, strict, sleep_sec=random.uniform(2.0, 4.0))
        if hit:
            _record(led, "A2", "StageA_Grey", rec, "success", hit)
            counts["success"] += 1
        else:
            stage = "turnstile_or_not_found" if "blocked" in kinds else "grey_miss_needs_inst"
            _record(led, "A2", "StageA_Grey", rec, "failed", fail_stage=stage, fail_reason=",".join(kinds[:4]))
            counts["failed"] += 1
    return dict(counts)


def _run_a3(led: Ledger, sess: requests.Session, staging: Path, strict: bool) -> dict[str, int]:
    q = [r for r in led.next_queue("A3") if r["uid"] == r.get("canonical_uid", r["uid"])]
    counts: Counter[str] = Counter()
    for rec in q:
        urls: list[str] = list(rec.get("oa_links") or [])
        if rec.get("pmcid"):
            urls.append(f"https://pmc.ncbi.nlm.nih.gov/articles/{rec['pmcid'].upper()}/pdf/")
        if rec.get("pmid"):
            try:
                r = sess.get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/elink.fcgi",
                             params={"dbfrom": "pubmed", "id": rec["pmid"], "cmd": "llinks", "retmode": "json"}, timeout=(6, 12))
                if r.ok:
                    for ls in (r.json().get("linksets") or []):
                        for obj in ((ls.get("idurllist") or [{}])[0].get("objurls") or []):
                            u = (obj.get("url") or {}).get("value", "")
                            if u and "pubmed.ncbi.nlm.nih.gov/" not in u:
                                urls.append(u)
            except Exception:
                pass
        if rec.get("url") and "pubmed.ncbi.nlm.nih.gov/" not in rec["url"]:
            urls.append(rec["url"])
        hit, kinds = _try_crawl(sess, list(dict.fromkeys(urls))[:8], staging / "A3", rec, strict)
        if hit:
            _record(led, "A3", "StageA_LinkOut", rec, "success", hit)
            counts["success"] += 1
        elif any(k in ("blocked", "error", "ssl_eof") for k in kinds):
            _record(led, "A3", "StageA_LinkOut", rec, "deferred", fail_stage="a3_unconfirmed_pdf_availability", fail_reason=",".join(kinds[:4]))
            counts["deferred"] += 1
        else:
            stage = "no_pdf_html_only" if "html" in kinds else "no_online_pdf_found"
            _record(led, "A3", "StageA_LinkOut", rec, "failed", fail_stage=stage, fail_reason=",".join(kinds[:4]) or "no_links")
            counts["failed"] += 1
    return dict(counts)


def write_handoff_to_stage_b(work_dir: Path, state_dir: Path, kit_root: Path) -> Path:
    led = Ledger(state_dir)
    done = led.rescued_uids()
    items = [r for r in led.load_master() if r["uid"] == r.get("canonical_uid", r["uid"])]
    by_b: Counter[str] = Counter()
    b2_pubs: Counter[str] = Counter()
    for r in items:
        if r["uid"] in done:
            by_b["RESCUED"] += 1
        elif r.get("terminal"):
            by_b[f"TERM:{r.get('current_bucket', '?')}"] += 1
        else:
            b = r.get("current_bucket") or assign_initial_bucket(r)
            by_b[b] += 1
            if b == "B2":
                b2_pubs[r.get("publisher") or "Other"] += 1

    py_exe = sys.executable
    top_pubs = "\n".join(f"| {p} | {n} |" for p, n in b2_pubs.most_common(15)) or "| （无） | 0 |"
    md = f"""# 阶段 B 封箱交接单（HANDOFF_TO_STAGE_B）

> 生成时间：{_now_iso()} ｜ 工作目录：`{work_dir}` ｜ 账本目录：`{state_dir}`

## 1. 当前账本快照（唯一规范题录）

| 桶 / 状态 | 篇数 |
|---|---:|
| 总规范题录 | {len(items)} |
| 已核验入账 PDF | {by_b['RESCUED']} |
| `B1` 待抓（Elsevier API） | {by_b['B1']} |
| `B2` 待抓（校园网直连 / 分流路由） | {by_b['B2']} |
| `B3` 待抓（CARSI 补位） | {by_b['B3']} |
| `B4` 待抓（WebVPN 兜底） | {by_b['B4']} |
| `CF_PENDING`（可见浏览器人机协同） | {by_b['CF_PENDING']} |
| `A3` 待复核（`deferred`，未误杀） | {by_b['A3']} |
| 已终态归档（`TERM:*`） | {sum(v for k, v in by_b.items() if k.startswith('TERM:'))} |

### `B2` 待抓 Top 出版商
| 出版商 / 前缀 | 待抓篇数 |
|---|---:|
{top_pubs}

## 2. 阶段 B 网络接入三选一（全流程仅切这一次网）
- **场景 1（真·校园内网 · 图书馆/实验室/教学楼，最推荐）**：**彻底关闭 Clash/代理，且不要打开 EasyConnect** → 直接在校园内网用 DSH 或无 TUN Codex 跑 `probe_network.py`（预期 `FULL_CAMPUS`），主力走 `B1` + `B2` 多社轮转直连（几乎无需碰 WebVPN）。
- **场景 2（宿舍 Wi-Fi + EasyConnect · 切 DSH 推荐）**：彻底退出 Clash/代理 → 连接校园客户端 VPN（EasyConnect）→ 在直连 **DSH** 中粘贴下方启动口令。
- **场景 3（宿舍 Wi-Fi + EasyConnect · 留 Codex 备选）**：仅关闭代理 **TUN 模式**（保留普通系统代理）→ 连接校园客户端 VPN → 在 **Codex / 本地终端** 中继续。

> **柔和防风控默认档位（200–300 篇/天）**：所有机构渠道脚本默认启用**多出版商轮转交错 + 单社最小冷却（35–55s）+ 三重配额闸门**（全机构每日 `250` 篇、单社每日 `45` 篇、单轮 `60` 篇，OA/灰源不计入），达标自动优雅停损，次日原账本断点续跑。

## 3. 阶段 B 开跑前 10 秒体检命令
```powershell
& "{py_exe}" "{kit_root / 'scripts' / 'setup_kit.py'}" --check
& "{py_exe}" "{kit_root / 'scripts' / 'probe_network.py'}" --elsevier-doi 10.1016/j.jss.2026.05.002
& "{py_exe}" "{kit_root / 'scripts' / 'ledger.py'}" --state-dir "{state_dir}" summary
```

## 4. 复制给 DSH / Codex 的阶段 B 启动口令
```text
请先读取 {work_dir / 'HANDOFF_TO_STAGE_B.md'}，按照 lit-rescue-execute 技能接力执行阶段 B：
1. 先运行 probe_network.py 确认 FULL_CAMPUS 还是 SPLIT_TUNNEL_ELSEVIER_ONLY；
2. 用 scripts/elsevier_b1_runner.py 跑完 B1（Elsevier API）；
3. 若为 SPLIT_TUNNEL_ELSEVIER_ONLY，B1 跑完后直接优先推进 B3 CARSI / B4 WebVPN 或首选 ego-browser 对话式人机协同（可用 scripts/packet_helper.py match-holdings / export-brief 派单，完成后用 ingest-packet 回流主账本）；若为 FULL_CAMPUS，按 B2(多社轮转直连，严守机构识别硬红线) -> B3 -> B4 -> ego-browser 推进（仅无 ego-browser 时再用 interactive_browser_runner.py）。
工作目录：{work_dir}
状态账本：{state_dir}
Python 解释器：{py_exe}
```
"""
    out = work_dir / "HANDOFF_TO_STAGE_B.md"
    out.write_text(md, encoding="utf-8")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage A runner (A1/A2/A3) + HANDOFF_TO_STAGE_B.md generator.")
    ap.add_argument("--work-dir", required=True, help="Independent workspace root containing _state/ and _staging/")
    ap.add_argument("--state-dir", default="", help="Optional override for _state/ directory")
    ap.add_argument("--staging-dir", default="", help="Optional override for _staging/ directory")
    ap.add_argument("--proxy", default="", help="Optional proxy URL for Stage A")
    ap.add_argument("--preset", default="", help="Optional preset JSON for active Sci-Hub mirrors")
    ap.add_argument("--buckets", default="A1,A2,A3", help="Comma-separated buckets to run (default: A1,A2,A3)")
    ap.add_argument("--skip-a2", action="store_true", help="Skip A2 grey sources")
    ap.add_argument("--strict-first-page", action="store_true", help="Require first-page DOI/title match")
    ap.add_argument("--handoff-only", action="store_true", help="Only generate HANDOFF_TO_STAGE_B.md from current _state/")
    args = ap.parse_args()

    work_dir = Path(args.work_dir).resolve()
    state_dir = Path(args.state_dir).resolve() if args.state_dir else (work_dir / "_state")
    staging_dir = Path(args.staging_dir).resolve() if args.staging_dir else (work_dir / "_staging")
    kit_root = Path(__file__).resolve().parent.parent
    preset = load_preset(args.preset) if args.preset and Path(args.preset).is_file() else {}
    mirrors = tuple((preset.get("channels") or {}).get("scihub_active_mirrors") or DEFAULT_SCIHUB_MIRRORS)

    report: dict[str, Any] = {"work_dir": str(work_dir), "state_dir": str(state_dir)}
    if not args.handoff_only:
        led = Ledger(state_dir)
        sess = _make_session(args.proxy)
        chosen = [b.strip().upper() for b in args.buckets.split(",") if b.strip()]
        for b in chosen:
            if b == "A1":
                report["A1"] = _run_a1(led, sess, staging_dir, args.strict_first_page)
                report["A1_routed"] = led.route_failures("A1")
            elif b == "A2" and not args.skip_a2:
                report["A2"] = _run_a2(led, sess, staging_dir, mirrors, args.strict_first_page)
                report["A2_routed"] = led.route_failures("A2")
            elif b == "A3":
                report["A3"] = _run_a3(led, sess, staging_dir, args.strict_first_page)
                report["A3_routed"] = led.route_failures("A3")

    handoff_path = write_handoff_to_stage_b(work_dir, state_dir, kit_root)
    report["handoff_file"] = str(handoff_path)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
