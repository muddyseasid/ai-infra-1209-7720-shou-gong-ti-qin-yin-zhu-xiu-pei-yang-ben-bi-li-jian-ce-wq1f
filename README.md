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

## 运行命令

```bash
# 运行正交分流与杂音熔断演示
PYTHONPATH=src python3 -m violin_luthier_ab.cli demo
PYTHONPATH=src python3 -m violin_luthier_ab.cli degraded

# 运行全部单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 启动标准库 HTTP 服务（容器端口 8000，宿主机映射 20220:8000）
PYTHONPATH=src python3 -m violin_luthier_ab.server --host 0.0.0.0 --port 8000
```
