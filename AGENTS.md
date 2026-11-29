# Lit Rescue Kit — Agent 协作与低 Token 铁律

本仓库为跨 Agent（**DSH / Codex / AGY / Claude Code**）通用的学术文献批量分桶获取、质检与双口径对账工作流套件。所有 Agent 执行文献任务时必须遵守以下核心原则：

## 1. 角色分工与降 Token 铁律（Agent 做指挥官，Python 做工人）
- **禁止循环调用单篇 MCP 下载工具**：清单 `>= 20` 篇时，严禁让 Agent 在对话里逐篇或 5–10 篇一批循环调 `scansci_pdf_download`，也不要把数百条原始失败 JSON 灌回上下文。
- **离线脚本 + 摘要回报**：批量抓取必须通过本地 Python 脚本执行（单条命令跑完整桶，中间 0 Token 消耗），逐条详情静默写入 `_state/*.jsonl`，终端只输出精简进度与最终 20 行统计摘要。
- **全局状态账本唯一真相**：所有阶段共享 `_state/triage_master.json`、`_state/rescued_registry.jsonl`、`_state/attempt_log.jsonl`，多 Agent（如 AGY 负责规划/对账、DSH 或无 TUN 的 Codex 负责校园网执行）可无缝接力、随时断点续跑。

## 2. 双态一次切换网络架构（零频繁切网）
- **阶段 A（代理态：开代理、关校园 VPN）**：一次性跑完 Stage 0（清洗/补 DOI/嗅探）→ `A1`（OA/MDPI）→ `A2`（`<=2022` 灰源）→ `A3`（无 DOI LinkOut）。
- **阶段 B（校园网态：彻底退出 Clash/TUN，连 EasyConnect 或校园内网）**：由 **DSH（直连）或无 TUN 的 Codex** 一次性跑完 `B1`（Elsevier Retrieval API）→ `B2`（校园网直连，先 2 篇探针）→ `B3`（CARSI 补位）→ `B4`（WebVPN 精简兜底）。
- **阶段 C（纯本地离线）**：PyMuPDF 严格质检 → 分发回写原目录 4 件套 → 四项硬校验自动化对账。

## 3. 桶内锁死单通道 + 桶间 DAG 单向流转
- **禁止桶内盲目溢出**：不要对未分桶清单跑 `fastest` 20 源竞速；2023–2026 新文严禁空跑灰源。
- **终态硬拦截**：一旦确认「机构无订阅」或「无在线 PDF」，立刻标为终态，绝不再流转给后续通道白耗额度。
- **2 篇探针止损 + 反爬合规**：单出版商前 2 篇连续 403/人机验证或无订购立即整社止损；严禁绕过 CAPTCHA/Turnstile；遇 WebVPN `limited.png` 立刻进入 20 分钟自动冷却。

## 4. 质量与只读安全红线
- **严禁直接修改用户原始交付目录**：原始目录仅作只读对照，产出统一写入独立工作目录。
- **PDF 入账硬标准**：每篇必须通过 `≥10 KB`、`%PDF-` 魔数、PyMuPDF 页数 > 0 及首页 DOI/题名核验；剔除 1 页试读/错误页/整期/SI 与同篇多源副本，每篇只留 1 份正文。

## 5. 运行环境与 Python 3.11+ 解释器约定（避开 Windows Store 占位）
- Windows 下切勿盲目调用裸 `python`（常指向 Microsoft Store 空壳占位）或旧版 `py -3.9`。
- **首选解释器**：优先复用 `scansci-pdf` 内置虚拟环境 `%USERPROFILE%\.scansci-pdf\venv\Scripts\python.exe`（macOS/Linux 为 `~/.scansci-pdf/venv/bin/python`，通常已预装 Python 3.11+、`scansci_pdf`、`pymupdf`、`openpyxl`、`requests`）。
- 首次接入或排查环境缺失时，统一运行 `scripts/setup_kit.py --check`（或 `--install-deps`）自动定位并校验依赖。

## 6. 技能索引
- Stage 0 嗅探分桶与 DAG 路由：`skills/lit-rescue-triage/SKILL.md`
- Stage A/B 分桶批量执行与网络诊断：`skills/lit-rescue-execute/SKILL.md`
- Stage C 质检、多目录回写与双口径对账：`skills/lit-rescue-deliver/SKILL.md`
