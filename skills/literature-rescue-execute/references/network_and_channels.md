# 网络架构、通道全景与降 Token 指南

## 一、多 Agent × 双网络态协同模型

| 角色 / 阶段 | 推荐 Agent | 网络状态 | 核心任务 |
|---|---|---|---|
| **阶段 0 / 阶段 A** | AGY / Codex / DSH | 开代理（Clash），关校园 VPN | 嗅探分桶、OA/MDPI 直链、`<=2022` 灰源、无 DOI 反查 |
| **阶段 B · 场景 1（真·校园内网）** | **DSH（直连）** / **无 TUN Codex** | **彻底关 Clash/代理，且不开 EasyConnect**（图书馆/实验室/教学楼内网） | `probe_network.py` 判 `FULL_CAMPUS` → `B1` + **`B2` 多社轮转直连**（主力，几乎不碰 WebVPN）→ `CF_PENDING` 可见浏览器 |
| **阶段 B · 场景 2（宿舍 EasyConnect）** | **DSH（直连）** / **无 TUN Codex** | 彻底退出 Clash（或关 TUN）+ 连 **EasyConnect** | `probe_network.py` 判 `SPLIT_TUNNEL_ELSEVIER_ONLY` → `B1` → 跳过 `B2` 盲撞 → `B3` CARSI / `B4` WebVPN 轮转 / 可见浏览器 |
| **阶段 C（收尾）** | 任意 Agent | 纯本地离线（不挑网络） | PyMuPDF 核验、原目录 4 件套回写、双口径对账 |

> **柔和防风控与配额规范（面向机构渠道 200–300 篇/天）**：
> 无论校园内网直连还是宿舍 WebVPN，都禁止对单一出版社连续高频扫库！所有机构执行器默认从 `presets/*.json` 的 `pacing` 段读取柔和策略：**多出版商轮转交错（Round-Robin）+ 单社最小冷却（35–55s）+ 全机构日上限 `250` 篇 + 单社日上限 `45` 篇 + 单轮上限 `60` 篇**（`A1` OA 与 `A2` 灰源不计入机构配额），特别用于保护校园内网真实出口 IP 与学号免受图书馆异常下载预警。

> **为什么一定要彻底退出 Clash TUN？**
> Python 抓取库与 `scansci-pdf` 默认 `trust_env = False`（自动忽略系统代理），但 **TUN 模式工作在系统虚拟网卡层**，会劫持所有直连流量并与深信服 EasyConnect 虚拟网卡路由打架。
> - 如果必须开着 TUN 临时用一下 WebVPN/CARSI，在代理规则最顶部加 3 条永久直连即可：`DOMAIN-SUFFIX,<你的学校域名>.edu.cn,DIRECT`、`DOMAIN-SUFFIX,carsi.edu.cn,DIRECT`、`DOMAIN-SUFFIX,cnpereading.com,DIRECT`。
> - 深信服 EasyConnect 等客户端 VPN 常采用**应用层域名分流（LSP/WFP 驱动）**：`route print` 和 `myip.ipip.net` 仍显示运营商 IP，白名单学术域名（如 `api.elsevier.com`）走校园网，而**非白名单出版商仍走普通宽带出口**。
> - **务必先运行 `scripts/probe_network.py` 区分 `FULL_CAMPUS` 与 `SPLIT_TUNNEL_ELSEVIER_ONLY`**：仅 Elsevier 命中分流时，跑完 `B1` 后优先直奔 `B3` CARSI / `B4` WebVPN 或可见浏览器人机协同，切勿把非白名单出版商的校外访问误判为 `institution_no_subscription`！

## 二、双引擎分层策略（HTTP 快车道 → 可见浏览器人机协同）

| 层级 | 引擎与脚本 | 适用场景 | 熔断与切换条件 |
|---|---|---|---|
| **Tier 1 · HTTP 快车道（轮转交错）** | `elsevier_b1_runner.py`、`webvpn_runner.py`（`campus`/`webvpn` 多社轮转） | OA/MDPI、灰源、Elsevier API、无强验证直连社、WebVPN 兜底 | 单出版商前 2 篇连续 403/CF/Turnstile 或登录跳转 → 立即熔断转 Tier 2 |
| **Tier 2 · 首选 `ego-browser` 对话式人机协同（按渠道串行）** | **`ego-browser`（`ego-lite`）+ `references/ego_portal_playbooks.md` + `scripts/packet_helper.py`** | **聚合全文库（EBSCO/Ovid/ProQuest/NSTL）**、`CF_PENDING` 强防护社（Silverchair/Atypon）、无 DOI 题名检索、需确认页面真实机构横幅 | 每渠道 1–2 篇真实探针 → 通则低频串行（`10–22s`、单渠道日限 `45–60` 篇）；遇登录/验证码**在聊天中直接通知用户点一下（零 `input()` 阻塞）**；输出独立交付包后用 `ingest-packet` 一键验真回流主账本 |
| **Tier 2 备选 · 无 `ego-browser` 命令行脚本** | `scripts/interactive_browser_runner.py`（`patchright` + `headless=False` + `DownloadCapture`） | 仅在未安装 `ego-browser` 环境下兜底使用 | 遇 Windows 沙箱 `WinError 5` 需放行沙箱或在本地终端运行；严禁自动绕过验证码 |

> **Windows 沙箱 `WinError 5` 放行提示**：部分 Agent（如 DSH / Codex / AGY）在受限工作区沙箱内启动 Chromium/Patchright 驱动管道会触发 `PermissionError: [WinError 5] Access is denied`。遇到该错误时，请以非沙箱权限（`BypassSandbox`）或直接在本地终端启动 `interactive_browser_runner.py`。

## 三、6 大文献通道速查（避免选错车道）

1. **出版商官方 API**
   - **Elsevier Retrieval API**（`10.1016/`）：需免费 API Key + 校园网/EasyConnect 出口；拉取 `FULL XML → main.pdf EID`，**1–2s/篇、零浏览器**。
   - **Springer TDM API**（`10.1007/`）：**仅返回 JATS XML 全文，不返回 PDF**；要 PDF 仍走校园网直连或 CARSI。
2. **免费合法 OA / 预印本**：Unpaywall（需真实邮箱）、OpenAlex、Semantic Scholar Batch、EuropePMC/PMC、OpenAIRE、DOAJ、arXiv/bioRxiv、MDPI (`mdpi-res.com`)。
3. **中文文献车道**：NCPSSD、中文期刊官网、知网/万方/维普（校园网或 CARSI）。
4. **CARSI 联邦认证（12 平台）**：ScienceDirect、Springer、Nature、Wiley、T&F、SAGE、**SAGE-CN（含 MaryAnnLiebert）**、IEEE、ASCE、CNKI、万方、维普。**校外免校园 IP、不占 WebVPN 额度**。
5. **机构网络 / 浏览器**：校园网/EasyConnect 直连 > CARSI > WebVPN（仅做最后兜底）。
6. **灰源（仅 `<=2022`）**：Sci-Hub 活镜像（`.vg/.st/.al/.ee`）+ LibGen（先拿首页 Cookie + `booksdl` 3 次重试）。

## 四、降低 85%–95% Agent Token 消耗的 3 条铁律
1. **≥20 篇严禁循环调 MCP `scansci_pdf_download`**，改用单次 Shell 命令运行本地批跑脚本。
2. **静默落盘 + 20 行摘要**：逐篇明细全部写入 `_state/*.jsonl`，对话上下文只读汇总计数。
3. **锁死单桶车道**：禁止对未分桶大清单开 `download_strategy=fastest`；关闭死镜像与无用 Tor。
