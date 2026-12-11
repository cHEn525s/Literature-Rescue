# DAG 跨桶流转与终态硬拦截规范

## 拓扑顺序（严格单向，全程仅切 1 次网）

```text
[阶段 A · 代理态]  Stage 0(清洗/补DOI/嗅探) ─▶ A1(OA/MDPI) ─▶ A2(<=2022灰源) ─▶ A3(纯无DOI)
                                                  │                │
                           (阶段 A 失败项按 DOI/年份攒进阶段 B，绝不中途切网)
                                                  ▼                ▼
[阶段 B · 校园态]                             B1(Elsevier API) ─▶ B2(校园/EasyConnect直连) ─▶ B3(CARSI) ─▶ BROWSER_PENDING(ego-browser)
```

## 失败类型分流与终态拦截表

| 来源桶 | `fail_stage`（失败阶段） | 动作 | 目标桶 / 终态 |
|---|---|---|---|
| `Stage0` | 补回已核验 DOI | 流转 | 按 OA / 年份 / 馆藏 / 前缀归入 `A1` / `A2` / `B1` / `B2` / `B_AGG` |
| `Stage0` | 仍无 DOI | 流转 | `A3` |
| `A1` | `oa_link_dead_or_no_pdf` / `pmc_antibot_pow_gate` / `not_pdf` | 流转 | `year <= 2022` → `A2`；`10.1016/` → `B1`；单社明确未订现刊 → `B_AGG`；其余 → `B2` |
| `A2` | `scihub_miss` / `turnstile_or_not_found` / `grey_miss` | 流转 | `10.1016/` → `B1`；单社明确未订现刊 → `B_AGG`；其余有 DOI → `B2`（不做低收益二次灰源复捞） |
| `A3` | `a3_public_miss_needs_aggregator`（公开网无 PDF 但有题名） | 流转 | `B_AGG`（交阶段 B EBSCO/聚合库按题名检索，**不提前误杀为终态**） |
| `A3` | `no_online_pdf_found` / `no_pdf_html_only` / `no_doi_pmid_no_online_pdf` | **终止** | `TERMINAL_NO_ONLINE_PDF`（无题名或确认无在线 PDF，交人工馆际互借） |
| `A3` | `status="deferred"`（如 `a3_unconfirmed_pdf_availability` / 403 / 超时） | 保留原桶 | 留在 `A3`（`terminal=false`），待阶段 B 覆盖域按需复核，**严禁误杀为终态** |
| `B1` | `institution_no_subscription`（API `NOT_ENTITLED`） | 流转 | `B3`（CARSI ScienceDirect 复核 1 次） |
| `B1` | `rate_limited` / `timeout` | 原桶重试 | 冷却 60s 原桶重试 1 次 |
| `B2` | `campus_not_recognized`（页面未识别本校身份 / EasyConnect 域名未分流） | 流转 | CARSI 平台 → `B3`；其余 → `BROWSER_PENDING`（交 `ego-browser` 核验，**绝不标终态**） |
| `B2` | `institution_no_subscription`（**仅当页面明确识别出本校机构身份且仍无全文**） | **终止** | `TERMINAL_NO_SUB`（绝不浪费后续浏览器/CARSI 精力） |
| `B2` | `site_403_cloudflare` / `cloudflare_stop_loss_skipped` / `site_403_or_challenge` | 挂起 | 属 CARSI 平台 → `B3`；其余 → `BROWSER_PENDING`（非终态，首选 `ego-browser` 人机协同） |
| `B2` | 其他非无订阅失败 | 流转 | 属 CARSI 平台 → `B3`；其余 → `BROWSER_PENDING` |
| `B3` | `institution_no_subscription`（已识别本校身份仍无订购） | **终止** | `TERMINAL_NO_SUB` |
| `B3` | `carsi_session_error` / `rate_limited` / `timeout` | 原桶重试 | 留在 `B3` 待会话恢复后重试 |
| `B3` | `carsi_not_supported` / `site_403_cloudflare` / 其他非无订阅失败 | 流转 | `BROWSER_PENDING`（首选 `ego-browser` 在校园网/EasyConnect 浏览器内核验） |
| `BROWSER_PENDING` | `rate_limited` / `timeout` / `session_expired` | 原桶重试 | 留在 `BROWSER_PENDING` 待复核 |
| `BROWSER_PENDING` | 其他已确认失败（如 `institution_no_subscription` / `doi_not_found_404`） | **终止** | 写入最终未取得清单 |
| `B_AGG` | `rate_limited` / `timeout` / `session_expired` | 原桶重试 | 留在 `B_AGG` 待聚合库会话恢复后续跑 |
| `B_AGG` | `aggregator_miss` / `institution_no_subscription` | **终止** | 交原文传递（如百链/馆际互借），不再回头撞单社直连 |

> **B2 终态硬红线**：在 `B2` 中，**仅当页面明确识别出本校机构身份且仍提示无全文时**，才允许标记 `institution_no_subscription` 终态；若未出现本校机构标识（例如客户端 VPN 按域名分流导致 Python 走普通宽带 IP），一律标 `campus_not_recognized` 流转给 `B3` / `BROWSER_PENDING`。
> **流转作用域红线**：`ledger.py route-failures --from-bucket <B>` 严格匹配 `(uid, bucket == B)` 的最后一条事件且仅处理 `status == "failed"`；`deferred` 与尚未在 `<B>` 尝试过的条目保持原桶不动。

## 7 大标准失败归因分类（交付表统一口径）
1. `机构无订阅`
2. `站点 403/Cloudflare 验证未完成`
3. `无 DOI/PMID 或无在线 PDF 版本`
4. `长尾出版商暂缓（冷却停损 / 待复核）`
5. `PDF 下载/查看器失败`
6. `候选 PDF 不符`
7. `题录未定位`
