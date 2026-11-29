---
name: lit-rescue-execute
description: >
  Dual-state (Proxy vs Campus/EasyConnect) batched literature execution using
  strict single-lane Python workers, 2-paper probe stop-loss, Elsevier Retrieval API,
  biomedical publisher fast-paths, CARSI, and throttled WebVPN with auto-cooldown.
  TRIGGER when: executing bucketed paper downloads (A1-A3, B1-B4), diagnosing
  campus/EasyConnect/WebVPN/Elsevier entitlement, or preventing MCP token burn.
---

# Lit Rescue Execute — 双态分桶执行与低风控抓取规范

**核心原则**：全程最多切 1 次网；**Agent 只做指挥官（调本地脚本 + 读摘要），严禁循环调单篇 MCP 工具**；桶内锁死单通道，不盲目跨源竞速。

## 执行前检查（10 秒）
1. **选对 Python 3.11+ 解释器**：Windows 优先使用 `%USERPROFILE%\.scansci-pdf\venv\Scripts\python.exe`（macOS/Linux 用 `~/.scansci-pdf/venv/bin/python`），避开可能指向 Microsoft Store 占位的裸 `python`。可用 `setup_kit.py --check` 一键验活。
2. 核对当前网络态与目标桶匹配：使用上述 Python 运行 `scripts/probe_network.py --elsevier-doi 10.1016/j.jss.2026.05.002`。
   - **重要**：不要轻信 `scansci-pdf elsevier-check`（其默认 2020 Lancet 样本 + `HEAD` 会产生假阳性）；必须用 `probe_network.py` 实测非 OA 付费论文的 `view=FULL` 正文页数！
2. 首次使用 `scansci-pdf` 前建议运行一次 `python scripts/patch_scansci_p0.py --apply`：
   - 清理失效 Sci-Hub 镜像与多余 Tor；
   - 修复 WebVPN 登录不认 `wengine_vpn_ticket*` 与多标签页漏检；
   - 修复 `instsci.py` 忽略慢节拍配置及不识 `limited.png` 限流页。

## 阶段 A：代理态（开代理，关校园 VPN）— 适用 AGY / Codex / DSH
按顺序跑完，不切网：
1. **`A1`（OA / MDPI 桶）**：直链并发下载（5–10 并发，超时 15–25s）；`10.3390/` 走 `mdpi-res.com` CDN 串行 `0.4s` 间隔（遇 SSL EOF 停损冷却 10 分钟）。
2. **`A2`（`<=2022` 灰源桶）**：仅对 `year <= 2022` 跑 `grey_only`（精选活镜像 `sci-hub.vg/.st/.al/.ee` + LibGen 会话 Cookie + `booksdl` 3 次重试），2–3 并发、`2–4s` 间隔。**2023–2026 严禁入 A2**。
3. **`A3`（无 DOI 残余桶）**：PubMed LinkOut 期刊归档页 + EuropePMC/OpenAlex 仓储直链；确认仅 HTML 或无在线 PDF 的直接标终态。
4. 跑完阶段 A 后调用 `ledger.py route-failures`，把可救回失败项单向汇入阶段 B 队列。

## 阶段 B：校园网态（彻底退出 Clash/TUN，连 EasyConnect 或校园内网）— 推荐 DSH / 无 TUN Codex
1. **`B1`（Elsevier API 极速桶，`10.1016/*`）**：
   - 使用 `elsevier_api.fetch_pdf`（免费 API Key + EasyConnect/校园网出口，**1–2s/篇、零浏览器、零 Cloudflare**），2–3 并发 + `0.5–1s` 间隔。
   - 仅将 `NOT_ENTITLED` 少数项转 `B3`（CARSI ScienceDirect）复核。
2. **`B2`（校园网直连 + 生物医学快车道）**：
   - 按命中率优先排序：RSNA(`10.1148`) → MaryAnnLiebert(`10.1089` **直连 `sage.cnpereading.com`**) → ASCO(`10.1200`) → Wiley(`10.1002/10.1111`) → Oxford(`10.1093`) → Springer(`10.1007`，注意 Springer TDM 只返 XML 不返 PDF！) / Nature(`10.1038`) → SAGE(`10.1177`) → LWW/AACR/JAMA/长尾社。
   - **2 篇探针闸门**：每社先试 2 篇（1 线程、`2.5–4.5s`）。2/2 成功即扫全社；2/2 未认出校网则转 `B3/B4`；2/2 无订购立刻标终态；2/2 报 403/CF 立刻整社熔断。
3. **`B3`（CARSI 补位桶）**：仅处理 B1/B2 漏网且属 CARSI 12 平台的社，逐家登录一次复用 Cookie，1 线程 + `4–7s`。
4. **`B4`（WebVPN 精简兜底桶）**：调用 `scripts/webvpn_runner.py`，严格 `1 线程` + **`5.5–9.0s`** + 每 38 次请求休眠 4 分钟 + 检测 `limited.png` / `"没有权限访问该资源"` 自动 20 分钟冷却续跑。

## 入账铁律
所有下载落地 `_staging/<bucket>/` 后必须经 `scripts/verify_pdf.py` 核验通过方可追加写入 `_state/rescued_registry.jsonl`；全部成功与失败均记入 `_state/attempt_log.jsonl`。详见 `references/network_and_channels.md`。
