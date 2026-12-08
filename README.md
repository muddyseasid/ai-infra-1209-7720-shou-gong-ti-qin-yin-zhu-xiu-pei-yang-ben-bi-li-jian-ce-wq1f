> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 手工提琴音柱修配师推荐正交分流与杂音返修熔断引擎 (`violin_luthier_ab`)

纯 Python 3.11 标准库实现的手工提琴音柱修配师推荐正交实验分流、互斥冲突仲裁、杂音返修实时监控与自动熔断回切后端系统。

## 模块构成

- `luthier_req_router`：修配工单接入校验、木材年代与弧高琴弦张力特征提取及分流实体键标准化。
- `soundpost_ortho_matrix`：基于 SHA-256 盐值哈希的正交层分桶、多规则优先级仲裁与生效窗重叠检测。
- `tone_srm_monitor`：Pearson 卡方样本比例失配（SRM）检验与单趟 Welford 十四日杂音返修率统计监控。
- `buzz_rework_breaker`：按固定安全优先级仲裁触发熔断，自动回切实验层并更新 `config_hash`。
- `strings_uplift_eval`：对照与实验组返修率抬升估算及 Welch 双样本置信区间，安全防护空桶与零方差平局。
- `violin_exp_registry`：SQLite WAL 版本化实验注册库，严格执行单调修订号乐观锁、时间窗冲突标记与下游失效广播。
- `luthier_ab_ledger`：校验上游 `config_hash` 后持久化分流裁决单与熔断凭证，支持原子 JSON 导出及只读降级。
- `strings_oos_probe`：对修配师专长亲和 Logits 做平移 Softmax、温度缩放校准与自由能分布外工单拦截。
- `probe_workstation_guard`：拾音探头信号的稳健 MAD/IQR 突发毛刺检测；命中即隔离该探头及其所在工位，其余工位照常判定。
- `adaptive_noise_policy`：按“孤立爆音 vs 换季干燥渐进杂音潮”模式由系统裁定 `OFF/LIGHT/MEDIUM/HEAVY` 抑噪尺度，输出触发规则、阈值、输入指纹与 `basis_hash` 复查依据。
- `monitoring_verdict`：把杂音返修计数的停修（`STOP_REPAIR`）与放行（`RELEASE`）结论收口为可回读的 `VerdictRecord` / JSON 结论簿；对照与实验组全零零方差时落 `PENDING_REVIEW` 并保留原结论，绝不作为放行证据。
- `performance_bench`：高峰吞吐对基线 ≥1.30 倍、p99 尾时延与峰值 RSS 内存上限的标准库压测门禁。
- `fault_replay`：内置探头毛刺/爆音重抑/渐进潮/全零零方差故障场景重放与种子化 fuzz 不变量校验（CLI `fault-replay` / `fuzz`）。

## 运行命令

```bash
# 运行正交分流与杂音熔断演示
PYTHONPATH=src python3 -m violin_luthier_ab.cli demo
PYTHONPATH=src python3 -m violin_luthier_ab.cli degraded

# 增强监测入口：探头隔离 + 抑噪尺度裁定 + 停修/放行结论收口与回读
PYTHONPATH=src python3 -m violin_luthier_ab.cli run \
  --input sample_data/probe_glitch_workstations.json \
  --book /tmp/monitoring_verdict_book.json \
  --output /tmp/verdict.json
PYTHONPATH=src python3 -m violin_luthier_ab.cli verdicts --book /tmp/monitoring_verdict_book.json

# 全零零方差：保留上一轮停修结论待复核，输出 PENDING_REVIEW（非放行证据）
PYTHONPATH=src python3 -m violin_luthier_ab.cli run \
  --input sample_data/monitoring_zero_zero_pending.json

# 故障场景重放与对抗 fuzz
PYTHONPATH=src python3 -m violin_luthier_ab.cli fault-replay
PYTHONPATH=src python3 -m violin_luthier_ab.cli fault-replay --input sample_data/fault_replay_scenarios.json
PYTHONPATH=src python3 -m violin_luthier_ab.cli fuzz --seed 20261208 --cases 200

# 性能门禁：吞吐须高出基线三成，尾时延与峰值内存守住上限（退出码 0/1）
PYTHONPATH=src python3 -m violin_luthier_ab.cli bench --output /tmp/bench_report.json

# 运行全部单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 启动标准库 HTTP 服务（容器端口 8000，宿主机映射 20220:8000）
PYTHONPATH=src python3 -m violin_luthier_ab.server --host 0.0.0.0 --port 8000
```

新增 HTTP 入口：`POST /api/ab/monitor/verdict`（结论收口）、`GET /api/ab/verdicts`（结论回读）、`POST /api/ab/probe/guard`、`POST /api/ab/noise/policy`、`POST /api/ab/bench/run`。策略阈值见 `configs/monitoring_policy.json`。
