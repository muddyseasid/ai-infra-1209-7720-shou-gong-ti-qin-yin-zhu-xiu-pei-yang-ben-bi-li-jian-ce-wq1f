# 手工提琴音柱修配师推荐正交分流与杂音返修熔断引擎 规格契约

## 1. 修配工单与声学特征契约

每张修配工单由 `luthier_req_router` 提取 4 维声学与工艺数值特征：

1. `wood_age_yrs`: 琴体木料自然风干年数（`> 0`）
2. `top_plate_arch_mm`: 面板弧高（`[8.0, 26.0]` 毫米）
3. `humidity_pct`: 送修环境相对湿度（`[15.0, 90.0]` 百分比）
4. `string_tension_kg`: 四弦总张力（`[12.0, 38.0]` 千克）

常见诊断与状态码：`OK`、`INVALID_TICKET_PARAM`、`OOD_TICKET_REJECTED`、`MUTEX_ARBITRATED`、`OVERLAPPING_EFFECTIVE_WINDOW`、`EMPTY_BUCKET_GUARD`、`ZERO_VARIANCE_TIE`、`BREAKER_TRIPPED`、`BREAKER_CLEAR`、`STALE_CONFIG_HASH`、`STALE_REGISTRY_REVISION`、`STORE_READONLY_FALLBACK`、`PROBE_GLITCH_ISOLATION`、`WORKSTATION_ISOLATED`、`ZERO_ZERO_VARIANCE_HOLD`、`PENDING_REVIEW`、`STOP_REPAIR`、`RELEASE`、`NO_PROBE_TELEMETRY`。

## 2. 核心数学与统计规格

### 2.1 确定性 SHA-256 盐值分桶
对实验层盐值 $s$ 与工单分流键 $u$：
$$b = \text{int}(\text{SHA256}(\text{utf8}(s + ":" + u))[:12], 16) \bmod 10000$$
各实验桶权重按累计区间 $[L_i, U_i)$ 划分且总和归一至 $10000$。

### 2.2 Pearson 卡方 SRM 检验
给定观测计数 $\{O_i\}$ 与期望占比 $\{p_i\}$，总样本 $N = \sum O_i$，期望计数 $E_i = N \cdot p_i$。若任一期望或观测集合为空或 $N = 0$，返回 `EMPTY_BUCKET_GUARD`；否则：
$$\chi^2 = \sum_{i: E_i > 0} \frac{(O_i - E_i)^2}{E_i}$$
当 $\chi^2 > \chi^2_{\text{crit}}$ 时判定样本比例失配。

### 2.3 Welford 单趟杂音返修统计
$$\mu_k = \mu_{k-1} + \frac{x_k - \mu_{k-1}}{k}, \quad M_{2,k} = M_{2,k-1} + (x_k - \mu_{k-1})(x_k - \mu_k)$$
标准差与 z 分数将 $\varepsilon = 10^{-8}$ 置于根号内：
$$\sigma = \sqrt{\max(0, M_{2,n}/n) + \varepsilon}, \quad z = \frac{\bar{x}_{\text{treat}} - \mu_{\text{ctrl}}}{\sigma}$$

### 2.4 平移 LogSumExp、温度校准与 OOD 拒判
对亲和 Logits $z$ 与温度 $T > 0$，令 $m = \max_j (z_j / T)$：
$$\text{LSE}_T(z) = m + \log \sum_j \exp(z_j / T - m), \quad E(x) = -T \cdot \text{LSE}_T(z)$$
当 $E(x) > \tau_{\text{ood}}$ 或相对所有修配师质心最小平方距离超出 `max_acoustic_distance_sq` 时触发 `OOD_TICKET_REJECTED`。

### 2.5 规则优先级仲裁与版本传播
所有互斥层或熔断触发器均赋予显式整数优先级，仲裁时按 `(-priority, rule_id)` 全序比较，严格消除输入顺序依赖。注册表更新或熔断回切后递增 `revision` 并重算 16 位十六进制 `config_hash`，失效分流矩阵、熔断检查缓存与账本写入。

## 3. 监测结论收口、探头隔离、自适应抑噪与性能门禁契约

### 3.1 停修/放行结论的可回读结果
增强监测入口 `violin_luthier_ab.cli run`（HTTP `POST /api/ab/monitor/verdict`）对每个监测批次产出一条 `VerdictRecord`，处置枚举为：

- `STOP_REPAIR`（停修）：清洗后遥测经优先级仲裁命中熔断规则，或任一在判工位停修；同时由管线以活动 `config_hash` 执行一次注册表熔断回切并记录 `registry_commit`。
- `RELEASE`（放行）：样本充足、`BREAKER_CLEAR` 且存在有效统计证据；记录 `release_evidence=true`。
- `PENDING_REVIEW`（待复核）：证据退化或数据不可信。该记录永远 `release_evidence=false`，并在 `preserved_disposition` 中保留上一轮结论（来自载荷 `prior_conclusion`、JSON 结论簿最新记录或 SQLite `monitoring_verdict_records`，最后回退到当前层 `tripped` 状态）。

记录以原子 JSON 写入结论簿（结构 `{schema_version, book_id, created_at, updated_at, summary, records[]}`，`VerdictBook.read()` / `cli verdicts --book` / `GET /api/ab/verdicts` 可回读），并镜像到 SQLite 表 `monitoring_verdict_records` 与 `dump-ledger` 导出包的 `monitoring_verdicts` 键。

### 3.2 全零零方差不得作为放行证据
当对照组与实验组序列均非空且每个值严格为 `0.0`（`compute_welch_uplift` 落 `ZERO_VARIANCE_TIE` 且双均值为 0）时，裁决规则固定为 `ZERO_ZERO_VARIANCE_HOLD` → `PENDING_REVIEW`，保留原结论待人工复核；空臂（`EMPTY_ARM_GUARD`）、空桶与样本不足同理进入待复核。即使该周期熔断为 `BREAKER_CLEAR`，也不得产出 `RELEASE`。若同一周期另有独立的强安全信号（如 SRM 失衡命中），停修优先。

### 3.3 拾音探头突发毛刺与工位隔离
探头信号为有限数值序列。检测器以中位数与稳健尺度 `s = max(1.4826·MAD, 0.7413·IQR, 1e-12·max(1,|median|))` 计算稳健 z：

$$z_i = \frac{0.6745\,|x_i-\mathrm{med}|}{s}$$

当 `z_i >= glitch_robust_z`（默认 6）、绝对偏差 `>= glitch_min_abs_deviation`（默认 0.10）且满足瞬态回返条件（邻点跨度不超过 `transience_return_ratio·dev`，斜坡不计为毛刺）时命中。任一探头命中即：

1. 隔离该探头（`isolated_probe_ids`）；
2. 隔离其所在工位（`isolated_workstation_ids`，工位全部探头随工位隔离，该工位遥测不进入熔断/ uplift 裁决）；
3. 其余工位状态保持 `WORKSTATION_ACTIVE` 并照常完成统计与结论判定；
4. 全部工位被隔离或无有效遥测时，全队结论为 `PENDING_REVIEW`（`ALL_WORKSTATIONS_ISOLATED`）。

载荷支持 `probe_telemetry.probes[]`、顶层 `probes[]` 与 `workstations[].probes[]`（及工位块自带信号）三种形状。

### 3.4 系统裁定抑噪尺度与复查依据
抑噪尺度不由调用方硬编码，而由 `adaptive_noise_suppression` 依据模式分类确定性裁定：

| 检出模式 | 裁定尺度 | 规则 ID | 处理 |
|---|---|---|---|
| 仅孤立爆音/毛刺（`BURST_DOMINANT`） | `HEAVY` | `NOISE_SCALE_BURST_HEAVY` | 稳健截尾 `clip_z=4` + 5 点居中滑动平均 |
| 仅换季干燥渐进潮（`GRADUAL_TIDE`） | `LIGHT` | `NOISE_SCALE_GRADUAL_TIDE_LIGHT` | 3 点居中平滑、不截尾，保留趋势 |
| 爆音与渐进潮并存（`MIXED`） | `MEDIUM` | `NOISE_SCALE_MIXED_TREND_PRESERVING` | `clip_z=6` + 5 点平滑 |
| 平稳/样本不足（`STABLE`/`INSUFFICIENT_SAMPLES`） | `OFF` | `NOISE_SCALE_QUIET_OFF` | 不抑噪 |

渐进潮判定使用抗毛刺的 Theil–Sen 成对斜率与半段中位数比（阈值见 `configs/monitoring_policy.json`），保证单点爆音不会掩盖渐进杂音潮。每个裁定输出 `basis[]`（规则、指标、观测值、阈值、中文说明）、输入序列 SHA-256 指纹 `input_fingerprint` 与规范证据哈希 `basis_hash`（16 位十六进制），随结论记录留档复查。抑噪后均值用于返修率速率规则；z 规则沿用原始序列方差尺度的合并标准误，避免平滑压缩方差制造假显著。

### 3.5 性能门禁
`performance_bench.run_benchmark`（CLI `bench`，HTTP `POST /api/ab/bench/run`）以同一“单监测记录”单位对比新结论热路径（`evaluate_monitoring_fleet` 纯函数）与既有 SQLite 记账监测入口，门禁为：

- `throughput_ratio = peak_ops_per_sec / baseline_ops_per_sec >= 1.30`（高峰吞吐高出基线三成）；
- 峰值路径 p99 尾时延 `<= max_tail_latency_p99_ms`（默认 100 ms）；
- 进程峰值 RSS `<= max_peak_memory_mb`（默认 256 MiB），另报 tracemalloc 分配峰值；
- 可选参考基线预算 `baseline_reference_ops_per_sec` 同样按 1.30 倍校验。

压测期间不对计时循环启用 `tracemalloc`（其插桩会显著拖慢热路径）；任一检查失败时报告 `passed=false`，CLI 以退出码 1 结束。`fuzz` 命令使用固定种子（默认 20261208）生成确定性工位/探头载荷并校验不变量（零零零方差必待复核、毛刺工位必隔离、其他工位必受判、结论必可 JSON 回读、同种子可复现）。
