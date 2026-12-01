---
name: literature-rescue-execute
description: >
  Dual-state (Proxy vs Campus/EasyConnect) batched literature execution using
  strict single-lane Python workers, 2-paper probe stop-loss, Elsevier Retrieval API,
  biomedical publisher fast-paths, CARSI, and throttled WebVPN with auto-cooldown.
  TRIGGER when: executing bucketed paper downloads (A1-A3, B1-B4), diagnosing
  campus/EasyConnect/WebVPN/Elsevier entitlement, or preventing MCP token burn.
---

# Literature-Rescue Execute — 第 2 步：阶段 A/B 双态批量抓取与人机协同

## 技能导航卡（目标导向）
| 维度 | 说明 |
|---|---|
| **什么时候用我** | `literature-rescue-triage` 已生成 `_state/triage_master.json` 准备开抓时；或阶段 A 封箱切网后接力跑阶段 B 时。 |
| **我要实现的目标** | **全程最多切 1 次网**：阶段 A（代理态）清光 OA/灰源/无 DOI 并封箱交接 → 阶段 B（校园网态）按分流诊断收割机构全文与可见浏览器兜底，全部验真入账。 |
| **开箱即用脚本** | 阶段 A：`scripts/stage_a_runner.py --work-dir <工作目录>`<br>阶段 B 体检：`scripts/probe_network.py`<br>阶段 B-0 馆藏匹配与派单：`scripts/packet_helper.py match-holdings` / `export-brief`<br>阶段 B1：`scripts/elsevier_b1_runner.py --state-dir <工作目录>/_state --staging-dir <工作目录>/_staging/B1`<br>阶段 B2/B4（HTTP 轮转）：`scripts/webvpn_runner.py --mode campus\|webvpn --state-dir <工作目录>/_state --staging-dir <工作目录>/_staging/<桶>`<br>Tier 2 首选：**`ego-browser` 对话式人机协同**（攻略见 `references/ego_portal_playbooks.md`，回流用 `scripts/packet_helper.py ingest-packet`）；仅无 `ego-browser` 时降级用 `scripts/interactive_browser_runner.py` |
| **完成标志 → 下一步** | 阶段 A 结束自动产出 `<工作目录>/HANDOFF_TO_STAGE_B.md`；阶段 B 全部桶收尾后运行 `scripts/ledger.py --state-dir <工作目录>/_state handoff-c` 生成 `<工作目录>/HANDOFF_TO_STAGE_C.md` → **转交 `literature-rescue-deliver`（阶段 C 纯本地离线交付）**。 |
| **用户可直接发送口令** | 阶段 A：`请用 literature-rescue-execute 运行 stage_a_runner.py 清空阶段 A 并生成 HANDOFF_TO_STAGE_B.md（工作目录：<工作目录>）。`<br>阶段 B：直接粘贴 `HANDOFF_TO_STAGE_B.md` 里的启动口令给 DSH / 无 TUN Codex。 |

**核心原则**：全程最多切 1 次网；**Agent 只做指挥官（调内置脚本 + 读摘要），严禁循环调单篇 MCP 工具**；桶内锁死单通道，不盲目跨源竞速。

## 执行前检查（10 秒）
1. **选对 Python 3.11+ 解释器**：Windows 优先使用 `%USERPROFILE%\.scansci-pdf\venv\Scripts\python.exe`（macOS/Linux 用 `~/.scansci-pdf/venv/bin/python`），避开可能指向 Microsoft Store 占位的裸 `python`。可用 `setup_kit.py --check` 一键验活。
2. **多出版社分流与权限定位**：运行 `scripts/probe_network.py --elsevier-doi 10.1016/j.jss.2026.05.002`（自动读取本地 `presets/my_school.local.json` 检测出口 IP、Elsevier 真实验权、多出版社机构识别与 WebVPN 网关连通性）。
   - **区分两种校园网态**：若判为 `FULL_CAMPUS`，按 `B1 → B2 → B3 → B4` 推进；若判为 `SPLIT_TUNNEL_ELSEVIER_ONLY`（仅 Elsevier 走分流、其余出版商仍为校外出口），跑完 `B1` 后**优先直奔 `B3` CARSI / `B4` WebVPN 或可见浏览器人机协同**，避免 `B2` 无效裸撞。
   - **重要**：不要轻信 `scansci-pdf elsevier-check`（其默认 2020 Lancet 样本 + `HEAD` 会产生假阳性）；必须以 `probe_network.py` 实测非 OA 论文 `view=FULL` 正文页数为准。
3. 首次使用 `scansci-pdf` 前建议运行一次 `scripts/patch_scansci_p0.py --apply --fix-config`（清死镜像/关 Tor、修 WebVPN 票据识别与多标签页检测、修 `instsci.py` 节流与 `limited.png` 熔断）。

## 阶段 A：代理态（开代理，关校园 VPN）— 适用 AGY / Codex / DSH
按顺序跑完，不切网（直接调用 `scripts/stage_a_runner.py --work-dir <工作目录> --preset presets/my_school.local.json`）：
1. **`A1`（OA / MDPI 桶）**：非 MDPI 异构 OA 域名默认 **4 并发**（带同域名 0.6s 间隔保护），并优先走 **EuropePMC PDF 渲染直链**（绕过 NCBI PMC PoW）与 arXiv 直链；`10.3390/`（MDPI）单独走**串行 0.4s 间隔**（遇 SSL EOF 停损冷却 10 分钟）。
2. **`A2`（`<=2022` 灰源桶）**：仅对 `year <= 2022` 跑活跃 Sci-Hub 镜像（单镜像连续传输/拦截失败 5 次自动熔断）+ **LibGen `scimag` / `booksdl` 补位**（连续失败 4 次自动熔断，均受 `legal_only` 开关约束）。**2023–2026 严禁入 A2**。
3. **`A3`（无 DOI 残余桶）**：PubMed LinkOut + EuropePMC 仓储直链；公开网未命中但**有题名**时自动流转进 **`B_AGG`** 交阶段 B 的 EBSCO 联合检索（**不提前误杀为终态**）；访问受限标 `status="deferred"` 保留待复核；仅无题名时才终态。
4. **封箱并生成交接单**：自动透传 `preset` 调用 `ledger.py route-failures`（A1/A2/A3），随后生成 `<工作目录>/HANDOFF_TO_STAGE_B.md`（含 `B_AGG` 聚合库候选统计与明细、10 秒体检命令及阶段 B 启动口令）。
   - **切网二选一指引**：
     - **方案 A（推荐）**：彻底退出 Clash/代理 → 连接校园客户端 VPN（或校园内网）→ 打开直连的 **DSH**，直接粘贴 `HANDOFF_TO_STAGE_B.md` 中的阶段 B 指令继续；
     - **方案 B**：仅关闭代理 **TUN 模式**（保留普通系统代理）→ 连接校园客户端 VPN → 留在 **Codex / 本地终端** 继续执行阶段 B。

## 阶段 B：校园网态（三场景分流 + 200–300 篇/天柔和防风控）

> **三种阶段 B 接入场景（按实际环境选一种，切记不混用）**：
> 1. **场景 1 · 真·校园内网（图书馆/实验室/教学楼）**：**关 Clash/代理且不要开 EasyConnect** → `probe_network.py` 判 `FULL_CAMPUS` → 主力跑 `B1` + **`B2` 校园直连多社轮转**（绕开 WebVPN 苛刻限流；仅强 CF 社转 `B3` / 可见浏览器直连）。
> 2. **场景 2 · 宿舍 Wi-Fi + EasyConnect**：彻底退出 Clash 切 **DSH**（或仅关 TUN 留 **Codex**）+ 连 EasyConnect → 若判 `SPLIT_TUNNEL_ELSEVIER_ONLY`，跑完 `B1` 后直接转 `B3` CARSI / `B4` WebVPN / 可见浏览器，避免 `B2` 盲撞。
> 3. **场景 3 · 纯校外无客户端 VPN**：关代理直连 → 优先 `B3` CARSI（不占 WebVPN 额度）→ `B4` WebVPN 轮转兜底。
>
> **柔和防风控铁律（默认目标：机构渠道 200–300 篇/天，OA 与灰源不计入配额）**：
> - **拒绝单社扎堆连击**：收割阶段一律启用**多出版商轮转交错（Round-Robin）+ 单社最小间隔（35–55s）**，保护校园网账号/IP 与 WebVPN 票据。
> - **三重自动配额闸门**：默认 `--daily-cap 250`（全机构日上限）、`--max-per-publisher-day 45`（单社日上限，防图书馆异常下载预警）、`--max-per-run 60`（单轮上限，建议早/中/晚分段跑），达标自动优雅暂停、次日原账本续跑。
> - **遇 429/503 或突发 403 柔性退避**：该出版商当日自动挂起（`deferred`），绝不硬顶重试。

1. **`B1`（Elsevier API 柔和串行桶，`10.1016/*`）**：
   - 运行 `scripts/elsevier_b1_runner.py`（默认 `1 线程` 串行 + **`4–8s`** 随机抖动 + 每 30 篇休眠 2.5 分钟 + 三重配额闸门 + **前 3 篇连续失败且 0 成功自动熔断**，防忘开校园网/VPN 误伤整批）。
   - 正常结束时自动按 `preset` 路由，仅将明确 `NOT_ENTITLED` 项转 `B3`（CARSI ScienceDirect）复核。
2. **`B2`（真·校园内网多社轮转直连）**：
   - 适用于 `FULL_CAMPUS`；若 `probe_network.py` 判为 `SPLIT_TUNNEL_ELSEVIER_ONLY`，不要对非白名单出版商做大面积 HTTP 裸撞，直接按 `campus_not_recognized` 路由至 `B3`/`B4`。
   - 运行 `scripts/webvpn_runner.py --mode campus --state-dir <工作目录>/_state --staging-dir <工作目录>/_staging/B2 --preset presets/my_school.local.json`：默认**多出版商轮转 + `8–16s` 抖动 + 单社最小间隔 `35s` + 每 20 请求休眠 4 分钟**；内置单篇网络异常容错、连续 5 篇断网熔断、`skip_b2_direct` 双保险跳过、`--strict-first-page` 透传与结束自动路由。
   - **B2 终态硬红线**：每社 2 篇探针中，**仅当页面明确识别出本校机构身份且仍提示无全文时**才标 `institution_no_subscription` 终态；未识别机构一律标 `campus_not_recognized` 转 `B3/B4`；连续 403/CF 立刻整社止损转 `B3` 或 `CF_PENDING`。
3. **`B3`（CARSI 补位）+ `B_AGG`（单社未订现刊 / 无 DOI 聚合库）+ `CF_PENDING` — 统一首选 `ego-browser` 对话式人机协同**：
   - 用 `scripts/packet_helper.py match-holdings --preset presets/my_school.local.json --state-dir <工作目录>/_state --buckets B_AGG,A3,B3,CF_PENDING [--journal-list <本地刊表.csv>] --export-dir <子bib目录>` 精确匹配馆藏并**一键按渠道切分导出子 `.bib`**，再用 `export-brief` 生成结构化派单口令交给 DSH / AGY + `ego-browser`。
   - 执行端遵循 `references/ego_portal_playbooks.md`（含 EBSCO 聚合库、Silverchair/Atypon、**CARSI 联邦认证登录**与 NSTL 攻略）：**按渠道逐个推进**（每渠道 1–2 篇真实全文探针 → 通则低频串行 `10–22s`、单渠道日限 `45–60` 篇 → 不通立刻整渠道止损/暂缓）；遇学校统一认证登录或人机验证时保留标签页并在聊天直接通知用户手动完成（严禁自动绕过验证码）；输出独立交付包（`pdfs/<UID>.pdf` + `results.jsonl` + `渠道汇总.md`）。
   - 跑完带回主工作区，运行 `scripts/packet_helper.py ingest-packet --packet-dir <交付目录> --state-dir <工作目录>/_state --staging-dir <工作目录>/_staging/EGO [--update-master]` 完成 PyMuPDF 独立复验、可选主账本终态同步、无损入账，并自动产出中文 `RECONCILIATION.md` 验收对账单。
   - **无 `ego-browser` 时的命令行备选**：仅在未安装 `ego-browser` 的纯命令行环境下，再降级使用 `scripts/interactive_browser_runner.py`（可见 Chrome `headless=False` + 持久化会话 + `page.on("download")` 自动接管手动点击下载）。
4. **`B4`（WebVPN 柔和兜底桶）**：调用 `scripts/webvpn_runner.py --mode webvpn --state-dir <工作目录>/_state --cookie-file <cookie.json> ...`（启动前强制校验 Cookie 文件存在），默认**多社轮转 + `15–28s` + 单社最小间隔 `55s` + 每 15 请求休眠 5 分钟** + 检测 `limited.png` / `"没有权限访问该资源"` 自动 `30 分钟` 冷却续跑。

## 入账铁律
所有下载落地 `_staging/<bucket>/` 后必须经 `scripts/verify_pdf.py` 核验通过方可追加写入 `_state/rescued_registry.jsonl`；全部成功与失败均记入 `_state/attempt_log.jsonl`。详见 `references/network_and_channels.md`。
