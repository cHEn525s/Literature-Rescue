# 网络架构、通道全景与降 Token 指南

## 一、多 Agent × 双网络态协同模型

| 角色 / 阶段 | 推荐 Agent | 网络状态 | 核心任务 |
|---|---|---|---|
| **阶段 0 / 阶段 A** | AGY / Codex / DSH | 开代理（Clash），关校园 VPN | 嗅探分桶、OA/MDPI 直链、`<=2022` 灰源、无 DOI 反查 |
| **阶段 B（核心）** | **DSH（直连）** / **无 TUN Codex** | **彻底退出 Clash/TUN** + 连 **EasyConnect**（或校园网） | Elsevier Retrieval API、EasyConnect 应用层校网直连、CARSI、WebVPN 兜底 |
| **阶段 C（收尾）** | 任意 Agent | 纯本地离线（不挑网络） | PyMuPDF 核验、原目录 4 件套回写、双口径对账 |

> **为什么一定要彻底退出 Clash TUN？**
> Python 抓取库与 `scansci-pdf` 默认 `trust_env = False`（自动忽略系统代理），但 **TUN 模式工作在系统虚拟网卡层**，会劫持所有直连流量并与深信服 EasyConnect 虚拟网卡路由打架。
> - 如果必须开着 TUN 临时用一下 WebVPN/CARSI，在代理规则最顶部加 3 条永久直连即可：`DOMAIN-SUFFIX,<你的学校域名>.edu.cn,DIRECT`、`DOMAIN-SUFFIX,carsi.edu.cn,DIRECT`、`DOMAIN-SUFFIX,cnpereading.com,DIRECT`。
> - 深信服 EasyConnect 常采用**应用层域名分流（LSP/WFP 驱动）**：`route print` 和 `myip.ipip.net` 仍显示运营商 IP，但白名单学术域名（如 `api.elsevier.com`）已透明走校园网出口。**务必用 `scripts/probe_network.py` 实测真实付费 DOI 全文页数，不要只看 IP。**

## 二、6 大文献通道速查（避免选错车道）

1. **出版商官方 API**
   - **Elsevier Retrieval API**（`10.1016/`）：需免费 API Key + 校园网/EasyConnect 出口；拉取 `FULL XML → main.pdf EID`，**1–2s/篇、零浏览器**。
   - **Springer TDM API**（`10.1007/`）：**仅返回 JATS XML 全文，不返回 PDF**；要 PDF 仍走校园网直连或 CARSI。
2. **免费合法 OA / 预印本**：Unpaywall（需真实邮箱）、OpenAlex、Semantic Scholar Batch、EuropePMC/PMC、OpenAIRE、DOAJ、arXiv/bioRxiv、MDPI (`mdpi-res.com`)。
3. **中文文献车道**：NCPSSD、中文期刊官网、知网/万方/维普（校园网或 CARSI）。
4. **CARSI 联邦认证（12 平台）**：ScienceDirect、Springer、Nature、Wiley、T&F、SAGE、**SAGE-CN（含 MaryAnnLiebert）**、IEEE、ASCE、CNKI、万方、维普。**校外免校园 IP、不占 WebVPN 额度**。
5. **机构网络 / 浏览器**：校园网/EasyConnect 直连 > CARSI > WebVPN（仅做最后兜底）。
6. **灰源（仅 `<=2022`）**：Sci-Hub 活镜像（`.vg/.st/.al/.ee`）+ LibGen（先拿首页 Cookie + `booksdl` 3 次重试）。

## 三、降低 85%–95% Agent Token 消耗的 3 条铁律
1. **≥20 篇严禁循环调 MCP `scansci_pdf_download`**，改用单次 Shell 命令运行本地批跑脚本。
2. **静默落盘 + 20 行摘要**：逐篇明细全部写入 `_state/*.jsonl`，对话上下文只读汇总计数。
3. **锁死单桶车道**：禁止对未分桶大清单开 `download_strategy=fastest`；关闭死镜像与无用 Tor。
