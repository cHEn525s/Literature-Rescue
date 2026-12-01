# Literature-Rescue — 跨渠道学术文献分桶补抓、质检与双口径对账套件

> 一套面向科研团队与研究生的 **跨 Agent（DSH / Codex / Claude Code / Antigravity）** 文献批量获取工作流插件与 Python 工具集。采用 **MIT 协议** 开源，不绑定特定学校，支持各高校通过本地私有预设文件零泄露接入。

---

## 一、这套工具解决什么痛点？

在做系统综述、Meta 分析或大规模文献筛选（几百到数千篇、常拆分为多个文件夹）时，传统“按目录逐个跑 + 让 Agent 循环调单篇下载工具”普遍会踩中 5 个坑：

| 常见痛点 | 传统做法的问题 | Literature-Rescue 的解法 |
|---|---|---|
| **网络环境打架** | 宿舍 Wi-Fi 往往是运营商 IP（无校园权限），而代理 **TUN 模式** 又会劫持校园网直连与 WebVPN | **双态一次切换**：阶段 A（代理态）清空 OA/灰源 → 切 1 次网 → 阶段 B（彻底关 TUN + 连校园 VPN/校园网）吃穿机构大社 |
| **多渠道盲目空转** | 默认 `fastest` 竞速让单篇未订阅论文空跑 15–20 个源，耗时 1–2 分钟/篇且拉满风控 | **先混合分桶、桶内锁死单通道、桶间 DAG 单向流转**：确认无订阅/无在线 PDF 立刻终态拦截，绝不无效撞墙 |
| **WebVPN 登录卡死与限流** | 首次登录不认票据 Cookie、点第二页白屏；默认 2–5s 请求高频触发网关 `limited.png` 封禁 | 提供一键 **P0 补丁**（认 `wengine_vpn_ticket*` + 全标签页检测）+ **多社轮转柔和节流 + 批次休眠 + `limited.png` 自动冷却** |
| **Agent Token 暴涨** | 让 Agent 逐篇调 MCP 下载并把数百条失败 JSON 灌入上下文，消耗数百万 Token | **Agent 做指挥官、Python 做工人**：清单 `≥20` 篇一律由单条命令跑离线脚本，结果静默落盘 JSONL，Agent 只读 20 行汇总 |
| **交付与对账混乱** | 覆盖原 Excel 历史记录、有损重写 `.bib`、混入 1 页试读版或同篇多副本 | **PyMuPDF 严格身份核验** + 动态表头无损更新 Excel + 原始 BibTeX 文本块无损过滤 + **四项等式全自动对账** |

---

## 二、技术路线架构对比（原版 `scansci-pdf` vs 新插件 `Literature-Rescue`）

### 图 1 · 原版 `scansci-pdf` 默认技术路线（单篇通用设计及大批量 5 大瓶颈）

原版 `scansci-pdf` 面向“给 1 篇或少量 DOI 尽全力下出来”的场景，采用**单篇级两阶段多源竞速 + 车道自动溢出**；直接用于数百~数千篇多目录补抓时，容易触发多源空转、Agent Token 暴涨、代理 TUN 与校园网冲突以及 WebVPN 限流不熔断等瓶颈：

![原版 scansci-pdf 插件默认技术路线](assets/arch_scansci_baseline.png)

> 矢量原图：[assets/arch_scansci_baseline.svg](assets/arch_scansci_baseline.svg)

---

### 图 2 · `Literature-Rescue` 新插件技术路线（馆藏分桶 · 双态一次切网 · 跨 Agent 闭环）

`Literature-Rescue` 将 `scansci-pdf` 作为底层能力库复用并打入 P0 补丁，在其外层构建**「Agent 指挥官 + Python 批跑工人 + 全局状态账本 + DAG 单向流转 + 离线双口径对账」**编排引擎，全流程最多切换 **1 次网络**：

![Literature-Rescue 新插件技术路线](assets/arch_literature_rescue.png)

> 矢量原图：[assets/arch_literature_rescue.svg](assets/arch_literature_rescue.svg)

---

## 三、仓库目录说明

```text
Literature-Rescue/
├── assets/                                 # 技术路线架构对比图（PNG 高清图 + SVG 矢量原图）
├── package.json                            # DSH 原生 Cordis 插件包清单（包名 literature-rescue）
├── index.js                                # DSH 插件入口（自动注册 3 个 Skills 并注入脚本根目录路径）
├── cordis.patch.yml                        # DSH Cordis 装配补丁
├── locale/                                 # DSH 插件管理器中/英文显示元数据（zh.json / en.json）
├── plugin.json                             # AGY / 通用 Agent 插件清单
├── .claude-plugin/plugin.json              # Claude Code 插件清单
├── AGENTS.md                               # Codex / Cursor / DSH 根级协作与低 Token 铁律
├── presets/
│   └── university_biomedical.example.json  # 高校与生物医学出版商配置模板（不含隐私信息）
├── skills/
│   ├── literature-rescue-triage/           # 技能 1：Stage 0 混合清洗、补 DOI、嗅探分桶与 DAG 路由
│   ├── literature-rescue-execute/          # 技能 2：阶段 A/B 双态批量执行、2 篇探针止损与人机协同
│   └── literature-rescue-deliver/          # 技能 3：阶段 C PyMuPDF 核验、4 件套回写与双口径对账
└── scripts/
    ├── common.py                           # 脏 DOI 尾部清洗、题名归一化、原始 BibTeX 无损分块、7 大失败分类
    ├── ledger.py                           # 全局状态账本与按桶精准匹配 DAG 动态出队路由器（保护 deferred 项）
    ├── triage_runner.py                    # 阶段 0 内置脚本：多目录混合、修 SICI、反查无 DOI、纯 HTTP 分桶建账
    ├── stage_a_runner.py                   # 阶段 A 内置脚本：A1(OA/MDPI)→A2(<=2022灰源)→A3(无DOI) + 自动生成交接单
    ├── elsevier_b1_runner.py               # 阶段 B1 内置脚本：Elsevier Retrieval API 极速批跑与 NOT_ENTITLED 路由
    ├── verify_pdf.py                       # PyMuPDF 严格正文质检（支持 --strict-first-page 首页身份复核）
    ├── probe_network.py                    # 10 秒出口、多出版社分流识别（FULL_CAMPUS / SPLIT_TUNNEL）与 Elsevier/WebVPN 探针
    ├── webvpn_runner.py                    # 校园直连 / WebVPN 柔和轮转执行器（支持 --state-dir 直写账本与 B2 机构识别红线）
    ├── packet_helper.py                    # 馆藏入口匹配、DSH+ego-browser 派单口令生成与子交付包一键验真回流主账本
    ├── interactive_browser_runner.py       # 无 ego-browser 时的命令行可见浏览器备选脚本（严禁绕过验证码）
    ├── deliver_reconcile.py                # 多目录 4 件套回写（支持 canonical_uid 复用）+ 独立 --verify-only 四等式对账
    ├── patch_scansci_p0.py                 # 一键修复底层 scansci-pdf 已知 P0 问题（支持一键回滚）
    └── setup_kit.py                        # 一键跨 Agent 自动安装与 Python 3.11+ 环境自检脚本
```

---

## 四、安装与配置（推荐：一句话交给 Agent 全自动完成）

### 方式 A：一句话交给你的 Agent 自动配置（最省事，推荐同门直接使用）

打开 **Codex / DSH / Claude Code / AGY**，直接复制发送下面这句话即可：

```text
帮我安装并配置这个文献补抓插件：https://github.com/cHEn525s/Literature-Rescue
请克隆到本地后，优先使用本机已有的 Python 3.11+ 环境（Windows 优先检查 %USERPROFILE%\.scansci-pdf\venv\Scripts\python.exe，不要用 Windows Store 占位 python）运行 scripts/setup_kit.py --install --install-deps --apply-p0，自动完成依赖校验、三端 Skills/插件注册、P0 补丁应用，并初始化 presets/my_school.local.json 模板。
```

> **给 Agent 的自动执行指引**：克隆仓库后，先优先探测 `%USERPROFILE%\.scansci-pdf\venv\Scripts\python.exe`（macOS/Linux 为 `~/.scansci-pdf/venv/bin/python`）或其他 Python 3.11+，直接运行：
> ```powershell
> & "$env:USERPROFILE\.scansci-pdf\venv\Scripts\python.exe" scripts/setup_kit.py --install --install-deps --apply-p0
> ```
> 该命令会自动完成：① 校验 Python 3.11+ 与 `scansci-pdf / pymupdf / openpyxl / requests` 依赖；② 将 3 个 Skills 或原生插件自动注册到本机已安装的 Codex / DSH / Claude Code / AGY，并写入精确的 Python 解释器与脚本根目录路径；③ 应用 `scansci-pdf` P0 补丁（自动保留 `.lit_rescue_bak` 备份）；④ 如不存在则初始化 `presets/my_school.local.json`。安装后提示用户填入本地学校信息（若装了 DSH 提示重启一次 DSH 生效）。

---

### 方式 B：手动 3 分钟配置

### 1. 选对 Python 3.11+ 环境并克隆仓库
Windows 下若已安装 `scansci-pdf` 插件，**直接复用其内置虚拟环境 `%USERPROFILE%\.scansci-pdf\venv\Scripts\python.exe`**（已自带 Python 3.11+ 及全部依赖，避免裸 `python` 命中 Microsoft Store 占位空壳）：
```powershell
git clone https://github.com/cHEn525s/Literature-Rescue.git
cd Literature-Rescue

# 一键自检当前环境与 Agent 目录（只读不改）
& "$env:USERPROFILE\.scansci-pdf\venv\Scripts\python.exe" scripts/setup_kit.py --check

# 或若尚未安装 scansci-pdf，请先在 Python 3.11+ 环境执行：
# pip install -U scansci-pdf pymupdf openpyxl requests "scansci-pdf[patchright]"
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

> **最佳实践（跨 Agent 封箱交接 + 真校园网/宿舍双预案 + 200–300 篇/天柔和防风控）**：所有进度都落在 `<工作目录>/_state/` 账本里。阶段 A 结束自动生成 `<工作目录>/HANDOFF_TO_STAGE_B.md`。切入阶段 B 按所处环境任选其一：
> - **场景 1（真·校园内网 · 图书馆/实验室/教学楼）**：**彻底关 Clash/代理且不要开 EasyConnect** → `probe_network.py` 判 `FULL_CAMPUS` → 主力跑 `B1` + `B2` 多社轮转直连（绕开 WebVPN 限流）；
> - **场景 2（宿舍 Wi-Fi + EasyConnect · 切 DSH 推荐）**：彻底退出 Clash → 连 EasyConnect → 在直连 **DSH** 粘贴 `HANDOFF_TO_STAGE_B.md` 启动口令；
> - **场景 3（宿舍 Wi-Fi + EasyConnect · 留 Codex）**：仅关闭代理 **TUN 模式** → 连 EasyConnect → 在 **Codex / 本地终端** 继续；
> 所有机构渠道默认开启**多出版商轮转交错 + 单社最小冷却（35–55s）+ 三重自动配额闸门（日限 250 篇 / 单社日限 45 篇 / 单轮 60 篇，OA 与灰源不计入）**，保护校园网账号与出口 IP，达标优雅停损、次日原账本无缝续跑！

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

## 五、三技能目标导向速查与实操命令手册

不知道当前该调哪个 Skill？直接对照下表，把「可直接发送的口令」改好路径发给你的 Agent 即可：

| 步序 | 用哪个 Skill | 什么情况用 / 网络态 | 要实现的目标与内置脚本 | 推荐发送给 Agent 的口令 |
|---|---|---|---|---|
| **第 1 步** | **`literature-rescue-triage`** | 刚拿到 `.bib` 清单，还没开始下 PDF（开代理、关校园 VPN） | 用 `triage_runner.py` 清洗脏 DOI/SICI、反查缺失 DOI、纯 HTTP 分桶建账 `_state/triage_master.json` 与 `_state/manifest.json` | `请用 literature-rescue-triage 对 <原始目录> 运行阶段 0，结果写入 <工作目录>/_state，只汇报分桶汇总表。` |
| **第 2A 步** | **`literature-rescue-execute`**（阶段 A） | 分桶建账完成（保持代理态，不切网） | 用 `stage_a_runner.py` 跑完 `A1/A2/A3`，自动产出 `<工作目录>/HANDOFF_TO_STAGE_B.md` | `请用 literature-rescue-execute 运行 stage_a_runner.py 清空阶段 A 并生成 HANDOFF_TO_STAGE_B.md（工作目录：<工作目录>）。` |
| **第 2B 步** | **`literature-rescue-execute`**（阶段 B） | 切网一次（真校园内网直连，或退出 Clash 连 EasyConnect 切 DSH） | 先 `probe_network.py` 判分流 → `elsevier_b1_runner.py` → `webvpn_runner.py` → `ego-browser` 人机协同（承接 `B_AGG`/`B3` CARSI），结束用 `ledger.py handoff-c` 生成阶段 C 交接单 | 直接复制粘贴 `<工作目录>/HANDOFF_TO_STAGE_B.md` 第 4 节自动生成好的启动口令！ |
| **第 3 步** | **`literature-rescue-deliver`**（阶段 C） | 所有波次结束，准备验收交付（纯本地离线，不挑网络） | 用 `deliver_reconcile.py`（自动读取 `_state/manifest.json`）复验 PDF、生成各组 4 件套并运行 `--verify-only` 四等式 100% PASS | `请用 literature-rescue-deliver 对 <工作目录>/_state 做阶段 C 质检与 4 件套回写到 <新交付根目录>，并跑 --verify-only 验收。` |

### 1. 10 秒网络、多出版社分流与 Elsevier 真实验权检测（阶段 B 启动前必跑）
```powershell
python scripts/probe_network.py --elsevier-doi 10.1016/j.jss.2026.05.002
```
- **为什么不用默认的 `scansci-pdf elsevier-check`？** 因为其内置 2020 Lancet 样本 + `HEAD` 探测在校外也会返回 200（假阳性）。本脚本直接调用 `view=FULL → main.pdf EID` 拉取真实非 OA 付费论文，只有返回多页正文（`FULL_TEXT_ENTITLED`）才算真解锁！
- **自动区分真·全局校园网与域名分流**：部分高校客户端 VPN（如 EasyConnect / aTrust）采用**应用层域名分流（LSP/WFP）**，导致仅白名单学术域名走校园网、其余出版商仍走普通宽带。本脚本同步检测多出版社机构识别与 WebVPN 网关连通性，自动给出 `FULL_CAMPUS` 或 `SPLIT_TUNNEL_ELSEVIER_ONLY` 结论——若为后者，跑完 `B1` 后直接转 `B3` CARSI / `B4` WebVPN 或可见浏览器人机协同，杜绝将校外页误判为无订阅。

### 2. 全局账本查看与 DAG 跨桶自动出队
```powershell
# 查看全量进度与各桶剩余分布（精简 JSON，不浪费 Agent Token）
python scripts/ledger.py --state-dir <工作目录>/_state summary

# 按桶提取待抓队列（自动跳过已入账成功项与已终结项）
python scripts/ledger.py --state-dir <工作目录>/_state next-queue --bucket B2 --out <工作目录>/_state/q_B2.json

# 一桶跑完后，按失败类型单向流转到下一桶（确认无订阅/无在线 PDF 自动打终态拦截）
python scripts/ledger.py --state-dir <工作目录>/_state route-failures --from-bucket A2
```

### 3. 校园网直连 / WebVPN / 可见浏览器柔和轮转批跑（默认 200–300 篇/天）
```powershell
# B1 · Elsevier API 柔和串行（默认 1 线程 4-8s + 日限 250 / 单社日限 45 / 单轮 60）
python scripts/elsevier_b1_runner.py --state-dir <工作目录>/_state --staging-dir <工作目录>/_staging/B1 --preset presets/my_school.local.json

# B2 · 真·校园内网多社轮转直连（默认 8-16s + 单社最小间隔 35s + 每 20 请求休 4 分钟 + 机构身份硬红线）
python scripts/webvpn_runner.py --mode campus --state-dir <工作目录>/_state --preset presets/my_school.local.json `
  --staging-dir <工作目录>/_staging/B2

# B4 · WebVPN 多社轮转兜底（默认 15-28s + 单社最小间隔 55s + 每 15 请求休 5 分钟 + limited.png 冷却 30 分钟）
python scripts/webvpn_runner.py --mode webvpn --state-dir <工作目录>/_state --preset presets/my_school.local.json `
  --cookie-file <你的 instsci-cookies.json 路径> --staging-dir <工作目录>/_staging/B4

# Tier 2 · 首选 ego-browser 人机协同闭环（馆藏核对 → 生成 DSH 派单口令 → 子交付包一键验真回流主账本）
python scripts/packet_helper.py match-holdings --preset presets/my_school.local.json --state-dir <工作目录>/_state
python scripts/packet_helper.py export-brief --bib <子清单.bib> --delivery-dir <独立交付目录> --preset presets/my_school.local.json --out brief_ego.md
python scripts/packet_helper.py ingest-packet --packet-dir <独立交付目录> --state-dir <工作目录>/_state --staging-dir <工作目录>/_staging/EGO

# Tier 2 备选 · 仅在未安装 ego-browser 时使用的命令行可见浏览器脚本（遇验证自动暂停由用户操作）
python scripts/interactive_browser_runner.py --state-dir <工作目录>/_state --bucket CF_PENDING `
  --mode direct --preset presets/my_school.local.json --staging-dir <工作目录>/_staging/CF_PENDING
```
> 推荐优先使用 **`ego-browser` 对话式人机协同**（攻略见 `skills/literature-rescue-execute/references/ego_portal_playbooks.md`），零终端阻塞、完美支持 EBSCO/Ovid 聚合库、CARSI 联邦认证与 Silverchair/Atypon 复杂页面；若使用备选命令行脚本遇到 Windows 沙箱 `WinError 5`，请在非沙箱权限或本地终端中运行。

### 4. 阶段 C：PyMuPDF 复验、多目录 4 件套回写与双口径对账
```powershell
# 独立复验某个目录的全部 PDF（≥10KB、%PDF-、PyMuPDF 可读页数、踢出 1 页试读）
python scripts/verify_pdf.py <工作目录>/_staging

# 按原目录清单一次性生成各组 4 件套并执行四等式硬校验（原目录严格只读不修改！）
python scripts/deliver_reconcile.py --manifest manifest.json --state-dir <工作目录>/_state --out-root <新交付根目录>

# 也可随时独立复盘已交付成品（不修改文件，逐一复验实盘 PDF、Excel 历史行、.bib 顺序与四等式）
python scripts/deliver_reconcile.py --verify-only --manifest manifest.json --state-dir <工作目录>/_state --out-root <新交付根目录>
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
