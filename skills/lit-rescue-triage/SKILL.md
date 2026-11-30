---
name: lit-rescue-triage
description: >
  Stage 0 literature pool mixing, hygiene, DOI/SICI repair, early No-DOI recovery,
  pure-HTTP OA/publisher bucketing, and DAG cross-bucket queue routing.
  TRIGGER when: user has multiple folders or >=50 papers (.bib/.xlsx/.csv/DOI list)
  and wants to triage, deduplicate, fix truncated DOIs, recover missing DOIs,
  or plan batched acquisition without wasting tokens or hammering publishers.
---

# Lit Rescue Triage — 第 1 步：阶段 0 清洗、补 DOI 与分桶建账

## 技能导航卡（目标导向）
| 维度 | 说明 |
|---|---|
| **什么时候用我** | 刚拿到一批 `.bib` / 多目录文献清单，**尚未开始下载 PDF** 时（代理态）。 |
| **我要实现的目标** | 混合去重 → 洗净脏 DOI/SICI → 反查缺失 DOI → 纯 HTTP 嗅探 OA/出版商 → 生成唯一账本 `_state/triage_master.json`。 |
| **开箱即用脚本** | `scripts/triage_runner.py --state-dir <工作目录>/_state --input <原始目录> --preset presets/my_school.local.json`（不下载 PDF）。 |
| **完成标志 → 下一步** | 拿到精简分桶统计表与 `_state/triage_master.json` → **不切网，立即转交 `lit-rescue-execute` 跑阶段 A**。 |
| **用户可直接发送口令** | `请用 lit-rescue-triage 对 <原始目录> 运行阶段 0（triage_runner.py），结果写入 <工作目录>/_state，只汇报分桶汇总表。` |

**核心原则**：先混合、后清洗、只查不载、一次分桶、DAG 单向路由。绝不对未分类清单直接跑 `fastest` 全渠道竞速。

## 执行流程（阶段 0，代理态执行，不下载 PDF）

### 1. 多目录混合入池与唯一主键
- 把所有待补目录的 `.bib` / `.xlsx` 统一汇入 `_state/triage_master.json`，保留原始来源映射字段：`uid`（如 `part1_A1_0001`）、`group`、`source_bib`、`cite_key`、`title`、`journal`、`year`、`doi`、`pmid`。
- **跨目录 DOI 去重**：标记重复 DOI（`canonical_uid`），后续各桶只抓取 1 次，阶段 C 按 `uid` 分别归档回原目录。
- **原目录只读**：绝不修改用户原始文件夹。

### 2. 数据卫生与前置 DOI 修复（必做，高回报）
1. **规范化与脏 DOI 清洗**（统一调用 `scripts/common.py` 的 `norm_doi()`）：剥离 `https://doi.org/` / `doi:` 前缀、去空白与零宽字符、小写；自动剥离尾部粘连脏后缀（如 `pt-article`、`[doi]`/`[pii]`、尾随标点与 HTML/XML 尾部标签、URL 查询参数），**同时保留 Wiley SICI DOI 内部的 `<...>` 与 `;2-x`**；严格校验 `^10\.\d{4,9}/\S+$`，非法占位值（如 `N/A`）置空转入无 DOI 反查。
2. **修复截断的 Wiley SICI DOI**：BibTeX 常在分号 `;` 处把老旧 Wiley DOI 截断（如 `...3.0.co` 丢失 `;2-y`）。用 Crossref 题名/前缀查询还原完整 SICI DOI，避免后续 404。
3. **无 DOI 提前反查（前置到 Stage 0）**：将缺 DOI 题录单独剥离，用 Crossref / OpenAlex / Semantic Scholar / EuropePMC 批量反查高置信度 DOI（需核对题名重合度 ≥ 0.85 且年份一致）。**补回的新 DOI 直接并入下方主桶（A1/A2/B1/B2）**，不再拖到末尾遗漏机构通道。

### 3. 纯 HTTP 分层嗅探（零登录、零下载）
- **OA 判定**：Semantic Scholar Batch（`POST /graph/v1/paper/batch`，500 篇/批，免费）→ OpenAlex（50 篇/批）→ Unpaywall（10 并发 + 真实用户邮箱，拒绝占位邮箱）。
- **出版商归类**：按 DOI 前缀对照 `presets/university_biomedical.example.json`（或用户本地 `presets/my_school.local.json`）标记 `publisher` 与 `initial_bucket`：
  - `A1`：OA 命中、`10.3390/`（MDPI）、arXiv/bioRxiv/PMC
  - `A2`：非 OA 且 `0 < year <= 2022`（灰源削峰；**2023–2026 严禁入 A2**）
  - `A3`：反查后仍无 DOI 的纯无 DOI 题录
  - `B1`：非 OA 且 `10.1016/`（Elsevier API 极速桶）
  - `B2`：非 OA 其余有 DOI 出版商（优先校园网/EasyConnect 直连）
  - `B3`：CARSI 12 大平台补位；`B4`：WebVPN 精简兜底

### 4. DAG 跨桶动态出队（零手动拼表）
- 使用 `scripts/ledger.py` 管理全局状态（`triage_master.json` + `rescued_registry.jsonl` + `attempt_log.jsonl`）。
- 每桶启动前调用 `next_queue(bucket)` 自动扣除「已成功入账」与「终态终结」条目；每桶结束后调用 `route_failures(from_bucket)`，仅按 `(uid, from_bucket)` 的最后一条 `status == "failed"` 事件单向流转，不会误把上一桶失败重复流转，也不会误杀 `status == "deferred"`（如 A3 访问受限待复核项）。
- 完整流转规则与终态硬拦截见 `references/dag_routing_rules.md`。

## 输出给用户的汇报要求
- 只汇报精简分桶统计表（各桶篇数、无 DOI 补回数、SICI 修复数、Top 10 出版商分布）与下一步执行指令，**严禁把逐条清单打印进对话上下文烧 Token**。
