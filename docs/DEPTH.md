# 业务模块与运行边界

## 功能模块

| 模块 | 业务模块 | 功能 | 核心代码 | 单元测试 |
|---|---|---|---|---|
| M1 | glaze_notation | 解析请求、约束与可检索词 | `src/glazebench/glaze_notation/interpretation.py` | `tests/test_glaze_notation.py` |
| M2 | kiln_readings | 按发布时钟选择当前版本 | `src/glazebench/kiln_readings/selection.py` | `tests/test_kiln_readings.py` |
| M3 | pigment_channels | 编制候选与来源证据 | `src/glazebench/pigment_channels/ranking_signals.py` | `tests/test_pigment_channels.py` |
| M4 | firing_match | 过滤不符合执行约束的记录 | `src/glazebench/firing_match/restrictions.py` | `tests/test_firing_match.py` |
| M5 | glaze_order | 择优与明确降级 | `src/glazebench/glaze_order/ordering.py` | `tests/test_glaze_order.py` |
| M6 | tile_trial | 产出操作回执并汇总 | `src/glazebench/tile_trial/outcome.py` | `tests/test_tile_trial.py` |
| M7 | kiln_order | 同炉试烧单：温域交集选温、容量配载、批号库存并发签发 | `src/glazebench/kiln_order/planning.py`、`inventory.py`、`service.py` | `tests/test_kiln_order.py` |

## 退化边界

| 边界 | 输入 | 风险 | 处理 | 代码位置 | 测试 |
|---|---|---|---|---|---|
| TRAP-45 | 组合字符、全角符号与 Emoji 混排 | 重写前后无法定位原文 | 保留原文 Unicode 区间 | `src/glazebench/glaze_notation/service.py` | `tests/test_glaze_notation.py::TestRequest::test_unicode_offsets` |
| TRAP-42 | 未来记录已到达但还未生效 | 提前参与结果 | 在读视图和候选来源按事件时间裁剪 | `src/glazebench/kiln_readings/selection.py` | `tests/test_kiln_readings.py::TestEdition::test_future_record_is_absent_at_query_time` |
| TRAP-26 | 旧游标与新游标竞争发布 | 覆盖当班变更 | 事务内对比游标并拒绝旧写入 | `src/glazebench/kiln_readings/service.py` | `tests/test_kiln_readings.py::TestEdition::test_stale_publication_is_rejected` |
| TRAP-54 | 规则或档案切换后复用旧检索结果 | 用旧来源生成新回执 | 当前来源摘要与可见列表共同标识，发布和回滚重算 | `src/glazebench/kiln_readings/selection.py` | `tests/test_kiln_readings.py::TestEdition::test_version_replay_restores_old_index` |
| TRAP-43 | 召回源空集 | 除零或误发一个兜底条目 | 明确零覆盖与空召回 | `src/glazebench/pigment_channels/service.py` | `tests/test_pigment_channels.py::TestCandidate::test_empty_corpus_remains_defined` |
| TRAP-23 | 临时限制结束时刻 | 相邻窗口被重复禁用 | 使用半开窗口 | `src/glazebench/firing_match/contracts.py` | `tests/test_firing_match.py::TestGate::test_half_open_control_window` |
| TRAP-19 | 全局和单记录限制同时命中 | 规则顺序改变处理结果 | 统一按阶段过滤并对结果归因 | `src/glazebench/firing_match/service.py` | `tests/test_firing_match.py::TestGate::test_overlapping_rules_are_order_independent` |
| TRAP-53 | 长短和空查询混合批请求 | 候选统计相互影响 | 独立计算候选和排序证据 | `src/glazebench/tile_trial/service.py` | `tests/test_tile_trial.py::TestWorkflow::test_online_and_separate_batch_agree` |

## 同炉试烧单（M7）边界

| 边界 | 输入 | 风险 | 处理 | 代码位置 | 测试 |
|---|---|---|---|---|---|
| KILN-1 | 单上窑温 | 温度落在某块试片实测温域外 | 选温必须同时属于上报温区与全部入选温域的闭区间交集；回执 `audit` 复核 | `kiln_order/planning.py::plan_commission` | `tests/test_kiln_order.py::TestPlanning::test_usual_temperature_is_kept_when_all_domains_cover_it` |
| KILN-2 | 惯用窑温与偏开选温 | 死守惯用温会少试几款 | 枚举温区/温域端点与惯用温候选，款数优先、调温偏离次之；输出 `tradeoff` 证据 | `kiln_order/planning.py::plan_max_load` | `tests/test_kiln_order.py::TestPlanning::test_deviating_temperature_fits_more_glaze_types` |
| KILN-3 | 来单片数合计超过空位 | 超容量组合被签发 | 配载按片数约束取最大款数；`exact` 整单超容量返回 `kiln-capacity-exceeded` 拒绝且不占库存 | `kiln_order/planning.py::pack_max_types`、`plan_exact` | `tests/test_kiln_order.py::TestPlanning::test_exact_policy_rejects_over_capacity_combo`、`TestDeskAndHttpIntegration::test_desk_exact_over_capacity_is_rejected_without_stock_movement` |
| KILN-4 | 两张委托并发领同批试片 | 并发签出超过批号库存 | 单事务 `BEGIN IMMEDIATE` + 条件更新预留，失败整单回滚拒绝；令牌幂等回放 | `kiln_order/inventory.py::KilnOrderBook.commit_receipt` | `tests/test_kiln_order.py::TestBatchStockBook::test_concurrent_commissions_never_oversell_batch`、`TestDeskAndHttpIntegration::test_desk_concurrent_orders_share_batch_stock_six_against_ten` |
| KILN-5 | 同一委托重试 | 重复签发重复占库存 | 回执令牌由演员、游标、`at` 与规范化请求指纹构成，已存令牌直接回放 | `kiln_order/service.py::decide` | `tests/test_kiln_order.py::TestBatchStockBook::test_same_token_replays_without_double_reservation` |
| KILN-6 | 釉号缺失/无实测温域/区间非法 | 用不存在的温域签发 | 解析当前可见生效档案；缺失归因 `unknown-glaze`/`range-uncertified`，请求体非法抛 `InputError`（HTTP 400、CLI 退出 2） | `kiln_order/service.py::catalog_from_frame`、`kiln_order/contracts.py` | `tests/test_kiln_order.py::TestPlanning::test_unknown_glaze_and_uncertified_range_are_diagnosed`、`TestDeskAndHttpIntegration::test_http_kiln_order_endpoint_and_alias` |

运营员可使用 inspect 查看切换前后的诊断。人工处理、禁售和权限缺失由服务使用同一套查询链路产生。
