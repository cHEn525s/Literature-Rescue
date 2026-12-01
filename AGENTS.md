# Literature-Rescue — Agent 协作与低 Token 铁律

本仓库为跨 Agent（**DSH / Codex / AGY / Claude Code**）通用的学术文献批量分桶获取、质检与双口径对账工作流套件。所有 Agent 执行文献任务时必须遵守以下核心原则：

## 1. 角色分工与降 Token 铁律（Agent 做指挥官，Python 做工人）
- **禁止循环调用单篇 MCP 下载工具**：清单 `>= 20` 篇时，严禁让 Agent 在对话里逐篇或 5–10 篇一批循环调 `scansci_pdf_download`，也不要把数百条原始失败 JSON 灌回上下文。
- **离线脚本 + 摘要回报**：批量抓取必须通过本地 Python 脚本执行（单条命令跑完整桶，中间 0 Token 消耗），逐条详情静默写入 `_state/*.jsonl`，终端只输出精简进度与最终 20 行统计摘要。
- **全局状态账本唯一真相**：所有阶段共享 `_state/triage_master.json`、`_state/rescued_registry.jsonl`、`_state/attempt_log.jsonl`，多 Agent（如 AGY 负责规划/对账、DSH 或无 TUN 的 Codex 负责校园网执行）可无缝接力、随时断点续跑。

## 2. 双态一次切换网络架构与跨 Agent 封箱交接（零频繁切网）
- **阶段 A（代理态：开代理、关校园 VPN）**：一次性跑完 Stage 0（清洗脏 DOI/补 DOI/嗅探）→ `A1`（OA/MDPI）→ `A2`（`<=2022` 灰源）→ `A3`（无 DOI LinkOut）。结束后运行 `ledger.py route-failures`，并在 `<工作目录>` 生成封箱交接单 `<工作目录>/HANDOFF_TO_STAGE_B.md`（含绝对工作目录、各桶计数、`setup_kit.py --check` + `probe_network.py` 10 秒体检命令，以及填好绝对路径的阶段 B 启动指令）。
- **切网进入阶段 B（校园网态三场景，按实际环境择一）**：
  - **场景 1（真·校园内网，最推荐）**：身处图书馆/实验室/教学楼校园网时，**彻底关闭 Clash/代理且不要开 EasyConnect** → `probe_network.py` 判 `FULL_CAMPUS` → 主力跑 `B1` + `B2` 多社轮转直连（几乎不碰 WebVPN）；
  - **场景 2（宿舍 EasyConnect · 切 DSH）**：彻底退出 Clash/代理 → 连 EasyConnect → 在直连 **DSH** 中粘贴 `HANDOFF_TO_STAGE_B.md` 的启动指令继续；
  - **场景 3（宿舍 EasyConnect · 留 Codex）**：仅关闭代理 **TUN 模式**（保留普通系统代理）→ 连 EasyConnect → 在 **Codex / 本地终端** 继续。
- **阶段 B 柔和防风控与配额红线（机构渠道 200–300 篇/天）**：禁止对单一出版社连续扎堆扫库！所有机构执行器（`elsevier_b1_runner` / `webvpn_runner` / `interactive_browser_runner`）默认启用**多出版商轮转交错 + 单社最小冷却（35–55s）+ 三重自动配额闸门**（全机构日上限 `250` 篇、单社日上限 `45` 篇、单轮 `60` 篇，OA/灰源不计入），达标优雅停损、次日原账本续跑；先跑 `probe_network.py` 区分 `FULL_CAMPUS` 与 `SPLIT_TUNNEL_ELSEVIER_ONLY`。
- **阶段 C（纯本地离线）**：PyMuPDF 严格质检 → 分发回写原目录 4 件套 → 四项硬校验自动化对账。

## 3. 桶内锁死单通道、双引擎分层与终态红线
- **禁止桶内盲目溢出**：不要对未分桶清单跑 `fastest` 20 源竞速；2023–2026 新文严禁空跑灰源。
- **B2 终态硬红线**：仅当页面**明确识别出本校机构身份且仍无全文**时才允许标 `institution_no_subscription` 终态；未识别机构身份一律标 `campus_not_recognized` 路由给 `B3`/`B4`。`ledger.py route-failures` 严格按 `(uid, bucket)` 匹配且不误杀 `deferred` 待复核项。
- **双引擎人机协同 + 反爬合规**：HTTP 快车道（多社轮转）单出版商前 2 篇连续 403/CF 立刻止损；Tier 2 **首选 `ego-browser`（`ego-lite`）对话式人机协同**（参考 `skills/literature-rescue-execute/references/ego_portal_playbooks.md`，配合 `scripts/packet_helper.py` 馆藏匹配/派单/交付包回流；按渠道逐个推进 `10–22s`，遇登录/验证直接在聊天中请用户手动完成，**严禁自动绕过 CAPTCHA/Turnstile**）；仅在未安装 `ego-browser` 时降级使用 `scripts/interactive_browser_runner.py`（遇 Windows 沙箱 `WinError 5` 需放行沙箱或在本地终端运行）；遇 WebVPN `limited.png` 立刻进入自动冷却。

## 4. 质量与只读安全红线
- **严禁直接修改用户原始交付目录**：原始目录仅作只读对照，产出统一写入独立工作目录。
- **PDF 入账硬标准**：每篇必须通过 `≥10 KB`、`%PDF-` 魔数、PyMuPDF 页数 > 0 及首页 DOI/题名核验；剔除 1 页试读/错误页/整期/SI 与同篇多源副本，每篇只留 1 份正文。

## 5. 运行环境与 Python 3.11+ 解释器约定（避开 Windows Store 占位）
- Windows 下切勿盲目调用裸 `python`（常指向 Microsoft Store 空壳占位）或旧版 `py -3.9`。
- **首选解释器**：优先复用 `scansci-pdf` 内置虚拟环境 `%USERPROFILE%\.scansci-pdf\venv\Scripts\python.exe`（macOS/Linux 为 `~/.scansci-pdf/venv/bin/python`，通常已预装 Python 3.11+、`scansci_pdf`、`pymupdf`、`openpyxl`、`requests`）。
- 首次接入或排查环境缺失时，统一运行 `scripts/setup_kit.py --check`（或 `--install-deps`）自动定位并校验依赖。

## 6. 技能目标导向速查表（什么时候用哪个 Skill）

| 顺序 | 技能名称 | 触发场景 / 你手里有什么 | 目标与内置脚本 | 完成后交接给谁 |
|---|---|---|---|---|
| **第 1 步** | `literature-rescue-triage`（`skills/literature-rescue-triage/SKILL.md`） | 刚拿到待抓 `.bib` / 多目录清单，还没下 PDF（代理态） | 用 `scripts/triage_runner.py` 清洗脏 DOI/SICI、反查无 DOI、去重并纯 HTTP 分桶，生成 `_state/triage_master.json` 与自动 `_state/manifest.json` | 不切网，交给 `literature-rescue-execute` 跑阶段 A |
| **第 2 步** | `literature-rescue-execute`（`skills/literature-rescue-execute/SKILL.md`） | `_state/triage_master.json` 已就绪，或已切入校园网态准备跑阶段 B | 阶段 A 用 `scripts/stage_a_runner.py` 清 OA/灰源/无 DOI 并自动生成 `HANDOFF_TO_STAGE_B.md`；阶段 B 先跑 `probe_network.py`，再按 `elsevier_b1_runner.py` → `webvpn_runner.py` → `ego-browser`（承接 `B_AGG`/`B3` CARSI）推进，收尾用 `ledger.py handoff-c` 生成阶段 C 交接单 | 全部桶收尾后，交给 `literature-rescue-deliver` 跑阶段 C |
| **第 3 步** | `literature-rescue-deliver`（`skills/literature-rescue-deliver/SKILL.md`） | 抓取结束，准备把 `_staging/` 回写交付并做最终验收（纯本地离线） | 用 `scripts/deliver_reconcile.py`（自动读取 `_state/manifest.json`，支持 `--strict-first-page` 与 `canonical_uid` 重复 DOI 复用）生成各组 4 件套，并用 `--verify-only` 跑通四等式 100% PASS | 任务闭环交付（原目录 0 修改） |
