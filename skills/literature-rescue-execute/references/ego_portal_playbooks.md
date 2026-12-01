# Ego-Browser 人机协同与学术平台取文速查手册

> **定位**：当纯 HTTP 快车道遇到 Cloudflare/403、聚合全文库检索（EBSCO / ProQuest / Ovid）、或需要识别页面真实机构横幅时，**首选由 Agent 驱动用户可见的 `ego-browser`（`ego-lite`）进行对话式人机协同**（告别终端 `input()` 阻塞与 Playwright Windows 沙箱 `WinError 5`）。仅在未安装 `ego-browser` 时，再降级使用 `scripts/interactive_browser_runner.py`。

---

## 一、对话式人机协同执行铁律（按渠道逐个推进 + 柔性限速）

与纯 HTTP 批跑的「多出版商轮转」不同，`ego-browser` 需维持各平台的站内检索页与会话上下文，因此采用**「渠道内探针 → 通过后低频串行收割 → 遇阻即停切下一渠道」**策略：

1. **只读派单 + 独立交付包**：严禁在 `ego-browser` 执行子任务时直接改写主账本与原始分类目录；新建独立交付目录，统一输出：
   - `pdfs/<UID>.pdf`（仅放已通过 PyMuPDF 与身份核验的正文 PDF）
   - `results.jsonl`（每个 UID 唯一 1 行，字段见下文第四节）
   - `渠道汇总.md`（各渠道探针证据与三态汇总，硬校验 `成功 + 失败 + 暂缓 == 输入总 UID 数`）
2. **每渠道 1–2 篇真实全文探针**：
   - 先选该渠道最典型的 1–2 篇目标文献（优先核对学校订购卷期范围内的代表期刊），走通「打开页面 → 确认机构身份 → 下载真实 PDF → PyMuPDF 验真」全链路。
   - **探针通过**：继续低频串行收割该渠道剩余条目（单篇随机间隔 **`10–22s`**，每 18 篇休眠 `2–3 分钟`，单渠道单日上限 **`45–60 篇`**，全机构每日合计遵守 **`200–300 篇`** 红线）。
   - **探针失败**：立即暂停该渠道，记录清晰证据并切换下一渠道，绝不盲撞剩余条目。
3. **异步对话暂停（严禁自动绕过人机验证）**：
   - 遇到学校统一认证登录、CARSI 登录、或 Cloudflare/Turnstile 人机验证时，保留当前 `ego-browser` 标签页不动，**立刻暂停并在聊天中通知用户手动完成**；用户回复完成后再恢复同会话执行。

---

## 二、权限真伪三判法（杜绝假性无订阅与误杀）

| 页面实测现象 | 判定结论 | 写入状态 | 处置动作 |
|---|---|---|---|
| 页面明确出现本校机构横幅（如 `Access Provided by <本校>` / 图书馆欢迎语），但目标卷期明确标注无权限/仅付费购买 | **真·机构无订购** | `failed`（`institution_no_subscription`） | 若代表期刊连续 2 篇如此，整渠道止损 |
| 页面标 `Available to Purchase` 且**无机构横幅**，检查机构登录页亦无本土联邦/本校入口 | **当前出口无该社权限** | `failed`（单出口）或转 `B3/B4` 复核 | 整渠道止损，记录入口与登录页核验截图/证据 |
| 已登录综合库/回溯平台，但可用资源列表中**未开通目标子库**；或遇临时限流 / 429 / 人机验证未放行 / 达当日配额上限 | **未确认权限 / 暂缓** | `deferred`（暂缓，非终态） | 保留在队列中待换入口、复核或次日续跑 |

---

## 三、常见学术平台取文招式（Agent 照方抓药）

### 1. 综合全文聚合库（高价值：可救回原社无订阅及大量无 DOI 文献！）
- **EBSCO（Academic Search Complete / MEDLINE with Full Text 等）**
  - 从本地 `presets/my_school.local.json` 中本校 EBSCO 入口进入，确认页头出现本校机构名称。
  - 优先使用默认联合检索（通常已同时覆盖 ASC + MEDLINE 等全部已购子库，重叠条目无需换子库重复检索）；**有 DOI 按 DOI 检索，无 DOI 按精确题名检索**。
  - 若查看器内置 PDF 难以直接另存，检查网络请求中的 `/api/researcher-edge-aggregator/v1/records/<id>/fulltext/pdf` 返回的真实 PDF 地址（如 `content.ebscohost.com/cds/retrieve?...`）直接拉取并验真。
- **ProQuest Central / OvidSP**
  - 进入后**先看账号可用资源/数据库列表**（不要盲目搜索）：确认目标全文子库或回溯库确实已激活，再跑探针；若仅开通文摘库或未含目标回溯包，直接整批标 `deferred` 并记录可用资源清单。

### 2. 强防护出版商平台（Silverchair / Atypon / HighWire）
- **Silverchair 系列（AMA / JAMA Network、Oxford Academic、AACR、ASCO 部分合作刊等）**
  - 若页面显示本校机构横幅但浏览器内 `page.fetch(citation_pdf_url)` 返回 403，通常是防盗链校验或签名水印 CDN（如 `watermark*.silverchair.com`）：提取页面真实 PDF 链接后，携带当前浏览器会话的 `document.cookie` + `navigator.userAgent` + `Referer` 发起低频请求。
  - 若 `citation_pdf_url` 跳转至 `/crawlprevention/governor` 且页面无机构标识，属于防护拦截或无权限，严禁反复刷新。
- **Atypon / Literatum 系列（ASCO Publications、Wiley、SAGE、Taylor & Francis、RSNA、Mary Ann Liebert）**
  - `/doi/pdf/{doi}` 返回 403 时，优先在浏览器标签页打开 `/doi/pdfdirect/{doi}`；若 `document.contentType === "application/pdf"`，直接保存该响应并过 PyMuPDF 验真。
  - 国内高校对 `10.1089`（Mary Ann Liebert）与 `10.1177`（SAGE）优先检查 `sage.cnpereading.com` 镜像通道。

### 3. CARSI 联邦认证平台（`B3` 推荐统一走 `ego-browser` 人机协同）
- **适用范围**：ScienceDirect / Wiley / Springer / Nature / Taylor & Francis / SAGE / IEEE / ASCE 等支持 CARSI 的平台（尤其是 Cloudflare 防护较严的 Wiley / Taylor & Francis，或校外/分流未覆盖时）。
- **标准操作流**：
  1. 先用 `packet_helper.py match-holdings --buckets B3,CF_PENDING --export-dir <目录>` 按平台切分子 `.bib` 并通过 `export-brief` 派单；
  2. 打开该平台第 1 篇探针论文落地页 → 点击 `Access through your institution` / `Institutional Login` → 选择 `CARSI` 并搜索选择本校；
  3. 跳转至学校统一身份认证（IdP）登录页或弹出 Cloudflare 验证时，**立即暂停并在聊天中通知用户手动完成登录/验证**；
  4. 用户回复登录完成后，确认页面出现本校机构横幅并复用同一浏览器会话低频串行收割该平台剩余条目（单篇间隔 `12–22s`，单平台日限 `45–50` 篇）；
  5. 若页面已明确显示本校机构横幅但该期刊/卷期仍提示无全文，按“真·机构无订购”标 `failed`（`institution_no_subscription`），连续 2 篇代表刊如此即整平台止损，**不再转 B4 WebVPN**。

### 4. NSTL 回溯库与其他国内开放回溯平台
- 探针必须走到**文章级下载按钮**为止：部分 NSTL 入口校园 IP 可查题录摘要，但点击全文跳转至文献传递（`qwwx.nstl.gov.cn`）而非直接 PDF；确认无直接下载链路时应整批记 `deferred` 并注明需走文献传递，避免空转。

### 5. OA 兜底补漏（不替代原渠道结论）
- 渠道探针失败或无 PDF 的有 DOI 条目，可顺手批量查一次 Unpaywall / EuropePMC（仅拉取非 Cloudflare 拦截的开放存档，如 HAL、JMIR、PMC、机构仓储）。命中时在 `results.jsonl` 记为成功，并注明「原渠道失败 + OA 兜底成功」。

---

## 四、标准交付包契约与一键回流主账本

执行端（如 DSH + `ego-browser`）完成后，交付目录下必须包含：
1. `pdfs/<UID>.pdf`（PyMuPDF 可打开、页数 `≥ 2` 或核实为单页短文/摘要、DOI 或题名/作者/卷期页码核对通过；登录页/摘要/SI/错配必须剔除）
2. `results.jsonl`（每 UID 1 行）：
   ```json
   {"uid": "A1_0042", "cite_key": "...", "source_group": "A1", "source_bib": "...", "channel": "AMA / JAMA Network", "title": "...", "doi": "10.1001/...", "status": "成功", "channels_attempted": ["AMA / JAMA Network"], "source_url": "https://...", "pdf_path": "pdfs/A1_0042.pdf", "failure_reason": "", "verified": true}
   ```
   （`status` 支持中文 `成功`/`失败`/`暂缓` 或英文 `success`/`failed`/`deferred`，`ingest-packet` 自动兼容）
3. `渠道汇总.md`（各渠道探针详情 + 三态计数总表，满足 `成功 + 失败 + 暂缓 == 输入总 UID 数`）

回到主工作区后，运行一条命令即可自动复验并合入共享 `_state/` 主账本：
```powershell
python scripts/packet_helper.py ingest-packet --packet-dir <交付目录> --state-dir <工作目录>/_state --staging-dir <工作目录>/_staging/EGO
```
