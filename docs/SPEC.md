# 业务接口与发布契约

`POST /substitute` 接收对象。`text` 为查询内容，`context` 包含业务参数，`limit` 限制返回条数。
`session` 与正整数 `turn` 必须一起出现。只有运营角色可以显式回放 `at`。时间为 UTC Unix 秒，区间左闭右开。
请求中的角色字段不参与授权。HTTP 角色由凭证分配，CLI 的 `--role` 由已获本地数据库访问权限的操作员传入。

`GET /healthz` 返回健康状态和当前发布游标。`GET /routes` 列出所有路由。
`POST /substitute/batch` 接收最多 30 个无会话请求，返回逐条结果与汇总。
`POST /substitute/inspect` 返回查询归一、来源、许可过滤、召回和排序的统计，需要运营角色。

## 发布与回滚

`POST /publications` 需要 `expected_cursor`、`effective` 和 `patch`。
`records` 用于全量档案，`changes` 接收包含 `action`、`id`、`at` 的记录级事件。`upsert` 另带 `record`。
档案记录需要 `id`、`label`，可带 `begin`、`until`、`updated`、`text`、`tags`、`roles` 与 `meta`。
发布游标单调递增。SQLite 事务并发比较当前游标。冲突返回 409，运营员可查看 `GET /versions` 后重提。
回滚请求提供 `expected_cursor`、`generation`、`effective`。回滚产生新游标，保留中间发布历史。
回执包含游标、来源摘要、原因码、匹配证据和实际业务行动。需要转人工时 `status` 为 `manual-review`。

## 身份与部署

`OPERATOR_KEY` 提供运营密钥。`READER_KEYS` 为 JSON 对象，键是读取密钥，值形如 `{"id":"reader-01","roles":["membership"]}`。
`--sample` 会加载演示角色和固定时钟，供本机操作。服务接收最大 512 KB 的请求体。持久化文件启用 SQLite WAL。
具体的档案字段、查询、变更与业务状态可以查看本工程自带的数据文件。

## 同炉试烧单

`POST /kiln-orders`（`POST /trial-orders` 为同一实现的别名）接收一份委托对象，凭证要求与 `POST /substitute` 相同：任意有效 Bearer 密钥即可调用，请求体中的角色字段不参与授权；非运营角色回放历史 `at` 会得到 400。

请求字段：

- `commission`（或 `commission_id`/`order_id`）为委托号；`at` 为 UTC Unix 秒，默认取服务时钟。
- `policy`：`max-load`（默认）由系统选定本炉温度与试片组合，枚举温区与温域端点及惯用温候选，先最大化可同炉的釉款数（固定片数下按片数升序配载），再最小化相对惯用窑温的偏离；`exact` 要求来单全部釉款共用同一温度，不可行即整单拒绝。
- `kiln`：`zones` 为闭区间 `[low, high]` 列表（也接受单个 `[low, high]`）；`capacity` 为本炉空位数（片数上限，正整数）；`usual` 为惯用窑温（可选）。字段也接受 `temperature_zones`、`empty_slots`、`usual_temperature` 及中文别名。
- `items`：`[{glaze, pieces}]`，`glaze` 对应当前发布且对调用者可见的档案记录 `id`，`pieces` 为该款照来单备料的片数（正整数）；纯字符串项按 1 片处理；同一釉号重复出现时合并片数。
- `stock`：可选批号库存，`{lot: count}` 或 `[{batch, stock}]`；仅在批号尚不存在时写入。档案 `meta.trial_stock` 与隐式默认 100 作为后备初始库存。

回执 `status` 为 `issued` 或 `rejected`，并带 `issued` 布尔。签发回执包含：`temperature`、`temperature_basis`（`usual`/`nearest-usual`/`boundary-optimum`/`intersection-midpoint`）、`adjustment`、`zones`/`zone`、`capacity`/`slots_used`/`slots_free`、`lines`（每款 `glaze`、`label`、`pieces`、`batch`、`tile_ref`、`measured_range`、`thermal_headroom_low/high`）、`omitted`（未入选行及原因码）、`tradeoff`（惯用温与最优温的款数、温差对比）、`candidate_evidence`（各候选温度的覆盖与配载证据）、`usual_load`、`cursor`/`generation`/`edition_digest`、`receipt` 与 `audit`/`audit_state`。

拒绝原因码包括 `unknown-glaze`、`range-uncertified`、`invalid-measured-range`、`line-exceeds-capacity`、`kiln-capacity-exceeded`、`no-common-temperature`、`no-feasible-temperature`、`no-eligible-glaze`、`temperature-not-covered`、`capacity-packed-out`、`batch-inventory-exhausted`。库存竞争失败的拒绝回执带 `shortage`（批号、请求数、库存、已签数、可用数）与 `attempted_lines`，且不产生任何批号预留。

并发与幂等：批号库存保存在同一 SQLite 文件的 `kiln_batch_stock(stock, issued)` 表；每次签发在单个 `BEGIN IMMEDIATE` 事务内对每个批号执行条件更新 `issued = issued + ? WHERE batch = ? AND issued + ? <= stock`，影响行数不为 1 即回滚并返回 `batch-inventory-exhausted`，因此两张同时提交的委托签出总数不会超过该批库存。回执令牌为 `fingerprint([actor 身份, cursor, at, 规范化请求])`；相同令牌的重复提交直接回放已存回执，不会重复预留。

