---
name: lit-rescue-execute
description: >
  Dual-state (Proxy vs Campus/EasyConnect) batched literature execution using
  strict single-lane Python workers, 2-paper probe stop-loss, Elsevier Retrieval API,
  biomedical publisher fast-paths, CARSI, and throttled WebVPN with auto-cooldown.
  TRIGGER when: executing bucketed paper downloads (A1-A3, B1-B4), diagnosing
  campus/EasyConnect/WebVPN/Elsevier entitlement, or preventing MCP token burn.
---

# Lit Rescue Execute — 第 2 步：阶段 A/B 双态批量抓取与人机协同

## 技能导航卡（目标导向）
| 维度 | 说明 |
|---|---|
| **什么时候用我** | `lit-rescue-triage` 已生成 `_state/triage_master.json` 准备开抓时；或阶段 A 封箱切网后接力跑阶段 B 时。 |
| **我要实现的目标** | **全程最多切 1 次网**：阶段 A（代理态）清光 OA/灰源/无 DOI 并封箱交接 → 阶段 B（校园网态）按分流诊断收割机构全文与可见浏览器兜底，全部验真入账。 |
| **开箱即用脚本** | 阶段 A：`scripts/stage_a_runner.py --work-dir <工作目录>`<br>阶段 B 体检：`scripts/probe_network.py`<br>阶段 B1：`scripts/elsevier_b1_runner.py --state-dir <工作目录>/_state --staging-dir <工作目录>/_staging/B1`<br>阶段 B2/B4：`scripts/webvpn_runner.py --mode campus\|webvpn --state-dir <工作目录>/_state --staging-dir <工作目录>/_staging/<桶>`<br>Tier 2 浏览器：`scripts/interactive_browser_runner.py --state-dir <工作目录>/_state --bucket CF_PENDING --staging-dir <工作目录>/_staging/CF_PENDING` |
| **完成标志 → 下一步** | 阶段 A 结束自动产出 `<工作目录>/HANDOFF_TO_STAGE_B.md`；阶段 B 全部桶收尾 → **转交 `lit-rescue-deliver`（阶段 C 纯本地离线交付）**。 |
| **用户可直接发送口令** | 阶段 A：`请用 lit-rescue-execute 运行 stage_a_runner.py 清空阶段 A 并生成 HANDOFF_TO_STAGE_B.md（工作目录：<工作目录>）。`<br>阶段 B：直接粘贴 `HANDOFF_TO_STAGE_B.md` 里的启动口令给 DSH / 无 TUN Codex。 |

**核心原则**：全程最多切 1 次网；**Agent 只做指挥官（调内置脚本 + 读摘要），严禁循环调单篇 MCP 工具**；桶内锁死单通道，不盲目跨源竞速。

## 执行前检查（10 秒）
1. **选对 Python 3.11+ 解释器**：Windows 优先使用 `%USERPROFILE%\.scansci-pdf\venv\Scripts\python.exe`（macOS/Linux 用 `~/.scansci-pdf/venv/bin/python`），避开可能指向 Microsoft Store 占位的裸 `python`。可用 `setup_kit.py --check` 一键验活。
2. **多出版社分流与权限定位**：运行 `scripts/probe_network.py --elsevier-doi 10.1016/j.jss.2026.05.002`（自动读取本地 `presets/my_school.local.json` 检测出口 IP、Elsevier 真实验权、多出版社机构识别与 WebVPN 网关连通性）。
   - **区分两种校园网态**：若判为 `FULL_CAMPUS`，按 `B1 → B2 → B3 → B4` 推进；若判为 `SPLIT_TUNNEL_ELSEVIER_ONLY`（仅 Elsevier 走分流、其余出版商仍为校外出口），跑完 `B1` 后**优先直奔 `B3` CARSI / `B4` WebVPN 或可见浏览器人机协同**，避免 `B2` 无效裸撞。
   - **重要**：不要轻信 `scansci-pdf elsevier-check`（其默认 2020 Lancet 样本 + `HEAD` 会产生假阳性）；必须以 `probe_network.py` 实测非 OA 论文 `view=FULL` 正文页数为准。
3. 首次使用 `scansci-pdf` 前建议运行一次 `scripts/patch_scansci_p0.py --apply --fix-config`（清死镜像/关 Tor、修 WebVPN 票据识别与多标签页检测、修 `instsci.py` 节流与 `limited.png` 熔断）。

## 阶段 A：代理态（开代理，关校园 VPN）— 适用 AGY / Codex / DSH
按顺序跑完，不切网：
1. **`A1`（OA / MDPI 桶）**：直链并发下载（5–10 并发，超时 15–25s）；`10.3390/` 走 `mdpi-res.com` CDN 串行 `0.4s` 间隔（遇 SSL EOF 停损冷却 10 分钟）。
2. **`A2`（`<=2022` 灰源桶）**：仅对 `year <= 2022` 跑 `grey_only`（精选活镜像 `sci-hub.vg/.st/.al/.ee` + LibGen 会话 Cookie + `booksdl` 3 次重试），2–3 并发、`2–4s` 间隔。**2023–2026 严禁入 A2**。
3. **`A3`（无 DOI 残余桶）**：PubMed LinkOut 期刊归档页 + EuropePMC/OpenAlex 仓储直链；确认仅 HTML 或无在线 PDF 标 `status="failed"` 结案，访问受限（403/验证/超时）标 `status="deferred"` 保留待复核。
4. **封箱并生成交接单**：依次调用 `ledger.py route-failures --from-bucket A1/A2/A3`，随后在 `<工作目录>` 生成 `<工作目录>/HANDOFF_TO_STAGE_B.md`（写明绝对工作路径、各桶计数、`setup_kit.py --check` + `probe_network.py` 10 秒体检命令，以及填好 `<工作目录>` 路径的阶段 B 启动指令）。
   - **切网二选一指引**：
     - **方案 A（推荐）**：彻底退出 Clash/代理 → 连接校园客户端 VPN（或校园内网）→ 打开直连的 **DSH**，直接粘贴 `HANDOFF_TO_STAGE_B.md` 中的阶段 B 指令继续；
     - **方案 B**：仅关闭代理 **TUN 模式**（保留普通系统代理）→ 连接校园客户端 VPN → 留在 **Codex / 本地终端** 继续执行阶段 B。

## 阶段 B：校园网态（关 TUN/退出 Clash，连 EasyConnect 或校园内网）— 推荐 DSH / 无 TUN Codex
1. **`B1`（Elsevier API 极速桶，`10.1016/*`）**：
   - 使用 `elsevier_api.fetch_pdf`（免费 API Key + EasyConnect/校园网出口，**1–2s/篇、零浏览器、零 Cloudflare**），2–3 并发 + `0.5–1s` 间隔。
   - 仅将明确 `NOT_ENTITLED` 项转 `B3`（CARSI ScienceDirect）复核。
2. **`B2`（校园网直连 + 生物医学快车道）**：
   - 若 `probe_network.py` 判为 `SPLIT_TUNNEL_ELSEVIER_ONLY`，不要对非白名单出版商做大面积 HTTP 裸撞，直接按 `campus_not_recognized` 路由至 `B3`/`B4`。
   - **B2 终态硬红线**：2 篇探针（1 线程、`2.5–4.5s`）中，**仅当页面明确识别出本校机构身份且仍提示无全文时**才标 `institution_no_subscription` 终态；未识别机构一律标 `campus_not_recognized` 转 `B3/B4`；连续 403/CF 立刻整社止损转 `B3` 或 `CF_PENDING`。
   - 优先顺序：RSNA(`10.1148`) → MaryAnnLiebert(`10.1089` 直连 `sage.cnpereading.com`) → ASCO(`10.1200`) → Wiley(`10.1002/10.1111`) → Oxford(`10.1093`) → Springer(`10.1007`，TDM 只返 XML)/Nature(`10.1038`) → SAGE(`10.1177`) → LWW/AACR/JAMA/长尾社。
3. **`B3`（CARSI 补位桶）**：仅处理 B1/B2 漏网且属 CARSI 平台的社，逐家登录一次复用会话，1 线程 + `4–7s`。
4. **`B4`（WebVPN 精简兜底桶）**：调用 `scripts/webvpn_runner.py`，严格 `1 线程` + **`5.5–9.0s`** + 每 38 次请求休眠 4 分钟 + 检测 `limited.png` / `"没有权限访问该资源"` 自动 20 分钟冷却续跑。
5. **双引擎人机协同兜底（`CF_PENDING` / 强验证站点）**：
   - 当 HTTP 快车道因 403/Cloudflare/SSO 熔断时，切换到 `scripts/interactive_browser_runner.py`（可见真实浏览器 `headless=False` + 持久化会话，默认复用 `scansci_pdf` 的 `patchright` + `channel="chrome"`；支持 `page.on("download")` 自动接管用户在窗口内手动点击「Download PDF」下载的 Blob/阅读器文件并自动验真入账）。
   - **合规与操作铁律**：遇登录页或人机验证框自动暂停，**由用户亲自在可见窗口完成登录/点击验证（严禁任何自动绕过验证码行为）**；每社 1–2 篇人工探针确认有订购后再同窗口慢速收割，确认无订购立即整社结案。
   - **Windows 沙箱放行提示**：若 Agent 工作区沙箱拦截 Chromium 命名管道导致 `WinError 5` / `PermissionError`，请申请主机放行（`BypassSandbox`）或改在本地普通终端运行该脚本。

## 入账铁律
所有下载落地 `_staging/<bucket>/` 后必须经 `scripts/verify_pdf.py` 核验通过方可追加写入 `_state/rescued_registry.jsonl`；全部成功与失败均记入 `_state/attempt_log.jsonl`。详见 `references/network_and_channels.md`。
