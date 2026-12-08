# CoT-Lang-Bench v5 Formal — 事前预注册实验契约（Pre-Registration）

> **契约状态**：`FROZEN_PRE_RUN`  
> **冻结时间**：`2026-12-08T12:46:17Z`（北京时间 `2026-12-08 20:46:17 +08:00`）  
> **预注册锁定 Git Commit**：`f1dade2`（建基于基准工程提交 `f43445b`）  
> **反 HARKing 铁律**：本文档定义的核心命题、Pilot-to-Formal 隔离规则、5 条事前假设（H1～H5）与证伪阈值在首次 Formal 24 题 API 调用前通过 SHA-256 锁定。正式实测无论证实或证伪任一假设，均须原样公开披露，严禁事后删题、重抽、改写口径或隐藏阴性子集。

---

## 一、Pilot-to-Formal 严格隔离（Zero Data Leakage）

1. **开发校准集（Pilot Dev，共 9 题，永久移出 Formal 评估）**：
   - 题号列表：`v5_audit_01`, `v5_audit_02`, `v5_audit_03`, `v5_code_01`, `v5_code_02`, `v5_code_03`, `v5_math_01`, `v5_math_02`, `v5_math_03`。
   - 用途边界：仅用于探索前沿区分度窗口（`30%～65%` EN Pass@1）、暴露 64K 截断机制、定稿 v5.1 多文档状态机审计范式、修补代码注释漂移误报（`v5_code_03`）及形成密度分组假设（`cjk_dense` vs `symbol_dense`）。
   - **硬隔离禁令**：9 道 Pilot 开发题**严禁**混入 Formal 24 题主检验分母，亦不得用任何 Pilot 题目凑数。
2. **未见正式评测集（Formal Unseen，共 24 题，3 赛道 × 8 题，2 密度组 × 12 题）**：
   - `math`（8 题，`v5_math_04`～`v5_math_11`）：纯符号代数/数论/组合/概率/博弈精确推理，全部归入 `symbol_dense`（8 题）；
   - `code`（8 题）：4 道高难算法编程（`v5_code_04`～`v5_code_07`，单文件双 Pass，`symbol_dense`）+ 4 道多文件中文工程语境 SWE 仓修复（`v5_code_08`～`v5_code_11`，5～6 文件跨模块联动缺陷，`cjk_dense`）；
   - `audit`（8 题，`v5_audit_04`～`v5_audit_11`）：4～5 份长中文文档（约 10,000～13,500 汉字）跨事件状态机/瀑布流/穿透合规审计，全部归入 `cjk_dense`（8 题）。
   - **`cjk_dense`（K = 12）**：`v5_audit_04`, `v5_audit_05`, `v5_audit_06`, `v5_audit_07`, `v5_audit_08`, `v5_audit_09`, `v5_audit_10`, `v5_audit_11`, `v5_code_08`, `v5_code_09`, `v5_code_10`, `v5_code_11`
   - **`symbol_dense`（K = 12）**：`v5_code_04`, `v5_code_05`, `v5_code_06`, `v5_code_07`, `v5_math_04`, `v5_math_05`, `v5_math_06`, `v5_math_07`, `v5_math_08`, `v5_math_09`, `v5_math_10`, `v5_math_11`
   - **自动化隔离校验状态**：已验证：Pilot `9` 题与 Formal `24` 题交集为空（overlap=`0`），赛道分布 `{'audit': 8, 'code': 8, 'math': 8}`，密度分组 `{'cjk_dense': 12, 'symbol_dense': 12}`。

---

## 二、单因子对称协议与预算护栏

1. **提示词协议（`prompts/prompts_v5.json`，Protocol `v2.2`，精确 64 行）**：
   - `V5_EN_Protocol` ↔ `V5_ZH_Protocol`（DeepSeek 配对，无 `user_suffix`）；
   - `V5_EN_Protocol_MM` ↔ `V5_ZH_Protocol_MM`（MiniMax 配对，复用字节级一致的 64 行系统提示词 + 逐句等义 Turn-0 `user_suffix`）；
   - 唯一自变量为内部思考语言（EN vs ZH），两臂均保留代码标识符/数学符号/专名原文，均锁定最终输出语言为地道中文，并在每次运行前由 `verify_symmetry()` 强校验。
2. **受测模型与推理预算**：
   - `deepseek-flash-high`：OpenAI SSE，`effort="high"`，`max_tokens=65536`（硬上限 `65536`），全迹白盒 `logprobs=True, top_logprobs=5`；
   - `minimax-m4-high`：Anthropic SSE，`effort="high"`，`max_tokens=65536`（硬上限 `65536`），系统块与用户块双 `cache_control`；
   - **硬禁令**：代码级永久封禁 `deepseek-v4-pro` 及任何 DeepSeek Pro 系列模型。
3. **确定性判分与漂移清洗**：
   - 所有 24 道 Formal 题 100% 确定性自动判分（`benchmarks/grader_v5.py` + `benchmarks/_sandbox.py` `python -I` 隔离进程，运行时永不导入 `ref_solutions_*`）；
   - `runner/run_v5.py::compute_text_telemetry()` 在判定 `early_drift_pos` / `zh_to_en_drift` 前剥离围栏代码块与 Python `#` 注释（同时保持 `cot_zh_raw` 原样不变），根除纯中文思考中因英文代码注释导致的漂移误报。

---

## 三、事前预注册假设（H1～H5）与证伪阈值

### 3.1 联合主终点（Co-Primary Endpoint：「质量 × 思考量」帕累托前沿）
- **终点 A（质量非劣效）**：非截断子集 `ZH - EN` 的 Task-Level Cluster Bootstrap 95% CI 下界满足：主非劣效边界得分 $\ge -0.30$ 分且 Pass@1 $\ge -3.0\text{ pp}$（严苛参考线同步报告 `-0.10` 分与 `-1.0pp`）。
- **终点 B（同质量净压缩）**：非截断全集 Task-Level 思考 Token 相对降幅 $\le -15\%$（双尾 $p < 0.05$），且同质题对（Both-Passed 或非截断 $|\Delta\text{score}| \le 0.10$）净省思考 Token $\le -10\%$（双尾 $p < 0.05$）。

### 3.2 五条事前可证伪假设（H1～H5）

| 假设编号 | 核心命题 | 支持成立标准 | **明确证伪阈值（命中即公开判伪）** |
| :--- | :--- | :--- | :--- |
| **H1：白盒降熵效应**（DeepSeek-Flash-High） | 单因子对称协议下，中文内部思考是否在全迹及首十分位（`d0`）稳定降低每 token Top-5 香农熵？ | 非截断 Task-Level $\Delta H = H_{\text{ZH}} - H_{\text{EN}} \le -0.10\text{ bits}$ 且置换双尾 $p < 0.05$（全量 ITT 同方向成立，同步报告 `d0` 熵差） | 非截断 $|\Delta H| < 0.05\text{ bits}$，或 $p \ge 0.05$，或方向反转（$\Delta H > 0$） |
| **H2：思考量压缩（中位数 + Task-Level 符号置换）**（双模型） | 中文内部思考能否在不牺牲输出质量的前提下，显著压缩思考 Token（同步报告中位差值 `median_diff`、均值差值、UTF-8 字节与耗时）？ | 非截断全集相对变化 $\le -15\%$、中位差值 $< 0$、Task-Level 符号翻转置换双尾 $p < 0.05$ 且 Cluster 95% CI 上界 $< 0$；同质题对净省 $\le -10\%$（$p < 0.05$） | 非截断全集降幅不足 `5%`（$> -5\%$），或置换 $p \ge 0.05$，或任一模型中文显著更费（$> +5\%$ 且 $p < 0.05$） |
| **H3：质量非劣效与 64K 截断救援**（双模型） | 中文思考能否守住质量非劣效，并在 64K 上限下降低或救援英文基线遭遇的 64K 截断失败？ | 非截断得分 95% CI 下界 $\ge -0.30$ 分且 Pass@1 下界 $\ge -3.0\text{ pp}$；且全量 ITT 中中文 64K 截断率 $\le$ 英文截断率（同步披露“EN 截断而 ZH 成功完成”的救援题数） | 非截断或全量 ITT 得分 95% CI 上界 $< -0.30$ 分（$p < 0.05$），或 Pass@1 显著劣效 $\ge 5.0\text{ pp}$（$p < 0.05$），或中文 64K 截断率显著高于英文（高 $\ge 10\text{ pp}$） |
| **H4：密度分组交互（`cjk_dense` K=12 vs `symbol_dense` K=12）与 ITT 冲突税** | `cjk_dense`（12 题）相比 `symbol_dense`（12 题）是否呈现更高的纯中文合规率、更低的 Token-0/早漂英比例、更强的净压缩与帕累托 Q1 占比？并定量拆分漂移轨迹的 ITT 冲突税。 | 在 `cjk_dense`（$K=12$，精确 $2^{12}=4,096$ 置换）上纯中文合规率高于 `symbol_dense`（$K=12$）至少 `+15pp` 且净压缩更深/Q1 题数更多；同时在 As-Treated 拆分中明确量化 Token-0/早漂 EN 轨迹相对纯中文轨迹的耗时/长度/得分差异 | 两组纯中文合规率与净压缩无方向性分化（差值 $< 5\text{ pp}$ 且趋势反转），或 `cjk_dense` 组反现更高漂英率与更差帕累托表现 |
| **H5：零幸存者偏差与 ITT + As-Treated 双口径强制披露** | 防止截断重抽、伪重复与漂英轨迹污染结论的硬方法学约束。 | 所有 `ok=True`（含 64K 截断、空答、0 分、漂移）及 `terminal=True` 轨迹永久锁定入分母；`analysis/stats_v5.py` 必须同时输出报表 1～6（全量 ITT、非截断 Only、Per-Protocol 及 As-Treated 纯中文 vs Token-0/早漂 EN） | 任何删行重抽、隐瞒截断/漂移分母或仅报单一口径均视为违反预注册契约 |

---

## 四、统计主口径与强制 6 组透明报表

1. **Task-Level 聚类独立单元**：所有主推论先按独立 `task_id` 聚合，彻底杜绝同题多 `rep` 伪重复。
2. **配对符号翻转置换检验（双尾 $\alpha = 0.05$）**：
   - 当 $K \le 14$（如单赛道 $K=8$、单密度分组 `cjk_dense`/`symbol_dense` $K=12$）：执行**精确 $2^K$ 穷举符号翻转置换**（$K=12$ 时精确枚举 `4,096` 种组合，零蒙特卡洛误差）；
   - 当 $K > 14$（如 Formal 总集 $K=24$）：执行 `10,000` 次配对符号翻转置换（固定种子 `SEED = 20261207`）；
   - 同步运行 `10,000` 次 Task-Level Cluster Bootstrap 计算 95% 置信区间，并同时报告均值差（`diff_mean`）与中位差（`median_diff`）。
3. **6 组强制透明报表（`analysis/stats_v5.py` 一键输出 JSON + Markdown）**：
   - 报表 1：ITT vs As-Treated 并列总表；
   - 报表 2：全量 ITT vs 严格非截断子集分赛道对照（附截断不对称警示）；
   - 报表 3：Task-Level 聚类主检验 + 联合主终点（非劣效 + 同质题对净压缩）；
   - 报表 4：单因子语言效应（ITT / Per-Protocol / As-Treated）vs 同组自然分叉敏感性检查；
   - 报表 5：「质量 × 思考量」帕累托四象限逐题诊断表（Q1～Q4）与坐标 JSON；
   - 报表 6：预注册密度分组（`cjk_dense` vs `symbol_dense`）与纯中文/Token-0/早漂 EN 合规分叉分析（含精确 $2^{12}$ 置换 p 值与分密度组 Q1～Q4 统计）。

---

## 五、Formal 冻结资产 SHA-256 锁定清单（Pre-Run Freeze Manifest）

| 锁定资产路径 | 用途 | 字节数 | SHA-256（大写 64 位） |
| :--- | :--- | -: | :--- |
| `prompts/prompts_v5.json` | 64 行 v2.2 严格单因子对称 4 条件提示词套件 | 38,785 | `E7CE9F6BEDF9356C8C3B3421A4B192835E3A56D5A0042A7481DBDFD57A32F7FE` |
| `benchmarks/tasks_v5_formal.json` | 24 道零泄题未见正式基准题库（math/code/audit 各 8 题，cjk_dense/symbol_dense 各 12 题） | 567,332 | `043BF0D6BAA1B8111A69856BDE05FFA297E9BC0285C271804D70579C0AAA464A` |
| `benchmarks/_sandbox.py` | python -I 预绑定 fd+nonce 单文件/多文件隔离沙箱 | 31,889 | `C28BE448167C090B1038D3EA0C0092AB448AE7F2DD986AB2010252FB2E808CE0` |
| `benchmarks/grader_v5.py` | 确定性自动判分入口（动态加载 Pilot/Formal 套件，运行时永不导入参考解） | 26,118 | `89689100A32507CDFA39CE9FB712699BCECDA0D7582B7403C098AC9F2A893BD0` |
| `benchmarks/formal/_suite_math_a.py` | Formal Math Shard A（v5_math_04～07，symbol_dense）确定性判分套件 | 8,300 | `C9E196ABE111E2332FE63F1231073693E6FD5A257D2F3F677FBFFF5F3F87D045` |
| `benchmarks/formal/_suite_math_b.py` | Formal Math Shard B（v5_math_08～11，symbol_dense）确定性判分套件 | 8,109 | `B805BF86514520AAD556D77D7E79B13F60EFD76F8486035E9EA0DEBF7B8F39CB` |
| `benchmarks/formal/_suite_code_a.py` | Formal Code Shard A（v5_code_04～07，symbol_dense，单文件双 Pass 算法）判分套件 | 92,068 | `19C832DC7D8328E582CE7B8BAAC21297DB5D7AF62CECB2B3544234FF89F7ADD1` |
| `benchmarks/formal/_suite_code_b.py` | Formal Code Shard B（v5_code_08～11，cjk_dense，多文件 SWE 仓修复）判分套件 | 360,813 | `AA076FB6056CBB50C75902304F6B407799B2DC88A2F0F3AEA347CD356F25964E` |
| `benchmarks/formal/_suite_audit_a.py` | Formal Audit Shard A（v5_audit_04～07，cjk_dense，多文档状态机审计）判分套件 | 14,104 | `ADB09175C64F9CB98F785FB13D5F365AFE30D783C48AA5BDD0A62B6475E08B1C` |
| `benchmarks/formal/_suite_audit_b.py` | Formal Audit Shard B（v5_audit_08～11，cjk_dense，多文档合规审计）判分套件 | 13,988 | `B434B14E169A98C14B62A28B842AD24305DC46ACD4F107608FA756A5FD7F7AD7` |
| `runner/run_v5.py` | SSE 流式评测引擎、白盒 logprobs、代码注释防误报漂移清洗与零幸存者续跑 | 87,073 | `EF5FC5241F30EA7ED0D71F0AAA7005911E58061B16B4C9A552A7A20EDBA5CF17` |
| `analysis/stats_v5.py` | Task-Level 聚类精确置换、帕累托四象限与报表 1～6 统计引擎 | 94,790 | `1C5F79037D521DB96B13C86B9E06A8AB20C369DF09C5168B7C48CC820E92D8FA` |

### 公开仓库冻结资产校验命令（PowerShell，零改动的 10/12 项核心资产与上表 SHA-256 逐字节一致）
```powershell
Get-FileHash `
  "prompts/prompts_v5.json", `
  "benchmarks/v5/tasks_v5_formal.json", `
  "benchmarks/v5/_sandbox.py", `
  "benchmarks/v5/grader_v5.py", `
  "benchmarks/v5/formal/_suite_math_a.py", `
  "benchmarks/v5/formal/_suite_math_b.py", `
  "benchmarks/v5/formal/_suite_code_a.py", `
  "benchmarks/v5/formal/_suite_code_b.py", `
  "benchmarks/v5/formal/_suite_audit_a.py", `
  "benchmarks/v5/formal/_suite_audit_b.py" `
  -Algorithm SHA256 | Format-Table -AutoSize
```

> **公开发布脱敏与目录映射说明（Public Release Note）**：
> 1. 上表完整保留事前独立预注册提交 `f1dade2`（建基于 `f43445b`，冻结于全部 96 场正式 API 调用之前）记录的原始 12 项资产字节数与 SHA-256 哈希；96 场正式实测完成后在原实验仓执行二次校验，**12/12 零篡改匹配**。
> 2. 打包至本公开总仓库时，原独立实验仓的 `benchmarks/` 与 `data/` 目录映射至 `benchmarks/v5/` 与 `data/v5/`：其中 **`prompts/prompts_v5.json`、`benchmarks/v5/tasks_v5_formal.json`、`benchmarks/v5/_sandbox.py`、`benchmarks/v5/grader_v5.py` 及全部 6 份 `benchmarks/v5/formal/_suite_*.py` 共 10/12 项资产逐字节原样发布，SHA-256 与上表 100% 一致**。
> 3. 仅对 `runner/run_v5.py` 与 `analysis/stats_v5.py` 做了最小化公开路径脱敏（`runner/run_v5.py` 移除本机绝对路径与本地凭据回退导入，改用同级 `runner/run_bench_v3.py` 与标准 `DEEPSEEK_API_KEY` / `MINIMAX_API_KEY` 环境变量并将默认目录指向 `benchmarks/v5/`、`data/v5/`；`analysis/stats_v5.py` 将默认 `DEFAULT_FORMAL_TASKS_PATH` 指向 `benchmarks/v5/tasks_v5_formal.json`），零改动任何对称校验、判分逻辑、遥测提取或统计检验算法。
> 4. `data/v5/formal_v5_{deepseek,minimax}_64k_runs.jsonl` 沿用本仓库轻量化策略，仅将超大 `thinking` / `final_answer` 原始正文置空为 `""`，100% 保留全部得分、通过状态、Token/字节账本（含 `thinking_utf8_bytes`）、耗时、漂移遥测、白盒 `logprobs` 摘要与十分位轨迹及 `grade_details`，确保离线运行 `python analysis/stats_v5.py` 可逐项 100% 复现公开报表 1～6 全部数值。

