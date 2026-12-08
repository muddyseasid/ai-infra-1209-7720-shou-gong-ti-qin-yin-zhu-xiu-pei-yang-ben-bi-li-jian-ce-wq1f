# 手工提琴音柱修配师推荐正交分流与杂音返修熔断引擎 规格契约

## 1. 修配工单与声学特征契约

每张修配工单由 `luthier_req_router` 提取 4 维声学与工艺数值特征：

1. `wood_age_yrs`: 琴体木料自然风干年数（`> 0`）
2. `top_plate_arch_mm`: 面板弧高（`[8.0, 26.0]` 毫米）
3. `humidity_pct`: 送修环境相对湿度（`[15.0, 90.0]` 百分比）
4. `string_tension_kg`: 四弦总张力（`[12.0, 38.0]` 千克）

常见诊断与状态码：`OK`、`INVALID_TICKET_PARAM`、`OOD_TICKET_REJECTED`、`MUTEX_ARBITRATED`、`OVERLAPPING_EFFECTIVE_WINDOW`、`EMPTY_BUCKET_GUARD`、`ZERO_VARIANCE_TIE`、`BREAKER_TRIPPED`、`BREAKER_CLEAR`、`STALE_CONFIG_HASH`、`STALE_REGISTRY_REVISION`、`STORE_READONLY_FALLBACK`。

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
