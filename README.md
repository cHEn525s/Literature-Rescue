# Lit Rescue Kit — 跨渠道学术文献分桶补抓、质检与双口径对账套件

> 一套面向科研团队与研究生的 **跨 Agent（DSH / Codex / Claude Code / Antigravity）** 文献批量获取工作流插件与 Python 工具集。采用 **MIT 协议** 开源，不绑定特定学校，支持各高校通过本地私有预设文件零泄露接入。

---

## 一、这套工具解决什么痛点？

在做系统综述、Meta 分析或大规模文献筛选（几百到数千篇、常拆分为多个文件夹）时，传统“按目录逐个跑 + 让 Agent 循环调单篇下载工具”普遍会踩中 5 个坑：

| 常见痛点 | 传统做法的问题 | Lit Rescue Kit 的解法 |
|---|---|---|
| **网络环境打架** | 宿舍 Wi-Fi 往往是运营商 IP（无校园权限），而代理 **TUN 模式** 又会劫持校园网直连与 WebVPN | **双态一次切换**：阶段 A（代理态）清空 OA/灰源 → 切 1 次网 → 阶段 B（彻底关 TUN + 连校园 VPN/校园网）吃穿机构大社 |
| **多渠道盲目空转** | 默认 `fastest` 竞速让单篇未订阅论文空跑 15–20 个源，耗时 1–2 分钟/篇且拉满风控 | **先混合分桶、桶内锁死单通道、桶间 DAG 单向流转**：确认无订阅/无在线 PDF 立刻终态拦截，绝不无效撞墙 |
| **WebVPN 登录卡死与限流** | 首次登录不认票据 Cookie、点第二页白屏；默认 2–5s 请求高频触发网关 `limited.png` 封禁 | 提供一键 **P0 补丁**（认 `wengine_vpn_ticket*` + 全标签页检测）+ **5.5–9s 串行节流 + 批次休眠 + `limited.png` 自动 20 分钟冷却** |
| **Agent Token 暴涨** | 让 Agent 逐篇调 MCP 下载并把数百条失败 JSON 灌入上下文，消耗数百万 Token | **Agent 做指挥官、Python 做工人**：清单 `≥20` 篇一律由单条命令跑离线脚本，结果静默落盘 JSONL，Agent 只读 20 行汇总 |
| **交付与对账混乱** | 覆盖原 Excel 历史记录、有损重写 `.bib`、混入 1 页试读版或同篇多副本 | **PyMuPDF 严格身份核验** + 动态表头无损更新 Excel + 原始 BibTeX 文本块无损过滤 + **四项等式全自动对账** |

---

## 二、核心工作流全景图（全程最多切换 1 次网络）

```text
[Stage 0 · 混合清洗与嗅探]（开代理，纯 HTTP 零下载）
  多目录混合赋唯一 uid ─▶ 跨目录去重 ─▶ 修复截断 SICI DOI ─▶ 无 DOI 提前反查补全 ─▶ OA / 出版商分桶
                                              │
[阶段 A · 代理态（开代理，关校园 VPN）]       ▼
  Bucket A1 (OA直链 / MDPI CDN) ──▶ Bucket A2 (<=2022 灰源削峰) ──▶ Bucket A3 (纯无 DOI LinkOut)
                │                               │
                └──── 失败项按年份/DOI 自动攒进阶段 B（绝不中途切网！）────┐
                                                                           ▼
             ═════════════【全程唯一一次切网：彻底退出 Clash/TUN，连校园 VPN 或校园网】═════════════
                                                                           │
[阶段 B · 校园网态（推荐 DSH / 无 TUN Codex）]                             ▼
  probe_network.py 10秒验权 ─▶ B1 (Elsevier API 1-2s/篇) ─▶ B2 (2篇探针校园直连) ─▶ B3 (CARSI 补位) ─▶ B4 (WebVPN 精简兜底)
                                                                           │
[阶段 C · 纯本地离线（任意网络）]                                          ▼
  PyMuPDF 复验正文/页数 ─▶ 按原目录 3 位序号分发 4 件套（正文 PDF / 下载情况.xlsx / 剩余.bib / 下载日志.jsonl）─▶ 四等式双口径对账
```

---

## 三、仓库目录说明

```text
lit-rescue-kit/
├── package.json                            # DSH 原生 Cordis 插件包清单（含 dsh.bundle.patch）
├── index.js                                # DSH 插件入口（自动注册 3 个 Skills 并注入脚本根目录路径）
├── cordis.patch.yml                        # DSH Cordis 装配补丁
├── locale/                                 # DSH 插件管理器中/英文显示元数据（zh.json / en.json）
├── plugin.json                             # AGY / 通用 Agent 插件清单
├── .claude-plugin/plugin.json              # Claude Code 插件清单
├── AGENTS.md                               # Codex / Cursor / DSH 根级协作与低 Token 铁律
├── presets/
│   └── university_biomedical.example.json  # 高校与生物医学出版商配置模板（不含隐私信息）
├── skills/
│   ├── lit-rescue-triage/                  # 技能 1：Stage 0 混合清洗、补 DOI、嗅探分桶与 DAG 路由
│   ├── lit-rescue-execute/                 # 技能 2：阶段 A/B 双态批量执行、2 篇探针止损与防风控
│   └── lit-rescue-deliver/                 # 技能 3：阶段 C PyMuPDF 核验、4 件套回写与双口径对账
└── scripts/
    ├── common.py                           # DOI/题名归一化、原始 BibTeX 无损分块、7 大失败分类
    ├── ledger.py                           # 全局状态账本与 DAG 动态出队路由器
    ├── verify_pdf.py                       # PyMuPDF 严格正文质检（踢出 1 页试读/错配/整期）
    ├── probe_network.py                    # 10 秒网络出口、客户端 VPN 与 Elsevier 真实验权诊断
    ├── webvpn_runner.py                    # 校园直连 / WebVPN 柔和节流执行器（含 2 篇探针与自动冷却）
    ├── deliver_reconcile.py                # 多目录 4 件套回写 + 四项硬校验自动化对账
    └── patch_scansci_p0.py                 # 一键修复底层 scansci-pdf 已知 P0 问题（支持一键回滚）
```

---

## 四、从零安装与配置（同门 3 分钟上手）

### 1. 安装基础 Python 依赖与底层引擎
需要 Python 3.11+，先安装底层 [`scansci-pdf`](https://github.com/Rimagination/scansci-pdf) 及本套件依赖：
```powershell
pip install -U scansci-pdf pymupdf openpyxl requests
# 如需浏览器登录 CARSI / WebVPN（二选一，推荐 patchright）：
pip install -U "scansci-pdf[patchright]"

# 克隆本仓库
git clone https://github.com/cHEn525s/lit-rescue-kit.git
cd lit-rescue-kit
```

### 2. 配置你自己的高校私有预设（不会提交到 Git！）
为了保护隐私，本仓库**不包含任何具体高校信息**。请复制模板创建本地私有配置（`.gitignore` 已自动屏蔽 `*.local.json`）：
```powershell
Copy-Item presets\university_biomedical.example.json presets\my_school.local.json
```
打开 `presets/my_school.local.json`，仅需修改以下 4 项为你所在高校的信息：
- `school_name` / `school_name_en`：学校中英文名（用于 CARSI 机构检索）；
- `network.client_vpn_host`：学校客户端 VPN 域名（如 EasyConnect / aTrust 地址，没有可留空）；
- `network.webvpn_base_url`：学校 WebVPN 网关地址（例如 `https://webvpn.你的学校.edu.cn`）；
- `network.tun_direct_domains`：把 `example.edu.cn` 改为你所在高校域名后缀。

### 3. 接入你常用的 Agent（支持多 Agent 分工协作）

| Agent | 推荐承担的角色 | 接入方式 |
|---|---|---|
| **DSH（DeepSeek Harness）** | **阶段 B 主力执行官**（无需代理直连，与校园客户端 VPN 完美兼容） | 已原生内置 `package.json` + `index.js` + `cordis.patch.yml`：在 DSH 插件管理界面通过本地目录或 GitHub 地址安装启用，即自动注册全部 3 个 Skills 并注入脚本路径 |
| **Codex** | **阶段 A / 阶段 B 通用执行官**（仅需系统代理无需 TUN，或使用直连中转） | 直接在本仓库目录启动 Codex（自动读取根级 `AGENTS.md`），并将 `skills/` 放入 `~/.codex/skills/` |
| **Claude Code** | 全流程规划、执行与核验 | 已内置 `.claude-plugin/plugin.json`，按标准插件加载即可 |
| **Antigravity（AGY）** | **阶段 0 规划师 + 阶段 C 质检交付官**（需开 TUN，不建议直接挂 TUN 跑校园网下载） | 已内置 `plugin.json`，直接加载插件或软链 `skills/` 目录 |

> **最佳实践（多 Agent 零切换协作）**：所有进度都落在同一工作目录的 `_state/` 账本里。你可以在宿舍开代理用 AGY / Codex 跑完阶段 A，然后**彻底退出 Clash、打开校园客户端 VPN**，切换直连的 **DSH（或纯终端 Python）** 一口气跑完阶段 B，最后由任意 Agent 执行阶段 C 纯本地对账交付！

### 4. 首次必做：一键给底层 `scansci-pdf` 打 P0 补丁（支持一键还原）
底层 `scansci-pdf` 在国内高校环境存在 3 处高频痛点，本套件提供幂等、自动备份的补丁脚本：
- **P0-0（配置清洗）**：剔除失效的 Sci-Hub 死镜像（仅留 4 个活跃镜像）、关闭多余 Tor、锁定 `institutional_workers=1` 与 `5.5–9.0s` 慢节拍；
- **P0-1（修 WebVPN 登录卡死/空白页）**：改写 `browser_login.py`，只要检测到 WrdVPN 核心票据 `wengine_vpn_ticket*` 即刻落盘关窗，且遍历全部标签页（不再因为点开新标签或 Cookie 数 `≤3` 而卡死）；
- **P0-2（修 WebVPN 高频封禁）**：改写 `sources/instsci.py`，将默认延迟从 `2–5s` 升至 `5.5–9.0s`，移除多余的 `doi.org` 网关转发跳数，加入 `limited.png` / `"没有权限访问该资源"` 限流熔断，并顺手修复 CARSI 重复调用 Bug。

```powershell
# 1) 先只读预演，确认命中目标位置（不改文件）
python scripts/patch_scansci_p0.py --dry-run --fix-config

# 2) 应用补丁并清理配置（自动生成 .lit_rescue_bak 原文件备份）
python scripts/patch_scansci_p0.py --apply --fix-config

# 如需随时回滚还原：
python scripts/patch_scansci_p0.py --restore
```

---

## 五、分阶段实操命令手册

### 1. 10 秒网络与 Elsevier 真实验权检测（阶段 B 启动前必跑）
```powershell
python scripts/probe_network.py --elsevier-doi 10.1016/j.jss.2026.05.002
```
- **为什么不用默认的 `scansci-pdf elsevier-check`？** 因为其内置 2020 Lancet 样本 + `HEAD` 探测在校外也会返回 200（假阳性）。本脚本直接调用 `view=FULL → main.pdf EID` 拉取真实非 OA 付费论文，只有返回多页正文（`FULL_TEXT_ENTITLED`）才算真解锁！
- **客户端 VPN 分流提醒**：部分高校的 EasyConnect / aTrust 采用**应用层域名分流（LSP/WFP 驱动）**，`myip.ipip.net` 仍显示本地运营商 IP，但 `probe_network.py` 若输出 `FULL_TEXT_ENTITLED` 即证明学术库流量已透明走校园网出口。

### 2. 全局账本查看与 DAG 跨桶自动出队
```powershell
# 查看全量进度与各桶剩余分布（精简 JSON，不浪费 Agent Token）
python scripts/ledger.py --state-dir <工作目录>/_state summary

# 按桶提取待抓队列（自动跳过已入账成功项与已终结项）
python scripts/ledger.py --state-dir <工作目录>/_state next-queue --bucket B2 --out <工作目录>/_state/q_B2.json

# 一桶跑完后，按失败类型单向流转到下一桶（确认无订阅/无在线 PDF 自动打终态拦截）
python scripts/ledger.py --state-dir <工作目录>/_state route-failures --from-bucket A2
```

### 3. 校园网直连 / WebVPN 柔和节流批跑
```powershell
# 校园网 / 客户端 VPN 直连模式（2.5-4.5s 间隔，内置 2 篇探针自动止损）
python scripts/webvpn_runner.py --mode campus --preset presets/my_school.local.json `
  --queue <工作目录>/_state/q_B2.json --staging-dir <工作目录>/_staging/B2 --out-json <工作目录>/_state/b2_results.json

# WebVPN 兜底模式（5.5-9.0s 间隔 + 每 38 次请求休眠 4 分钟 + limited.png 自动 20 分钟冷却）
python scripts/webvpn_runner.py --mode webvpn --preset presets/my_school.local.json `
  --cookie-file <你的 instsci-cookies.json 路径> `
  --queue <工作目录>/_state/q_B4.json --staging-dir <工作目录>/_staging/B4 --out-json <工作目录>/_state/b4_results.json
```

### 4. 阶段 C：PyMuPDF 复验、多目录 4 件套回写与双口径对账
```powershell
# 独立复验某个目录的全部 PDF（≥10KB、%PDF-、PyMuPDF 可读页数、踢出 1 页试读）
python scripts/verify_pdf.py <工作目录>/_staging

# 按原目录清单一次性生成各组 4 件套并执行四等式硬校验（原目录严格只读不修改！）
python scripts/deliver_reconcile.py --manifest manifest.json --state-dir <工作目录>/_state --out-root <新交付根目录>
```
每组自动生成 **4 项标准成果** 并通过 **4 项硬性校验**：
1. `正文 PDF/`：仅存本轮新补抓通过 PyMuPDF 核验的正文，按原表 3 位序号命名 `{001}-{DOI}.pdf`；
2. `下载情况.xlsx`：保留全部历史行/样式/历史日志表，按表头名动态匹配列（不硬编码列号），绝不覆盖历史「已取得」行，新增 `补抓日志` 工作表；
3. 剩余缺件 `.bib`：按原始 BibTeX 块无损过滤，保留全部字段、引用键与顺序，文件名追加 `-{新取得}-{当前未取得}.bib`；
4. `下载日志.jsonl`：按时间顺序拆分输出，补全原表序号与最终归档文件名；同时输出根目录 `final_reconciliation.csv`（UTF-8 BOM）。

---

## 六、高频避坑 FAQ

1. **Q：我在宿舍连了校园 Wi-Fi，为什么还是没有图书馆权限？**
   - 很多高校宿舍网虽然经过校园认证，但实际出口是运营商宽带 NAT IP，不在图书馆白名单内。请先彻底退出 Clash/TUN，连上学校客户端 VPN（或去教学楼/图书馆内网），用 `scripts/probe_network.py` 实测确认。
2. **Q：开启 Clash 的 TUN 模式会影响什么？**
   - TUN 在系统虚拟网卡层拦截所有流量，会导致校园网 IP 权限失效、EasyConnect 路由打架以及 WebVPN 跳转空白页。**建议阶段 B 完全关闭 Clash，改用无需代理的 DSH 或本地终端执行。**
3. **Q：配置了 Springer Nature API Key 为什么没下到 PDF？**
   - Springer 官方 TDM API 只返回 **JATS XML 全文**，不提供 PDF 下载端点；需要 PDF 请走校园网直连或 CARSI。相比之下，**Elsevier Retrieval API** 在校园网/客户端 VPN 出口下可 1–2 秒直接拉取真实完整出版商 PDF。
4. **Q：为什么强调不要让 Agent 直接循环调用 `scansci_pdf_download`？**
   - 几百篇清单若由 Agent 逐篇调用 MCP 并读取失败明细，极易消耗数百万 Token 且速度极慢。务必坚持「**Agent 管规划、调脚本、看 20 行摘要；Python 脚本负责全部批量网络请求与落盘**」。

---

## 七、开源协议与合规说明

本项目采用 [MIT License](LICENSE) 开源，允许自由使用、修改、私有化部署及二次分发（对外分发请保留原版权声明）。使用本套件配合高校电子资源时，请严格遵守所在机构图书馆的合理使用频率与版权规范，严禁高频并发冲击校园网关或绕过人机验证。
