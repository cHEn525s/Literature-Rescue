---
name: literature-rescue-deliver
description: >
  Stage C offline PDF quality verification (PyMuPDF), multi-folder 4-deliverable
  fan-out (正文 PDF/, non-destructive Excel update with dynamic header detection,
  verbatim raw BibTeX filtering, chronological JSONL log), and 4-equation dual-caliber
  reconciliation. TRIGGER when: finishing batched paper acquisition and delivering
  audited results back to original grouped folders.
---

# Literature-Rescue Deliver — 第 3 步：阶段 C 离线质检、4 件套回写与四等式验收

## 技能导航卡（目标导向）
| 维度 | 说明 |
|---|---|
| **什么时候用我** | 阶段 A/B 全部抓取结束，准备把 `_staging/` 里的 PDF 按原始分组回写交付并验收对账时（**纯本地离线，不挑网络、不挑 Agent**）。 |
| **我要实现的目标** | PyMuPDF 严格质检（自动按 `canonical_uid` 复用跨目录重复 DOI 正文）→ 独立新目录生成每组 4 件套 → 四等式双口径 100% PASS。 |
| **开箱即用脚本** | 若有 `ego-browser` 独立交付包先回流：`scripts/packet_helper.py ingest-packet --packet-dir <子交付目录> --state-dir <工作目录>/_state --staging-dir <工作目录>/_staging/EGO --update-master`<br>交付（自动读取 `<工作目录>/_state/manifest.json`，无需手写）：`scripts/deliver_reconcile.py --state-dir <工作目录>/_state --out-root <新交付根目录> --strict-first-page`<br>独立复核：`scripts/deliver_reconcile.py --verify-only --state-dir <工作目录>/_state --out-root <新交付根目录> --strict-first-page` |
| **完成标志** | `--verify-only` 输出 `all_pass: true` + `final_reconciliation.csv` + 每组 4 件套完整，且**原始输入目录 0 修改**。 |
| **用户可直接发送口令** | `请用 literature-rescue-deliver 对 <工作目录>/_state 运行阶段 C 质检与 4 件套回写，输出到 <新交付根目录>，并执行 --verify-only 四等式验收。` |

**核心原则**：纯本地离线处理、**严禁修改用户原始目录任何文件**、按表头名动态匹配 Excel 列、按原始文本块无损过滤 `.bib`、四项硬校验全部通过方可交付。

## 1. 交付前硬质检（每篇 PDF 必过）
使用 `scripts/verify_pdf.py` 复验 `_state/rescued_registry.jsonl` 对应的全部暂存 PDF：
- 文件大小 `≥ 10 KB`、`%PDF-` 魔数、PyMuPDF 可打开且 `0 < pages <= 150`；
- 剔除 1 页试读/占位页（`limited to first page`、`preview only`、`subscribe to read` 等）、HTML 错误页、整期刊物与补充材料；
- 首页（前 3 页）DOI 或题名 token 重合度核验：开启 `--strict-first-page` 时自动识别数据库下载封面页（如 EBSCO/JSTOR 版权页）并顺延核对第 1–2 页；无 OCR 文字的扫描版先用 PDF 内置元数据（`title`/`subject`/`keywords`）核对 DOI/题名，仍无文本的多页扫描件标 `scan_needs_visual_check` 放行并入复核名单；只要有文字且 DOI/题名均不符一律坚决拦截；标注版本性质（`出版社 PDF` / `作者接受稿 / 机构存档` / `会议摘要` / `扫描版`），每篇只留 1 份正文。

## 2. 每组固定输出 4 项成果（写入独立新交付目录，不改动原目录）
使用 `scripts/deliver_reconcile.py` 自动完成：
1. **`正文 PDF/`**：
   - 仅复制本轮新取得并通过核验的 PDF（不重复复制原目录历史 PDF）；
   - 命名沿用原组 `下载情况.xlsx` 的 3 位序号：`{3位序号}-{DOI非法字符换下划线}.pdf`（无 DOI 则 `{3位序号}-{cite_key}.pdf`）；保留完整 SICI DOI。
2. **`下载情况.xlsx`**：
   - 从原组只读复制后更新，保留全部历史行、样式与历史日志工作表，**绝不覆盖原表已为「已取得」的历史条目**；
   - **按表头名动态匹配列（严禁硬编码列号）**，兼容不同表头格式（如含 `原题名 / 版本 / PDF 相对路径或未取得原因` 或 `题名 / PDF 相对路径 / 失败原因或版本说明 / PDF 页数`）；
   - 按 `DOI 优先、归一化题名次之` 100% 精准匹配本轮待补行：已救回项更新状态为 `已取得`（沿用原表配色）、填来源/路径/版本说明/页数及新补回 DOI；未取得项按 7 大标准失败原因回写最新阶段与原因；
   - 保留原表原有结构与公式，并新增 **`补抓日志`** 工作表写入本组跨波次全部尝试记录。
3. **剩余缺件 `.bib`**：
   - **按原始 BibTeX 文本块无损过滤**（绝不用有损解析器重写），100% 保留字段、格式、引用键与相对顺序；
   - 文件名在原 `.bib` 去后缀后追加 `-{本轮新取得}-{本轮后当前未取得}.bib`，每组仅留 1 份。
4. **`下载日志.jsonl`**：
   - 从 `_state/attempt_log.jsonl` 按本组拆出，补全原表 `序号` 与最终归档文件名，按时间顺序输出 UTF-8 JSONL。

## 3. 四项硬性双口径对账（100% 必须 PASS）
使用本机 Python 3.11+（Windows 优先 `%USERPROFILE%\.scansci-pdf\venv\Scripts\python.exe`）运行 `scripts/deliver_reconcile.py --verify-only --manifest ... --state-dir ... --out-root ...` 独立复盘实盘文件，逐组校验：
1. `本轮新取得 + 当前未取得 == 上轮输入缺件 BibTeX 条目数`；
2. `正文 PDF/ 实盘文件数 == 本轮新取得`，且 Excel 每条新增相对路径均存在并通过 PyMuPDF 复验；
3. `剩余缺件 .bib 实盘条目数 == 当前未取得`（且相对顺序一致、与已救回零重叠）；
4. `历史已取得 + 本轮新取得 + 当前未取得 == 本组 Excel 总题录数`（如有原表历史错配必须明示，不得静默忽略）；并输出 `final_reconciliation.csv`（UTF-8 BOM）与汇总报告。
