> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 陶艺窑炉釉料跨语检索

陶艺工坊釉料库管理员处理试烧委托的釉料代号和窑温区间。服务产出带烧成温域和样片核验的替釉建议。
[请求与发布契约](docs/SPEC.md) · [规则和退化场景](docs/DEPTH.md)

## 本地演示

```sh
PYTHONPATH=src python3 -m glazebench.cli demo
python3 -m unittest
```

演示在临时数据库中执行正常决策、业务变更、退化决策与回滚。`diagnostics` 包含来源版本、过滤原因和排序证据。

## HTTP 服务

```sh
docker compose up -d --build --wait
curl http://127.0.0.1:18217/healthz
curl http://127.0.0.1:18217/routes
```

Compose 使用固定时钟的演示档案，端口只绑定本机。演示请求和变更数据位于 `sample_data/glaze_specs.json`。
决策端点是 `POST /substitute`。在本地演示中可用 `Authorization: Bearer field-demo-local`。
接入真实数据时直接启动 `python3 -m glazebench.api --db state/decisions.sqlite`，通过环境变量配置运营端与读取端身份，按《请求与发布契约》导入档案。

## 连续操作

`cli seed` 写入初始示例，`cli publish FILE` 发布增量，`cli versions` 查看切换历史。
`cli substitute FILE` 执行在线决策，`cli inspect FILE` 查看分模块证据，`cli rollback FILE` 恢复历史快照。
`FILE` 支持 `-` 作为标准输入。CLI 命令通过 `PYTHONPATH=src python3 -m glazebench.cli` 调用。

## 同炉试烧单（M7）

工坊从釉料检索档案开同炉试烧单：委托上报窑炉可用温区与空位（容量）、惯用窑温，以及每款照来单的片数。系统在当前发布档案中解析逐款实测温域与试片批号，选定本炉温度和试片组合，并在 SQLite 事务内签发、占用批号库存；工坊凭回执领片。

```sh
PYTHONPATH=src python3 -m glazebench.cli kiln-demo
PYTHONPATH=src python3 -m glazebench.cli seed
PYTHONPATH=src python3 -m glazebench.cli --db state/decisions.sqlite kiln-order order.json
```

HTTP 端点为 `POST /kiln-orders`（`POST /trial-orders` 是同一实现的别名），凭证与 `/substitute` 相同。演示场景（惯用温优先、偏开提款数、超容量拒绝、两张委托并发同批领片）位于 `sample_data/kiln_orders_demo.json`。

业务硬规则：

- 单上窑温必须落在每块选中试片的实测温域内，且属于至少一个上报窑炉温区；区间均按闭区间处理，边界覆盖。
- 选中组合的片数总和不得超过本炉空位；`policy: "exact"` 要求整单同炉，公共温域不存在或超容量时直接拒绝签发；默认 `policy: "max-load"` 在温区/温域边界与惯用温候选上枚举，优先最大化试烧款数，再最小化相对惯用窑温的调温偏离。
- 每款按来单片数备料；单款片数超过容量、釉号不可见/无实测温域等都会在回执 `omitted`/`reasons` 中归因。
- 两张委托同时领取同一批号试片时，签发总数由 `BEGIN IMMEDIATE` 事务中的条件更新（`issued + pieces <= stock`）保证不超过该批库存；竞争失败的整单拒绝且不留部分预留。
