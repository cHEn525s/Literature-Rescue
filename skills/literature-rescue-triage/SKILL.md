---
name: literature-rescue-triage
description: >
  Stage 0 literature pool mixing, hygiene, DOI/SICI repair, early No-DOI recovery,
  pure-HTTP OA/publisher/holding bucketing, and DAG cross-bucket queue routing.
  TRIGGER when: user has multiple folders or >=50 papers (.bib files or manifest)
  and wants to triage, deduplicate, fix truncated DOIs, recover missing DOIs,
  or plan batched acquisition without wasting tokens or hammering publishers.
---

# Literature-Rescue Triage — 第 1 步：阶段 0 清洗、补 DOI 与分桶建账

## 技能导航卡（目标导向）
| 维度 | 说明 |
|---|---|
| **什么时候用我** | 刚拿到一批 `.bib` / 多目录文献清单，**尚未开始下载 PDF** 时（代理态）。 |
| **我要实现的目标** | 混合去重 → 洗净脏 DOI/SICI → 反查缺失 DOI → 纯 HTTP 嗅探 OA/出版商 → 生成唯一账本 `_state/triage_master.json`。 |
| **开箱即用脚本** | `scripts/triage_runner.py --state-dir <工作目录>/_state --input <原始目录> --preset presets/my_school.local.json`（不下载 PDF）。 |
| **完成标志 → 下一步** | 拿到精简分桶统计表、`_state/triage_master.json` 与自动配对的 `_state/manifest.json`（含同目录原 `.xlsx` 映射）→ **不切网，立即转交 `literature-rescue-execute` 跑阶段 A**。 |
| **用户可直接发送口令** | `请用 literature-rescue-triage 对 <原始目录> 运行阶段 0（triage_runner.py），结果写入 <工作目录>/_state，只汇报分桶汇总表。` |

**核心原则**：先混合、后清洗、只查不载、一次分桶、DAG 单向路由。绝不对未分类清单直接跑 `fastest` 全渠道竞速。

## 执行流程（阶段 0，代理态执行，不下载 PDF）

### 1. 多目录混合入池与唯一主键
- 把所有待补目录的 `.bib`（或 manifest 清单）统一汇入 `_state/triage_master.json`，保留完整映射与质检字段：`uid`（同目录多 `.bib` 自动拼接文件名防碰撞）、`group`、`source_bib`、`cite_key`、`title`、`author`、`journal`、`issn`/`eissn`、`volume`/`pages`、`year`、`doi`、`pmid`/`pmcid`。
- **跨目录 DOI 去重**：标记重复 DOI（`canonical_uid`）并把重复条目中的补充元数据反向合并回 canonical，`ledger.next_queue()` 默认仅出队 canonical，阶段 C 按 `uid` 分别归档回原目录。
- **原目录只读**：绝不修改用户原始文件夹。

### 2. 数据卫生与前置 DOI 修复（必做，高回报）
1. **规范化与脏 DOI 清洗**（统一调用 `scripts/common.py` 的 `norm_doi()`）：剥离 `https://doi.org/` / `doi:` 前缀、去空白与零宽字符、小写；自动剥离尾部粘连脏后缀（如 `pt-article`、`[doi]`/`[pii]`、尾随标点与 HTML/XML 尾部标签、URL 查询参数），**同时保留 Wiley SICI DOI 内部的 `<...>` 与 `;2-x`**；严格校验 `^10\.\d{4,9}/\S+$`，非法占位值置空转入无 DOI 反查；已有合法 DOI 不逐条查 Crossref 验活以控制耗时。
2. **修复截断的 Wiley SICI DOI**：BibTeX 常在分号 `;` 处把老旧 Wiley DOI 截断（如 `...3.0.co` 丢失 `;2-y`）。用 Crossref 题名/前缀查询还原完整 SICI DOI，避免后续 404。
3. **无 DOI 提前反查（前置到 Stage 0）**：有 `pmid` 时优先批量查 **EuropePMC**（精准补回 DOI/PMCID/年份/ISSN）；纯无 DOI/PMID 题录按 **Crossref → EuropePMC → OpenAlex** 逐级反查高置信度 DOI（题名重合度 ≥ 0.85 且年份差 ≤ 1）。**补回的新 DOI 直接并入主桶**，不再拖到末尾遗漏机构通道。

### 3. 纯 HTTP 分层嗅探与馆藏前置分桶（零登录、零下载）
- **OA 判定与健康度监控**：Semantic Scholar Batch（100 篇/批）→ OpenAlex（40 篇/批，顺带回填缺失 `year`/`issn`/`pmid`/`pmcid`）→ EuropePMC Batch（25 篇/批，直取 `pmcid` 与 OA PDF 链）→ Unpaywall（8 并发温和限速 + 真实邮箱）。所有请求带指数退避重试，并在 `triage_summary.json` 输出 `sniff_errors` 杜绝静默漏判。
- **出版商与馆藏前置归类**：按 DOI 前缀 + 本地预设 `library_portals`（订阅、回溯截止年、部分刊关键词）标注 `publisher`、`holding_status`、`recommended_portal` 与 `initial_bucket`：
  - `A1`：OA 命中或纯 OA 前缀白名单（MDPI/Frontiers/PLOS/BMC/eLife/Cureus/bioRxiv/arXiv）
  - `A2`：非 OA 且 `0 < year <= 2022`（灰源削峰；**2023–2026 严禁入 A2**）
  - `A3`：反查后仍无 DOI 的纯无 DOI 题录
  - `B1`：非 OA 且 `10.1016/`（Elsevier API 极速桶）
  - `B2`：非 OA 且本校有订购/待确认的直连出版商
  - `B_AGG`：非 OA 且本地预设明确标为「单社现刊未订/超回溯年/非订购子刊」——跳过 B2 单社直连，直转聚合库（EBSCO/NSTL/原文传递），**绝不提前标终态**
  - `B3`：CARSI 平台补位（优先从 preset 读取）；`BROWSER_PENDING`：浏览器人机协同兜底（承接非 CARSI 的 403/CF、HTTP 未识别机构及不支持 CARSI 条目）

### 4. DAG 跨桶动态出队（零手动拼表）
- 使用 `scripts/ledger.py` 管理全局状态（`triage_master.json` + `rescued_registry.jsonl` + `attempt_log.jsonl`）。
- 每桶启动前调用 `next_queue(bucket)` 自动扣除「已成功入账」「终态终结」与「重复 `canonical_uid`」条目；每桶结束后调用 `route_failures(from_bucket)`，仅按 `(uid, from_bucket)` 的最后一条 `status == "failed"` 事件单向流转并镜像同步重复条目，不会误杀 `status == "deferred"`。
- 完整流转规则与终态硬拦截见 `references/dag_routing_rules.md`。

## 输出给用户的汇报要求
- 只汇报精简分桶统计表（各桶篇数含 `B_AGG`、馆藏状态分布、无 DOI 补回数、SICI 修复数、`sniff_errors` 健康度、Top 10 出版商分布）与下一步执行指令，**严禁把逐条清单打印进对话上下文烧 Token**。
