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
