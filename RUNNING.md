# 本地运行

当前项目为 Python 3.11 纯标准库工程（零第三方依赖），当前执行环境不提供 Docker，无需创建 `.venv`，也不要运行 `pip` / `uv install` 或 `docker compose`。

直接运行测试（0 秒启动）：

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

若当前环境已预装 `pytest`，也可直接运行：

```sh
PYTHONPATH=src python3 -m pytest -q
```

请优先使用仓库自带的 CLI 子命令进行终端探测、压测与对抗验证：

```sh
# 常规演示与退化路径
PYTHONPATH=src python3 -m violin_luthier_ab.cli demo
PYTHONPATH=src python3 -m violin_luthier_ab.cli degraded

# 增强监测入口（run）：解析工位/探头计数 -> 探头毛刺隔离 -> 系统裁定抑噪尺度
# -> 复用 SRM/Welford 与优先级熔断 -> 产出停修/放行/待复核结论并写入可回读 JSON
PYTHONPATH=src python3 -m violin_luthier_ab.cli run \
  --input sample_data/probe_glitch_workstations.json \
  --book /tmp/verdict_book.json --output /tmp/verdict.json
PYTHONPATH=src python3 -m violin_luthier_ab.cli verdicts --book /tmp/verdict_book.json

# 压测（bench）：默认门禁 吞吐比 >= 1.30、p99 <= 100ms、RSS <= 256MiB，
# 全部通过退出码 0，任一不过退出码 1；报告可用 --output 落盘
PYTHONPATH=src python3 -m violin_luthier_ab.cli bench
PYTHONPATH=src python3 -m violin_luthier_ab.cli bench --iterations 800 --output /tmp/bench.json

# 对抗验证（fuzz / fault-replay）：确定性种子生成探头毛刺、爆音、渐进潮、全零零方差
PYTHONPATH=src python3 -m violin_luthier_ab.cli fault-replay
PYTHONPATH=src python3 -m violin_luthier_ab.cli fault-replay --input sample_data/fault_replay_scenarios.json
PYTHONPATH=src python3 -m violin_luthier_ab.cli fuzz --seed 20261208 --cases 200 --output /tmp/fuzz.json
```

`run` 未指定 `--book` 时会按 `configs/monitoring_policy.json` 的 `verdict_book_default`
写入 `artifacts/monitoring_verdict_book.json`（该目录已被 `.gitignore` 忽略）；
结论记录同时写入 SQLite `monitoring_verdict_records` 表，可经
`GET /api/ab/verdicts` 或 `dump-ledger` 导出包中的 `monitoring_verdicts` 回读。
启动服务时直接沿用 README 里的本地命令，去掉 `docker compose exec -T app`。
