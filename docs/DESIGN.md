# 手工提琴音柱修配师推荐正交分流与杂音返修熔断引擎 设计文档

## 1. 项目定位与核心目标
- 应用领域：AI/ML - 搜索与推荐
- 工程定位：面向手工提琴工作室修配派单场景的纯标准库 A/B 实验分流与安全熔断子系统，集成分流校验、正交/互斥实验矩阵、SRM 与杂音返修 Welford 监控、自动熔断回切、uplift 统计评估及 OOD 异常工单拦截。
- 目标场景：工作室接单员在多套修配师推荐算法并行灰度测试期间，按确定性哈希将音柱修配与杂音治理工单分流至正交或互斥实验层，并在十四日杂音返修率飙升或流量比例失配时自动熔断回切。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `luthier_req_router` | 解析修配工单、校验琴板弧高与湿度张力参数并生成分流键 | `POST /api/ab/route` / `cli.py dispatch-ticket` | `src/violin_luthier_ab/luthier_req_router/service.py` | `tests/test_luthier_req_router.py` |
| `soundpost_ortho_matrix` | 确定性盐值分桶、互斥优先级仲裁与时间窗冲突标记 | `POST /api/ab/route` / `pipeline.py` | `src/violin_luthier_ab/soundpost_ortho_matrix/service.py` | `tests/test_soundpost_ortho_matrix.py` |
| `tone_srm_monitor` | Pearson 卡方 SRM 检验与 Welford 杂音返修均值方差监控 | `POST /api/ab/monitor/srm` / `pipeline.py` | `src/violin_luthier_ab/tone_srm_monitor/service.py` | `tests/test_tone_srm_monitor.py` |
| `buzz_rework_breaker` | 多规则优先级熔断裁决、自动触发回切与空桶防护 | `POST /api/ab/breaker/evaluate` / `cli.py check-breaker` | `src/violin_luthier_ab/buzz_rework_breaker/service.py` | `tests/test_buzz_rework_breaker.py` |
| `strings_uplift_eval` | 计算实验组返修率降幅、Welch t 检验与空组/零方差保护 | `POST /api/ab/uplift` / `cli.py eval-uplift` | `src/violin_luthier_ab/strings_uplift_eval/service.py` | `tests/test_strings_uplift_eval.py` |
| `violin_exp_registry` | SQLite WAL 乐观锁发版、时间窗重叠标记与 `config_hash` 广播 | `POST /api/ab/registry/publish` / `cli.py publish-exp` | `src/violin_luthier_ab/violin_exp_registry/service.py` | `tests/test_violin_exp_registry.py` |
| `luthier_ab_ledger` | 核验 `config_hash` 后持久化分流与熔断凭证，支持原子导出与退化 | `GET /api/ab/ledger` / `cli.py dump-ledger` | `src/violin_luthier_ab/luthier_ab_ledger/service.py` | `tests/test_luthier_ab_ledger.py` |
| `strings_oos_probe` | 平移 Softmax/LogSumExp 亲和打分、温度校准与 OOD 工单拒判 | `POST /api/ab/oos-probe` / `pipeline.py` | `src/violin_luthier_ab/strings_oos_probe/service.py` | `tests/test_strings_oos_probe.py` |
| `probe_workstation_guard` | 拾音探头稳健毛刺检测、探头与工位隔离、其他工位照常判定 | `POST /api/ab/probe/guard` / `cli.py run` | `src/violin_luthier_ab/probe_workstation_guard/service.py` | `tests/test_probe_workstation_guard.py` |
| `adaptive_noise_policy` | 爆音/渐进杂音潮模式分类、系统裁定抑噪尺度与 `basis_hash` 复查依据 | `POST /api/ab/noise/policy` / `cli.py run` | `src/violin_luthier_ab/adaptive_noise_policy/service.py` | `tests/test_adaptive_noise_policy.py` |
| `monitoring_verdict` | 停修/放行/待复核结论收口、全零零方差保留原结论、JSON 结论簿可回读 | `POST /api/ab/monitor/verdict` / `GET /api/ab/verdicts` / `cli.py run`·`verdicts` | `src/violin_luthier_ab/monitoring_verdict/service.py` | `tests/test_monitoring_verdict.py` |
| `performance_bench` | 吞吐 ≥1.3× 基线、p99 尾时延与峰值内存门禁 | `cli.py bench` / `POST /api/ab/bench/run` | `src/violin_luthier_ab/performance_bench/service.py` | `tests/test_performance_bench.py` |
| `fault_replay` | 内置故障场景重放与种子化 fuzz 不变量校验 | `cli.py fault-replay` / `cli.py fuzz` | `src/violin_luthier_ab/fault_replay.py` | `tests/test_fault_replay.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 同一互斥域或熔断触发器命中多条规则 | 按代码或输入排列顺序覆盖导致结果随顺序漂移 | 统一按显式优先级排序并输出完整冲突记录，打乱顺序结果不变 | `src/violin_luthier_ab/soundpost_ortho_matrix/service.py` | `tests/test_soundpost_ortho_matrix.py::TestSoundpostOrthoMatrix::test_mutex_arbitration_order_independent` |
| 实验层生效时间窗重叠 | 同域两版同时生效造成分流漂移 | 注册与分流阶段检测区间交集并打上重叠冲突标记 | `src/violin_luthier_ab/violin_exp_registry/service.py` | `tests/test_violin_exp_registry.py::TestViolinExpRegistry::test_overlapping_layer_windows_flagged` |
| 并发修订实验配置或熔断回切 | 过期修订提交覆盖最新熔断回切状态 | 事务内校验 `expected_revision == current_revision` 乐观锁 | `src/violin_luthier_ab/luthier_store.py` | `tests/test_violin_exp_registry.py::TestViolinExpRegistry::test_optimistic_lock_rejects_stale_revision` |
| 修配师亲和 Logits 出现 ±500 极端值 | 直接指数计算溢出得 `inf` 或 `NaN` | 先减去最大值平移计算 LogSumExp 与 Softmax 概率 | `src/violin_luthier_ab/strings_oos_probe/service.py` | `tests/test_strings_oos_probe.py::TestStringsOosProbe::test_shifted_softmax_and_logsumexp_extreme_logits` |
| 杂音返修指标存在大偏置或恒定零方差序列 | 平方均值差减出现负数 `NaN` 或零方差除零 | 单趟 Welford 在线归约并将 `eps` 置于 `sqrt(var + eps)` 内 | `src/violin_luthier_ab/tone_srm_monitor/service.py` | `tests/test_tone_srm_monitor.py::TestToneSrmMonitor::test_welford_large_offset_and_constant_series` |
| 空实验桶、零方差平局或极度失衡样本 | SRM 卡方或 Welch 检验出现 `0/0` 崩溃 | 空桶与零方差分支直接返回明确状态码且不触发除零 | `src/violin_luthier_ab/strings_uplift_eval/service.py` | `tests/test_strings_uplift_eval.py::TestStringsUpliftEval::test_empty_arm_and_zero_variance_safe_status` |
| 分布外乐器工单误入推荐校准通道 | 碳纤维大提琴等异常工单获得虚假高置信分流 | 温度缩放降低 ECE 并结合自由能与中心距离拒判 OOD 工单 | `src/violin_luthier_ab/strings_oos_probe/service.py` | `tests/test_strings_oos_probe.py::TestStringsOosProbe::test_temperature_calibration_and_ood_rejection` |
| 换版或熔断回切后下游仍复用旧分流配置 | 熔断已生效但分流缓存与台账仍写入旧版本结果 | 注册库变更更新 `config_hash` 并清除旧缓存，下游强校验哈希一致性 | `src/violin_luthier_ab/luthier_ab_ledger/service.py` | `tests/test_end_to_end.py::TestEndToEndViolinLuthierAb::test_breaker_trip_invalidates_matrix_and_ledger` |
| 对照与实验组全零且零方差却被当成“无杂音=放行” | 退化统计给出虚假放行证据，覆盖上一轮停修结论 | 全零零方差固定落 `PENDING_REVIEW`，`release_evidence=false`，经载荷/结论簿/SQLite 解析并保留 `preserved_disposition` 原结论 | `src/violin_luthier_ab/monitoring_verdict/service.py` | `tests/test_monitoring_verdict.py::TestVerdictAdjudicationRules::test_all_zero_zero_variance_is_pending_and_never_release` |
| 单个拾音探头突发毛刺污染整线计数 | 故障探头把毛刺送入聚合统计，导致误停或错误抑噪 | 稳健 MAD/IQR 瞬态检测命中后隔离该探头及其工位，该工位退出裁决；其他工位独立照常判定 | `src/violin_luthier_ab/probe_workstation_guard/service.py` | `tests/test_probe_workstation_guard.py::TestProbeFleetIsolation::test_glitched_probe_and_whole_workstation_isolated_others_active` |
| 重手抑噪压住爆音误停，却抹平换季干燥的渐进杂音潮 | 单一固定抑噪尺度在“爆音”与“渐进潮”间顾此失彼 | 模式分类（Theil–Sen 趋势 + 半段中位数 + 瞬态毛刺）由系统裁定 OFF/LIGHT/MEDIUM/HEAVY；爆音重抑、渐进轻保趋势，全部规则与 `basis_hash` 留档 | `src/violin_luthier_ab/adaptive_noise_policy/service.py` | `tests/test_adaptive_noise_policy.py::TestScaleAdjudicationAndSuppression` |
| 结论只打印在终端、事后无法回读复查 | 停修/放行结论无持久凭证，无法审计与跨周期保留 | `VerdictRecord` 原子写入 JSON 结论簿并镜像 SQLite，支持 `verdicts` CLI、`GET /api/ab/verdicts` 与 ledger 导出包回读 | `src/violin_luthier_ab/monitoring_verdict/service.py` | `tests/test_monitoring_verdict.py::TestVerdictBookReadback` |
| 高峰吞吐退化或尾时延/内存失控 | 增强监测链路引入过多统计与序列化开销 | `bench` 以同单位对比新热路径与既有入口，强制吞吐比 ≥1.30、p99 ≤100ms、RSS ≤256MiB，失败退出码 1 | `src/violin_luthier_ab/performance_bench/service.py` | `tests/test_performance_bench.py::TestPerformanceBench::test_default_gates_pass_with_margins` |

## 4. 核心一致性与工程不变式
- **确定性分桶与顺序无关仲裁**：相同工单实体键与层盐值在任意运行环境产生完全一致的实验桶归属；多条互斥规则或熔断规则同时命中时，仲裁结果与输入规则排列顺序无关。
- **修订号单调与状态传播**：`violin_exp_registry` 每次发版或熔断回切均递增修订号并重算 `config_hash`，联动使 `soundpost_ortho_matrix`、`buzz_rework_breaker` 与 `luthier_ab_ledger` 中的旧指纹状态失效。

## 5. 当前范围与运行边界
- 纯 Python 3.11 标准库离线运行，无外部数据库、缓存或网络服务依赖。
- 已知非目标范围：不包含实时音频 FFT 频谱采集硬件接口，不包含跨工作室多主复制协议。
