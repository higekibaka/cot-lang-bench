# CoT-Lang-Bench：强制中文思维链会让推理模型变笨还是变强？

> **181 场严格双盲对照实验 · 约 410 万输出 Token · 白盒首词 `logprobs` · 109/109 思维链独立盲标**  
> 涵盖 **DeepSeek-Flash（`high`, 64K）** 与 **MiniMax-M4（`xhigh` / `high`, 32K & 64K）**，全套题目、离线验算脚本、脱敏数据、锁盘哈希与统计复现代码完全开源。

<details>
<summary><b>English TL;DR (Click to expand)</b></summary>

**Does forcing Chinese Chain-of-Thought (CoT) hurt or help reasoning LLMs when prompted in Chinese?**  
Across **181 double-blind controlled runs** (Phase 1: 72 MiniMax-M4 2×2 runs at 32K; Phase 2: 109 hard-task runs at 64K on DeepSeek-Flash & MiniMax-M4, with **109/109 blind answer grading** and **109/109 independent-ID blind CoT tagging** locked by SHA-256 before unblinding):

1. **DeepSeek-Flash wins big with Chinese CoT rules**: Under `EN-Sys`, DeepSeek hits a **43.8% (7/16)** 64K truncation rate (3 empty answers from `budget_exhaustion_loop`) and averages **7.77/10** (51.6k thinking tokens, 245 s). Adding Chinese CoT rules drops truncation to **0/16** (`p=0.00265`), cuts thinking tokens by **38.9%–49.2%** (`p=0.00005`), and boosts ITT score to **9.72** (`ZH-SysRule`, `p=0.0426`) and **9.83** (`ZH-UserRule`, `p=0.0139`).
2. **White-box first-token `logprobs` reveal a 3-stage phase transition**: DeepSeek's first-token Chinese probability jumps from **7.3%** (`EN-Sys`, `Δlogprob = −2.62 nats`) → **51.8%** (`ZH-Context`, `+0.10 nats`, 6/8 drift back to English) → **99.0% / 99.1%** (`ZH-SysRule` / `ZH-UserRule`). Double-anchored `ZH-SysRule` holds Chinese best (**14/16**, 12/12 on STEM tasks).
3. **Rule-placement reversal & multi-turn priming contamination on MiniMax-M4**: Opposite to DeepSeek, a single user suffix (`ZH-UserRule`) significantly outperforms a doubled system rule (`ZH-SysRule`, `zh_char 0.421 vs 0.199`, `p=0.029`). Multi-turn Chinese priming (`ZH-Prime`, 1,763 native Chinese thinking tokens) hits **3/3 (100%) Chinese CoT & 10/10 score** on `hard_code_1` (halving thinking to 9.6k), cracks the first-token gate on `hard_logic_1` (24%–35% before LP drift), fails on `hard_logic_2` (0/3), and causes real **cross-turn topic contamination** (leaking `"大促压测"` from an unrelated warm-up turn into a Python queue audit).
4. **Zero `correct_to_wrong` regressions & 2× true backtracking density**: All 6 empty 64K answers across 109 runs came from English CoT `budget_exhaustion_loop`. Chinese CoT doubles true backtracking density per 10k thinking tokens (`DeepSeek 0.97 vs 0.46`, `p=0.00005`; `MiniMax 1.96 vs 0.89`, `p=0.00285`), at a tiny trade-off of slightly more minor uncaught tail slips (`+0.30/run`) easily mitigated by a 25-token static verification guardrail.
5. **Cost economics**: Output thinking accounts for **>99%** of DeepSeek's ¥10.22 spend despite **88.4%** prefix cache hits—compressing CoT saves **35%–45%** of total cost (~10× the absolute savings of input caching on single-turn hard tasks).

</details>

---

## 核心结论速览

| 维度 | 核心实证结果（均经 20,000 次按题分层置换检验 + 10,000 次分层 Bootstrap 核验） |
| --- | --- |
| **DeepSeek-Flash 总体收益** | `EN-Sys` 64K 截断率 **43.8% (7/16)**、均分 **7.77**；加中文规则后截断**归零 (0/16, `p=0.00265`)**，均分跃至 **9.72 / 9.83 (`+1.95～+2.06`, `p≤0.043`)**，思考量暴降 **38.9%～49.2% (`p=0.00005`)**，中文合同审阅自然度 **+0.75 (`p=0.020`)**。 |
| **DeepSeek 白盒 `logprobs`** | 首词中文概率三连相变：**7.3% (`EN-Sys`) → 51.8% (`ZH-Context`, 临界抖动 6/8 漂回英文) → 99.0% / 99.1% (`ZH-SysRule` / `ZH-UserRule`)**；头尾双锚系统规则全程保中率最高（**14/16**，理工 3 题 **12/12 零漂移**）。 |
| **MiniMax-M4 位置反转** | 与 DeepSeek 镜像相反：单次用户尾注 **`ZH-UserRule`** 显著强于双倍系统规则 **`ZH-SysRule`**（`zh_char 0.421 vs 0.199, p=0.029`）；硬核数学题存在深层英文先验锁死（`B022` 逐字引用禁英文规则后仍 99.1% 英文推理并自称 `"We have complied in analysis mostly"`）。 |
| **多轮热身（`ZH-Prime`）** | 前置 1,763 token 原生中文思考锚点在代码题达成 **3/3 (100%) 中文 + 10/10 满分 + 思考腰斩（9.6k）**；在博弈题首次撬开首词铁门坚持前 **24%～35%** 后于 LP 段漂回英文；但盲审当场抓获无关热身词 **「大促压测」** 跨轮污染进纯代码评审终稿（`B018/T039`）。 |
| **双层压缩与 64K 空答根因** | 仅把系统提示汉化（即使仍保持英文 CoT）就能砍掉 **20%～25%** 思考量（`−8.9k～−11.1k tok, p≤0.00075`）；全量 **6 次 64K 空答 100% 是英文 CoT 的 `budget_exhaustion_loop`**（前 1%～10% 已解出全对答案却循环复核至断尾），全量 109 发 `correct_to_wrong` 为 **0 次**。 |
| **真回溯密度与精度微权衡** | 中文 CoT 未削弱真回溯（单发 `2.29～2.40` 次），按每万思考 token 计的**真回溯密度翻倍（DeepSeek `2.1×`, `p=0.00005`; MiniMax `2.2×`, `p=0.00285`）**；唯一代价是思考骤短后尾段细微未纠失误略升（`+0.30 次/发`, DeepSeek 未截断实测中文比幸存英文低 `0.34 分`），被免截断 `+2 分` 收益碾压 6～10 倍，且可用尾段反算护栏补齐。 |
| **缓存与成本账本** | 前缀缓存命中率 DeepSeek **88.4%** / MiniMax **79.8%**；DeepSeek 64 发实扣 **¥10.22** 中 **>99% 为输出思考费**——单轮难题中文 CoT 省下的真金白银（**−35.4%～−45.3%**）约为输入前缀缓存省额的 **10 倍**。 |

---

## 一、实验设计与双盲审计链（181 发）

为消除「天花板效应」「幸存者偏差」「评委泄盲」与「正则词频伪指标」，本研究分两期递进实施：

| 阶段 | 样本量 | 模型与预算 | 题集与设计 | 双盲与锁定链 |
| --- | :---: | --- | --- | --- |
| **一期（Phase 1）** | **72 发** | `MiniMax-M4` (`effort=xhigh`, `max_tokens=32768`) | **6 题**（代码×2 / 逻辑×2 / 中文×2）× 2×2 因子（`EN-Bare` / `EN+Rule` / `ZH-Context` / `ZH-Full`）× 3 次重复 | `data/v1/blind_scores.json` 揭盲前落盘锁定；揭示「题型分层生效」与 32K 截断地板问题 |
| **二期（Phase 2）** | **109 发** | `DeepSeek-Flash` (`high`, 64K, **64 发**) + `MiniMax-M4` (`high`, 64K, **45 发**) | **4 道大幅加难综合题**（含诱饵误报陷阱，见 `benchmarks/v2/`）：`EN-Sys` / `ZH-Context`*(DS)* / `ZH-SysRule` / `ZH-UserRule` / `ZH-Prime`*(MM 前3题)* | ① **答案全双盲**（隐去模型+条件，`blind_scores_v2.json` SHA-256 `5478E0F3...860C`）；② **思维链独立随机 ID 全量盲标**（`T001..T109` 与 `B001..B109` 零位置重合，`blind_thinking_tags_v2.json` SHA-256 `A04E6394...ED28C`） |

- **零幸存者偏差（H2 守则）**：凡 `ok=True`（含 `stop_reason == "max_tokens"` 截断空答）一律记为终局样本，断点续跑绝不重抽。
- **零误报漂移检测器（`runner/make_blind_pack_v2.py`）**：针对一期暴露的假阳性问题（英文 CoT 引用中文题面/起草中文答案、中文 CoT 夹带技术标识符），二期引入题面/答复 n-gram 剥离 + 标识符白名单 + 英文子句结构门槛；揭盲后人工逐条复核全部 19 条漂移标记，**19/19 均为真实语言切换（假阳性率 0%）**。
- **跨家族独立盲审**：评委模型与被测双模型（DeepSeek / MiniMax）严格跨家族隔离；所有客观分按 `rubric*.md` 与独立离线验算脚本 `verify_gt*.py` 逐点核算。

---

## 二、核心实证与数据可视化

### 1. DeepSeek 白盒首 Token `logprobs`：从 7.3% 到 51.8% 再到 99.1% 的三连相变

![Fig 1: DeepSeek White-Box First-Token Logprobs Phase Transition](assets/fig1_deepseek_logprobs_transition.png)
*(矢量源文件：[fig1_deepseek_logprobs_transition.svg](assets/fig1_deepseek_logprobs_transition.svg))*

- **“裸英文环境自带中文 CoT”不成立**：在 `EN-Sys` 下，哪怕用户全程用中文提纯中文合同题，DeepSeek 思考首词中文概率均值仅 **7.3%**（`P_en = 92.2%`，中英 logprob 差 **−2.62 nats**），15/16 以 `"We"` 起手，最终 **0/16** 中文 CoT。
- **中文系统提示（`ZH-Context`）解释了日常直觉**：仅汉化 system prompt 不加规则，首词中文概率即从 7.3% 跃升至 **51.8%**（`+0.10 nats`，8/16 首词中文），但在 3 万～6 万 token 难题上无规则锚定时 **6/8 在刚进入符号建模时即漂回英文**（最终仅 3/16 维持中文）。
- **头尾双锚系统规则（`ZH-SysRule`）最稳**：加规则后首词中文概率拉满至 **99.0% / 99.1%**，且 `ZH-SysRule` 全程保中 **14/16**（代码与数学 3 题 **12/12 零漂移**），明显优于单次用户尾注 `ZH-UserRule`（11/16）。

---

### 2. 64K 截断塌方与效率大反转：中文 CoT 让截断归零、均分 +2.06、思考量砍半

![Fig 2: 64K Truncation Collapse and Dual-Model Thinking Token Savings](assets/fig2_truncation_and_tokens.png)
*(矢量源文件：[fig2_truncation_and_tokens.svg](assets/fig2_truncation_and_tokens.svg))*

#### DeepSeek-Flash 内部 ITT 对比（每组 n=16，4 题均衡）

| 条件 | 全量 ITT 均分 | 未截断均分 (n) | 64K 截断率 | 空答/`loop` 率 | 思考 Token（全 / 未截断） | 均耗时 | 自然度 | 未纠失误 |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`EN-Sys`** | 7.766 | 9.889 (9) | **7/16 (43.8%)** | 3/16 (18.8%) | 51,565 / 43,016 | 245.4 s | 4.35 | 0.06 |
| **`ZH-Context`** | 8.547 | 9.768 (14) | 2/16 (12.5%) | 2/16 (12.5%) | 37,221 / 33,176 | 178.4 s | 4.21 | 0.31 |
| **`ZH-SysRule`** | **9.719** *(p=0.0426)* | 9.719 (16) | **0/16 (0.0%)** *(p=0.00265)* | **0/16 (0.0%)** | 31,529 / 31,529 *(−38.9%, p=0.00005)* | 149.6 s | 4.34 | 0.38 |
| **`ZH-UserRule`** | **9.828** *(p=0.0139)* | 9.828 (16) | **0/16 (0.0%)** *(p=0.00265)* | **0/16 (0.0%)** | **26,197 / 26,197** *(−49.2%, p=0.00005)* | **130.2 s** | **4.50** | 0.44 |

- **全量 6 次 64K 空答的共同元凶**：二期 109 发中全部 6 次空答（DeepSeek `hard_code_1` 5 次 + MiniMax `hard_logic_2` 1 次）**100% 发生在英文 CoT 下的 `budget_exhaustion_loop`**——模型在前 1%～10% 就已找到全部正确解，却陷入 15 万～25 万字符的 `"Potential bug:"` 边界盘查或证明润色死循环，直至撞穿 65,536 token 交白卷。
- **双层思考压缩机制（新发现）**：哪怕严格限定在**最终仍为英文 CoT 的样本**内，仅把系统提示词从英文换成中文就已砍掉 **20%～25%** 思考量（DeepSeek `ZH-Context` 英文子集 n=12 vs `EN-Sys`：`−11,089 tok, p=0.00075`；MiniMax `ZH-SysRule` 理工 3 题全英文子集 vs `EN-Sys`：`−8,906 tok, p=0.00045`）；真正切入中文 CoT 后再叠加更高的信息密度与更干脆的推理收束。
- **中文专业审阅告别翻译腔**：在 `hard_zh_1`（支付系统 SLA/合规合同审阅）上，DeepSeek 实测中文 CoT 自然度 **4.50 vs 3.75（`+0.75, p=0.020`）**；英文 CoT 终稿频繁泄露 **`"用小定律一算就破"`**（Little's Law 生译）、**`"墙钟可用性"`**、**`"逐条红line"`**、**`"aktif-active"`** 等翻译腔与跨语种外溢（详见 [data/v2/case_studies_excerpts.md](data/v2/case_studies_excerpts.md)）。

---

### 3. MiniMax-M4 规则位置反转与多轮热身（`ZH-Prime`）分题裁决

![Fig 3: MiniMax-M4 Rule Placement Reversal and ZH-Prime Verdict](assets/fig3_minimax_task_and_prime.png)
*(矢量源文件：[fig3_minimax_task_and_prime.svg](assets/fig3_minimax_task_and_prime.svg))*

- **镜像相反的规则位置敏感性**：在 MiniMax-M4 上，单次用户尾注 **`ZH-UserRule`** 的中文思考占比显著碾压系统头尾双倍规则 **`ZH-SysRule`**（`0.421 vs 0.199, p=0.029`：`hard_code_1` 0/3 → 2/3，`hard_zh_1` 2/3 → 3/3）。注意 `ZH-UserRule` 的 ITT 均分偏低（8.021, `p=0.126` 不显著）完全由两条 **98%～99% 纯英文 CoT** 失败样本（`B022`、`B081`）造成，绝非中文思考拉低数学能力。
- **数学题的“口头认账、身体诚实”**：`B022/T060`（`hard_logic_1 ZH-UserRule r3`，99.1% 英文 CoT）在第 10 万字符处逐字引用用户禁英文规则后，紧接着用英文自我安慰：`"We have complied in analysis mostly Chinese, though variables/English labels inherent."`
- **`ZH-Prime`（前置 1,763 token 原生中文热身）部分成立 + 真实污染告警**：
  - `hard_code_1`：**3/3（100%）纯中文（`zh_char=0.951`）**，思考量腰斩至 `9.6k`，**3/3 满分 10.00**；
  - `hard_logic_1`：首次撬开首 token 铁门，2/3 以纯中文坚持前 **24.3%（1.6 万字）与 35.2%（2.5 万字）**，进入密集 LP 代数段后漂回英文；
  - `hard_logic_2`：仍 0/3 生效；
  - **跨轮语境污染实证**：无关热身轮的「大促期间」背景词渗入 `B018/T039`（纯 Python 队列排错题）的思维链与终稿结尾（`「建议同一批次修复后再进入大促压测」`），被盲审当场捕获。

---

### 4. 真回溯密度翻倍与成本经济学账本

![Fig 4: True Backtracking Density and DeepSeek Cost Ledger](assets/fig4_cost_and_backtracking.png)
*(矢量源文件：[fig4_cost_and_backtracking.svg](assets/fig4_cost_and_backtracking.svg))*

#### 双模型缓存与输出成本账本（二期 109 发）

| 模型 × 条件 | n | 输入总 Token | Cache Read | 加权缓存命中率 | 输出总 Token（含思考） | DeepSeek 推算账单（CNY） |
| --- | :---: | ---: | ---: | :---: | ---: | ---: |
| DeepSeek `EN-Sys` | 16 | 36,536 | 32,896 | 90.0% | 867,168 (825,033) | 约 ¥3.47（基线） |
| DeepSeek `ZH-Context` | 16 | 38,504 | 30,976 | 80.5% | 647,054 (595,532) | 约 ¥2.60（−25.3%） |
| DeepSeek `ZH-SysRule` | 16 | 39,720 | 36,352 | 91.5% | 560,248 (504,458) | 约 ¥2.25（**−35.4%**） |
| DeepSeek `ZH-UserRule` | 16 | 39,096 | 35,840 | **91.7%** | **474,644 (419,147)** | **约 ¥1.90（−45.3%）** |
| **DeepSeek 合计** | **64** | **153,856** | **136,064** | **88.4%** | **2,549,114 (2,344,170)** | **实扣 ¥10.22** |
| **MiniMax 合计** | **45** | **129,450** | **103,320** | **79.8%** | **1,570,747 (1,373,676)** | *(按订阅/API 另计)* |

---

## 三、从实证反哺工程：`dsh-prompt-zh` 插件升级联动

本仓库的 181 发双盲实验并非停留在纸面评测，其结论已**直接反哺落地到 DeepSeek Harness 中文系统提示插件 `dsh-prompt-zh`** 的架构升级，形成「评测发现根因 → 精准路由与护栏落地 → 零缓存损耗运行」的完整闭环：

1. **按模型家族做差异化规则路由（解决反向位置敏感性）**：
   - **DeepSeek 系列（`deepseek-*`）**：只走静态头尾双锚 `ZH-SysRule`，**关闭**每步动态 `time-context` 的重复 `UserRule` 追加（避免 11/16 条规则自检碎碎念与单锚漂移），吃满 91.5% 前缀缓存 + 100% 理工题保中。
   - **MiniMax 系列（`minimax*` / `MiniMax-*`）**：保留完整中文静态 `system`（吃 25% 思考降耗红利 + 86.7% 缓存命中），并**开启**置于前缀缓存断点之后的每步 `time-context` 轻量 `UserRule` 追加——**零前缀缓存损耗**即可在代码与中文审阅任务上撬动中文 CoT，同时对硬核纯数学题顺其自然不强拧。
   - **其他/未知模型**：默认稳妥走静态 `ZH-SysRule`。
2. **解耦「思考语言」与「输出文风」**：
   - 柔化硬性规则：允许内部思考自然保留代码标识符、报错名与数学符号（不再强迫生译技术词），同时在输出层独立约束使用自然地道中文、杜绝 `"小定律 / 墙钟 / aktif-active / 红line"` 式翻译腔与非专有英文动词混入。
3. **静态段尾 25-Token 反算护栏（补齐 0.2～0.3 分尾段细微失误缺口）**：
   - 在逐字节恒定的静态 `system` 段末尾固定追加一句反算核对要求（`输出最终结论前，对关键数值、边界条件、计数与代码修复覆盖点做一次简短反算核对。`），100% 命中前缀缓存，精准弥补中文 CoT 思考骤短后的尾段漏检风险。
4. **两条工程红线**：
   - **严禁自动注入无关话题的多轮热身（`ZH-Prime`）**——实证已捕获 `"大促压测"` 跨轮污染；
   - **严禁向静态 `system` 塞入动态时间戳/步数变量**——确保前缀缓存逐字节稳定命中。

---

## 四、仓库目录结构

```text
cot-lang-bench/
├── README.md                                  # 本研究主页与复现指南
├── LICENSE                                    # MIT 协议
├── requirements.txt                           # 核心离线复现仅需 Python 3.10+ 标准库；v2 GT 验算需 sympy
├── assets/                                    # 4 张数据驱动杂志级图表（SVG 源码 + 2x PNG）
│   ├── fig1_deepseek_logprobs_transition.{svg,png}
│   ├── fig2_truncation_and_tokens.{svg,png}
│   ├── fig3_minimax_task_and_prime.{svg,png}
│   └── fig4_cost_and_backtracking.{svg,png}
├── benchmarks/
│   ├── v1/                                    # 一期 6 题：tasks.json、rubric.md、verify_ground_truth.py
│   └── v2/                                    # 二期 4 道加难题 + 诱饵：tasks_v2.json、rubric_v2.md、verify_gt_v2.py
├── prompts/
│   ├── prompts_v1.json                        # 一期 2×2 脱敏系统提示词定义
│   ├── prompts_v2.json                        # 二期 5 条件脱敏系统提示词与尾注定义
│   └── prime_anchor_minimax_zh_strong.json    # 二期 ZH-Prime 原生中文思维链热身锚点（1,763 thinking tok）
├── plugin/
│   └── dsh-prompt-zh/                         # 实证反哺后的 DSH 中文提示词插件通用参考版（去个人设定，含三家族差异化路由、time-context 修复、25-token 反算护栏与 17 项单测）
├── runner/
│   ├── run_bench_v1.py                        # 一期通用批跑脚本（仅读环境变量 MINIMAX_API_KEY）
│   ├── run_bench_v2.py                        # 二期双模型并发 + 缓存保活调度脚本（仅读标准环境变量）
│   └── make_blind_pack_v2.py                  # 双盲脱敏打包与零误报漂移/过程指标计算脚本
├── analysis/
│   ├── reproduce_stats.py                     # 一键离线复现一/二期全部统计、锁盘 SHA-256 与 p 值
│   ├── stats_v1.py                            # 一期 72 发揭盲统计模块
│   └── stats_v2.py                            # 二期 109 发双模型揭盲统计模块
├── data/
│   ├── v1/                                    # 一期锁盘盲评分、blind_key、过程指标、元数据与统计输出
│   └── v2/                                    # 二期锁盘双盲评分/思维链盲标、logprobs 元数据、统计输出与原文摘录
└── scripts/
    ├── generate_charts.py                     # 直接从 stats_v2_out.json 重新生成全部 4 张 SVG/PNG 图表
    └── privacy_audit.py                       # 全仓零容忍隐私与敏感凭据扫描脚本
```

---

## 五、一键离线复现指南

### 1. 零 API 费用：100% 离线复现全部基准验算、统计 p 值与图表

```bash
# 1) 验证一期 6 题 Ground Truth（需 Python 3.10+ 与 Node.js）
python benchmarks/v1/verify_ground_truth.py

# 2) 验证二期 4 题 Ground Truth（需安装 sympy：pip install -r requirements.txt）
python benchmarks/v2/verify_gt_v2.py

# 3) 校验揭盲前锁盘 SHA-256，并 100% 离线重跑 20,000 次分层置换检验 + 10,000 次分层 Bootstrap
python analysis/reproduce_stats.py

# 4) 从 data/v2/stats_v2_out.json 重新生成 4 张杂志级图表
python scripts/generate_charts.py

# 5) 运行零容忍隐私与安全自检（应输出 0 告警）
python scripts/privacy_audit.py

# 6) 运行通用参考版 dsh-prompt-zh 插件全量 17 项单测（Node 20+）
node --test --test-isolation=none plugin/dsh-prompt-zh/test/prompt-zh.test.mjs
```

### 2. 使用自己的 API Key 实跑二期基准（可选）

所有脚本均仅从标准环境变量读取密钥（绝不读写本机配置文件或注册表）：

```bash
export DEEPSEEK_API_KEY="your-deepseek-key"
export MINIMAX_API_KEY="your-minimax-key"

# 先用 --dry-run 检查 109 发调度队列（零费用）
python runner/run_bench_v2.py --formal-v2 --dry-run

# 实跑完整 109 发正式矩阵（支持断点续跑与前缀缓存保活）
python runner/run_bench_v2.py --formal-v2

# 生成全双盲评分包与过程指标
python runner/make_blind_pack_v2.py
```

---

## 六、局限与边界说明

1. **未截断天花板**：两家模型 `high` 档位下未截断均分集中在 9.5～10.0；未截断 ITT 无显著差不应外推至 30%～50% 通过率的超难奥数题。
2. **规则位置与剂量**：`ZH-SysRule` 含系统头尾 2 处规则（贴近真实插件），`ZH-UserRule` 为用户末尾 1 处；但 MiniMax 上单次 `ZH-UserRule` 反超双倍 `ZH-SysRule` 反向强化了位置效应的真实性。
3. **跨模型不等算力**：两家 API 的 `effort="high"` 与分词器颗粒度并不等价，跨模型表仅描述推荐高档位下的实际表现。
4. **隐私与脱敏说明**：公开发布前已将系统提示模板中的本地工作区路径规范化为 `/workspace`，精简去除超大原文字段以将仓库总体积控制在数 MB 内（同时完整保留所有锁盘盲评/盲标文件、`first_reasoning_logprobs`、缓存/token 统计与核心原文摘录），确保 `analysis/reproduce_stats.py` 100% 离线等价复现。

---

## License

[MIT License](LICENSE)
