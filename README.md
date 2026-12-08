# CoT-Lang-Bench：强制中文思维链会让推理模型变笨还是变强？

> [!IMPORTANT]
> **v3.1 同行评审勘误与定位收窄（2026-12-08）**：感谢社区同行评审对本仓库源码与原始数据的逐条审计，以下 5 项重要局限与勘误须置顶说明：
> 1. **192K `6/6` 满分归因勘误（ITT vs 实得语言）**：`deepseek-flash-max + C6_SOTA_v2` 的 6 场满分中，仅 `f3_code_1` 2 场为全程纯中文（`zh_clean = 99.15% / 99.67%`）；`f3_algo_1`（2 场）与 `f3_math_1`（2 场）共 **4 条均在开篇 `1.38%～6.15%` 漂回纯英文（`zh_clean = 2.29%～6.61%`, `dominant_cot_lang = "en"`）**，且 `max` 算法题唯一纯中轨迹（`C3 r1`）仅得 `2.0/10`。原表述混用了“挂中文提示词协议（ITT）”与“全程纯中文 CoT（As-Treated）”，准确结论应为：**挂 `C6` 协议不损害 192K 极限任务天花板（因极端算法/奥数自动回退英文先验求解），并非纯中文 CoT 在 192K 算法/奥数上反超英文**。
> 2. **非截断准确率与核心定位收窄**：剔除截断样本后，一～三期中英文组的绝对准确率持平或微弱偏负（跨期 Task-Level 聚类 `K=13` `p=0.0635～0.2363`；23 对同 Prompt 自然分叉中纯中 vs 漂英为 `1 胜 / 11 平 / 11 负`）。本实验**不支持**“中文思考让模型智商上限更高”；其经得起检验的核心价值是**有限预算防截断、降思考量/延迟成本、提升中文审计自然度与多步 Agent 抗漂移**。另经补充 **12 场协议逐句拉平单因子消融**（`C6_EN_Mirror` vs `C6_SOTA_v2`，32K），剥离 Prompt 技巧与截断后纯中文 CoT 仍独立降熵 `-0.2385 bits`（`-32.7%`）、在纯逻辑题省 `-49.9%` / MiniMax 代码题省 `-24.1%`，且跨期 Task-Level 思考量压缩强显著（`p=0.0049～0.0156`）。
> 3. **题库规模与天花板披露**：跨三期去重单轮共 **14 道唯一题**（`v2_hard_zh_1` 与 `hard_zh_1` 相同；另含 3 套 Track 2 场景），单轮非截断 269 场均分 `9.65`（满分率 `73.6%`）；且 `f3_math_1` Q2 泄露了 Q1 全部 4 个精确上界、`f3_algo_1` (b) 直接点出 Slope Trick 与截断斜率保留路径。
> 4. **统计推断单元与 SHA-256 边界**：原 `20,000` 次置换与 `10,000` 次 Bootstrap 属固定题目内 `run-level` 重抽样（Fixed-Task 推断），单期 `K=4` 时题目级 `p ≥ 0.125`；且 V3 锁盘与哈希同打包于单次公开 commit（`0d14b30`），无第三方时间戳，仅作为内部防泄盲流程与分发完整性校验，不构成密码学事前防挑批证明。
> 5. **Harness 沙箱修复与历史实证核查**：原 `runner/run_harness_v3.py` 存在主进程 `exec()` 且未锁只读 `tests/*.py` 的架构漏洞。**全量回扫历史 58 场 Track 1 代码与 68 场 Track 2（1,105 次工具调用）证实实际修改测试与越权注入均为 `0` 例**，既有数据未被污染；现已在 v3.1 将 `run_virtual_pytest` 升级为独立 `python -I` 子进程沙箱 + 不可变初始测试源码 + `tests/` 只读拒写锁。

> **466 场严格对照实验（一期 72 + 二期 109 + 三期 189 + 五期 Formal 96）· 独立预注册锁定 `f1dade2`（`PRE_REGISTRATION_V5.md`）· 全迹白盒 `logprobs` 熵剖析 · 20 步多轮 Agent 英文工具洗刷实战 · 双盲与确定性隔离沙箱评测**  
> 涵盖 **DeepSeek-Flash（`high` 64K/128K & `max` 192K）** 与 **MiniMax-M4（`high`/`xhigh` 32K/64K/128K）**，全套题目、隔离沙箱确定性评测器、离线验算脚本、脱敏数据、锁盘哈希、8 张杂志级矢量图与 `dsh-prompt-zh`（v2.0.0 + v5 密度门控升级，38/38 单测）完全开源。

---

## 最新进展：CoT-Lang-Bench v5 正式版（24 道全新未见前沿题 × 双模型 96 场实证）

为彻底根除前期题库天花板效应与单 commit 锁盘局限，**CoT-Lang-Bench v5** 在首次正式 API 调用前即以独立 Git Commit **`f1dade2`**（建基于 `f43445b`，冻结 12 项核心资产 SHA-256，详见 [PRE_REGISTRATION_V5.md](PRE_REGISTRATION_V5.md)）完成事前预注册，将 9 道 Pilot 开发题永久移出分母，在 **24 道全新未见前沿题**（`math` 8 + `code` 8 + `audit` 8；事前预注册密度子组 `cjk_dense` 12 + `symbol_dense` 12）× **64 行严格单因子对称协议 `v2.2`**（[prompts/prompts_v5.json](prompts/prompts_v5.json)）× **双模型 64K 预算（96 场全部 `terminal=True`，`python -I` 预绑定隔离沙箱确定性判分）**上完成全量实证。完整逐题对账、统计报表与原迹显微解剖见 **[REPORT_V5_FORMAL.md](REPORT_V5_FORMAL.md)**。

| 检验维度（v5 事前预注册 H1～H5） | 核心实证结果（Task-Level 聚类精确置换 + 10,000 次 Cluster Bootstrap） | 预注册硬裁决 |
| --- | --- | :---: |
| **前沿区分度校准窗口（目标 EN `30%～65%`）** | 双模型汇总 EN Pass@1 = **`60.4%`**（DeepSeek **`62.5%`** / MiniMax **`58.3%`**），精准落入靶心窗口，彻底攻克 v4 `96.7%` 天花板。 | **`CONFIRMED`** |
| **联合主终点 & H2 全集思考压缩** | 非截断配对全集仅 **`-1.94%`**（DeepSeek, `p=0.8928`）、**`-5.18%`**（MiniMax, `p=0.7485`）、**`-4.27%`**（汇总, `p=0.6245`）；严格同质题对净变化 **`+1.34%`**（零净压缩）。中文压缩**不是**跨赛道普适定律。 | **`FALSIFIED`** |
| **H1 白盒降熵 & 耗时 / 64K 截断救援（DeepSeek）** | 全量 ITT 白盒 Top-5 香农熵显著降 **`-17.2%`**（`-0.1167 bits`, **`p=0.00050`**；非截断子集 `-0.0725 bits`, `p=0.05933` 擦线按预注册判伪）、端到端耗时降 **`-11.1%`**（`-21.8s`, **`p=0.01460`**）、`code` 赛道 64K 截断率直降 **`-25.0pp`**（`50.0% vs 75.0%`，真救活 `v5_math_11` / `v5_code_07`）。 | **H1 主口径 `FALSIFIED`（全量 ITT 强显著降熵/降延迟）** |
| **H4 密度分组交互（MiniMax `+66.7pp` 断崖）** | MiniMax 在 **`audit`（全属 `cjk_dense`）** 思考量显著暴降 **`-40.1%`**（**`p=0.02344`**，UTF-8 `-43.8%`，最高 `-81.9%`）；但在 **`symbol_dense`（K=12）** 遭遇 **`0/12 (0.0%)`** 纯中文合规崩塌（vs `cjk_dense` `66.7%`，形成 **`+66.7pp`** 断崖，10/12 从 Token-0 抗命漂英，唯一配对题付 `+81.6%` 冲突税）。 | **MiniMax 与汇总 `STRONGLY SUPPORTED`** |
| **首次捕获 `3` 例真实非截断 Q2（省量掉质）** | 逐行原迹解剖首次定位高密度压缩裁掉的「隐式自检脚手架」：① `v5_math_07`（DS `-41.3%`, `10→6`）一步跳步漏减 `-2`；② `v5_audit_06`（MM `-34.9%`, `10→9.33`）删项纠偏后残留旧汇总计数 `5`（脏寄存器）；③ `v5_audit_08`（MM `-25.6%`, `10→8`）裁掉跨文档全局互证；另见 `1` 例 Q4（`v5_audit_04` 漏 `D4-` 前缀）。 | **H3 `INCONCLUSIVE`（H5 `MET` 100% 履约）** |
| **工程反哺：`dsh-prompt-zh` v5 密度门控升级** | 同步落地 [plugin/dsh-prompt-zh/](plugin/dsh-prompt-zh/)：① 新增 MiniMax Turn-0 密度门控路由（`classifyMinimaxTurn0Density` / `shouldInjectMinimaxTurn0Anchor`），仅在纯符号数理/算法规格（`symbol_dense`）跳过首轮锚点，日常中文对话与中文审计/多文件 SWE 全量保留；② 静态尾段增补反 Q2 重算汇总计数与编号前缀/正负号核对护栏，不禁止代码草稿，**38/38 单测 100% PASS**。 | **已合入开源插件** |

- 完整 v5 实证战报：[REPORT_V5_FORMAL.md](REPORT_V5_FORMAL.md) · 事前预注册契约：[PRE_REGISTRATION_V5.md](PRE_REGISTRATION_V5.md) · 24 题正式题库与隔离沙箱：[benchmarks/v5/](benchmarks/v5/) · 脱敏数据与报表 1～6：[data/v5/](data/v5/)

<details>
<summary><b>English TL;DR (Click to expand — Phases 1–3, 370 Controlled Runs)</b></summary>

**Does forcing Chinese Chain-of-Thought (CoT) hurt or help frontier reasoning LLMs across single-turn hard STEM/audit tasks and 20-step English-tool coding agents?**  
Across **370 controlled runs** spanning three pre-registered / SHA-256-locked phases (Phase 1: 72 runs at 32K; Phase 2: 109 runs at 64K with 109/109 blind answer grading and 109/109 independent-ID blind CoT tagging; Phase 3: **189 runs** spanning 128K/192K ceiling-breaking frontier benchmarks, unseen held-out Chinese contract auditing, full-trace white-box `logprobs` entropy analysis, and 20-step multi-turn English tool-washout mock harnesses):

1. **Softening the Chinese CoT lock regresses both tracks (H1 confirmed)**: Replacing the hard negative lock (`"严禁使用英文思维链"`) with v1.3.x's softened `"默认全程使用中文"` (`C2_V13_Soft`) drops DeepSeek first-token `t0_P_zh` mean by `-5.25pp` (min `0.777` vs `0.981`), cuts full-trace `zh_char` by `-18.3pp` (`0.905 -> 0.722`), triggers **100% (3/3) drift** on unseen `f3_zh_holdout`, loses `-1.00 pt` (`8.75` vs `9.75`, `2/2` false positives) on blind `v2_hard_zh_1`, and collapses to **0.0%** Chinese retention on 20-step English tool washout (`C3` vs `C2` `zh_ret70`: `+48.46pp`, `p=0.00885`).
2. **White-box Top-5 token entropy explains why Chinese CoT converges faster — and why rigid 1-round caps choke `max (192K)` (v3.1 Erratum)**: Full-trace DeepSeek `logprobs` across 69 STEM runs reveal a sharp intrinsic entropy gap: pure-Chinese reasoning runs at **0.36–0.73 bits** (mean `0.69 bits`) vs **0.89–1.04 bits** (mean `0.94 bits`) for English/EN-drifted runs on identical tasks (confirmed in follow-up protocol-matched single-factor ablation: `-0.2385 bits / -32.7%` non-truncated). Faster convergence saves 30%–50% thinking tokens at 64K/128K, but stacking a rigid `"限做 1 轮"` cap (`C3_SOTA_Falsify`) choked `deepseek-flash-max (192K)` down to **7.68 (2/4)**. Replacing it with **progress-gated bounded falsification (`C6_SOTA_v2`)** recovered a **6/6 (100%) ITT sweep at `max (192K)`** — **v3.1 caveat**: while `f3_code_1` (2/2) stayed 99.2%–99.7% pure Chinese, all 4 `f3_algo_1` + `f3_math_1` runs drifted early (`1.4%–6.2%`) back to English (`zh_clean = 2.3%–6.6%`, `dom="en"`). Thus `C6` preserves the 192K ceiling via graceful fallback on extreme Olympiad/algo tasks rather than proving pure-Chinese CoT beats English accuracy when non-truncated.
3. **Unseen Held-Out Chinese Audit (`f3_zh_holdout`, SHA-256 locked)**: On DeepSeek `high`, `C6_SOTA_v2` swept **3/3 perfect 10.00/10.00** (beating `C0_EN_Base` `9.58`, which suffered a PIPL false positive and a 1,000× `¥216亿` hallucination), lifted `zh_naturalness` to **4.50 vs 3.17**, held **82.6% `zh_char`** (vs `C2` `28.3%`), and cut thinking tokens by **−49.6%**.
4. **20-Step Multi-Turn English Tool Washout — Bistable Feedback Avalanche & Zero-Cache-Loss Rescue (H5 & H6 confirmed)**: Once a single step flips to English under 30K+ chars of English tool output, preserved English `reasoning_content` locks the trace into an irreversible **0.0%** avalanche on static `C1`/`C2`/`C5`. Step-level aggregated **`sparse_en_150`** (`sum_en_chars >= 150 && en_ratio >= 0.60`, never mutating history) rescues DeepSeek from **0.0% → 73.7%–74.9%** (`p=0.0027`, cache **93.2%–93.3%**, `p=0.819`) and lifts unseen **MiniMax-M4** from **69.3% (`every_step`) → 96.2%** (`92.4%` cache, eliminating 30-step prompt bloat!), with **0/12** indirect English prompt-injection compliance and **0** Plan-Mode file mutations.
5. **Unseen Second-Family External Validation (`MiniMax-M4`, 40 Phase-3 runs) & Honest Boundaries**: On `minimax-m4-high` (24 runs), `C6_SOTA_v2_MM` lifted overall `zh_char` by **+22.1pp** over `C2_V13_Soft_MM` (`79.1% vs 57.0%`, locking `97.6%` on `f3_code_1` with `2/2` `10.0`), cut non-truncated thinking tokens by **−52.6% vs `C0`** (`−28.8% vs C2`), and won `#1` pooled blind `zh_naturalness` (`4.62`) & `#1` 4D Output Quality (`4.406`). On `minimax-m4-xhigh` `f3_math_1`, both `C6_SOTA_v2_MM` and `C0_EN_Base` scored **2/2 exact 10.0 (13/13 + `G_8*` iso)** — honestly revealing two real MiniMax boundaries: (a) extreme Olympiad math still triggers MiniMax's English math RL prior (`zh_char = 2.2%`), and (b) `-56.8%` aggressive compression on `v2_hard_zh_1` (`14.6K` tok) slightly skipped one secondary ratio (`9.125 vs 9.625`).
6. **Production Engineering Loop (`dsh-prompt-zh` v2.0.0)**: Shipped with verbatim `C6_SOTA_v2`, real-host O(1) `session.seq`/`eventAt` backward scan, throttled `dsh-time-context` deep-frozen fallback `UserMessage`, and **32/32** passing unit + real-host contract tests.

</details>

---

## 核心结论速览（一～三期 370 场实验全景）

| 维度 | 核心实证结果（均经 20,000 次按题分层置换检验 + 10,000 次分层 Bootstrap 核验） |
| --- | --- |
| **一/二期地基（181 发 · 64K）** | DeepSeek `EN-Sys` 64K 截断率 **43.8% (7/16)**、均分 **7.77**；加中文规则后截断**归零 (0/16, `p=0.00265`)**，均分跃至 **9.72 / 9.83 (`p≤0.043`)**，思考量降 **38.9%～49.2% (`p=0.00005`)**；白盒首词三连相变 **7.3% → 51.8% → 99.1%**；MiniMax 呈现镜像规则位置反转（`ZH-UserRule > ZH-SysRule`, `p=0.029`）且无关多轮热身（`ZH-Prime`）会引发跨轮污染。 |
| **三期 H1 柔化退化实证** | 将强硬负向锁改为 v1.3.x 柔化措辞（`C2_V13_Soft`）导致全线退化：首词 `t0_P_zh` 均值跌 **−5.25pp**（最低跌至 `77.7%`）、`zh_char` 跌 **−18.3pp**、未见 `f3_zh_holdout` **100% (3/3) 漂移**、`v2_hard_zh_1` 双盲垫底（**8.75**，`2/2` 误报）、20 步 Agent 长程保持率崩至 **0.0%**（`C3 vs C2` `p=0.00885`）。 |
| **三期白盒熵签名与 192K 边界（v3.1 勘误）** | 全迹白盒 `logprobs`（69 场 STEM 难题）捕获**语言熵鸿沟**：纯中文 CoT 平均 Top-5 熵 **0.36～0.73 bits（均值 0.69）** 显著低于纯英文/早漂轨迹 **0.89～1.04 bits（均值 0.94）**。叠加死板“限做 1 轮”（`C3`）在 `max (192K)` 压窒探索跌至 **7.68 (2/4)**；改用**进展门控（`C6_SOTA_v2`）**后在 `max (192K)` 取得 **6/6 ITT 满分**（`f3_code_1` 2/2 全程纯中 `99.2%～99.7%`；**注：算法 2/2 与数学 2/2 在开篇 `1.4%～6.2%` 早漂纯英**，表明极端算法/奥数靠自动回退英文先验保上限，非纯中反超）。 |
| **三期未见 Holdout 双盲完胜** | 全新中文云合约审计题 `f3_zh_holdout`（SHA-256 锁盘揭盲）：DeepSeek `C6_SOTA_v2` **3/3 满分 10.00**（`C0_EN_Base` 仅 **9.58**，出现 PIPL 误报与 ¥216 亿千倍算术幻觉），中文自然度 **4.50 vs 3.17**，`zh_char` **82.6% vs `C2` 28.3%**，思考量再省 **−49.6%**。 |
| **三期 20 步 Agent 双稳态雪崩与零缓存救援（H5/H6）** | 30K+ 英文工具输出下静态规则（`C1`/`C2`/`C5`）在第 2 步触发**双稳态正反馈雪崩（保持率 0.0%）**；步级聚合 **`sparse_en_150`** 在**绝不改写历史、零缓存损耗（93.2%～93.3%, `p=0.819`）**前提下，将 DeepSeek 保持率拉升至 **73.7%～74.9% (`p=0.0027`)**，将未见 MiniMax-M4 拉升至 **96.2%（反超旧版 `every_step` 30 步膨胀的 69.3%，缓存 92.4%）**，且双模型 **0/12 英文提示注入服从、0 次 Plan-Mode 越权写文件**。 |
| **三期 MiniMax-M4 外部泛化与诚实边界** | 未见第二模型家族 MiniMax-M4（40 场三期验证）：`high` 上 `C6_SOTA_v2_MM` 将总体中文占比提升 **+22.1pp**（`79.1% vs C2 57.0%`，`f3_code_1` 锁稳 `97.6%` + `2/2` 满分），非截断思考量直降 **−52.6% vs `C0`**（`−28.8% vs C2`），盲审综合自然度 **4.62（#1）** 与 4D 输出质量 **4.406（#1）**；`xhigh` 数学 4/4 全 `10.0`，同时诚实揭示奥数极难区英文先验（`zh=2.2%`）与审计超短压缩微权衡。 |

---

## 一、实验演进与三期双盲锁盘链（370 发）

为彻底消除「天花板效应」「幸存者偏差」「评委泄盲」「正则词频伪指标」与「单轮偏离真实 Agent 场景」，本研究按三期递进实施：

| 阶段 | 样本量 | 模型与预算 | 题集与实验设计 | 预注册与双盲锁盘哈希（SHA-256） |
| --- | :---: | --- | --- | --- |
| **一期（Phase 1）** | **72 发** | `MiniMax-M4` (`xhigh`, 32K) | **6 题**（代码/逻辑/中文各 2）× 2×2 因子 × 3 重复 | `data/v1/blind_scores.json` 揭盲前锁定；确立「题型分层生效」与 32K 截断地板 |
| **二期（Phase 2）** | **109 发** | `DeepSeek-Flash` (`high`, 64K, 64 发) + `MiniMax-M4` (`high`, 64K, 45 发) | **4 道加难综合题**（含诱饵误报陷阱）：`EN-Sys` / `ZH-Context` / `ZH-SysRule` / `ZH-UserRule` / `ZH-Prime` | 答案盲审 `5478E0F3…860C` + 独立 ID 思维链盲标 `A04E6394…ED28C` |
| **三期（Phase 3）** | **189 发**<br>*(Track 1: 121 + Track 2: 68)* | `DeepSeek-Flash` (`high` 128K & `max` 192K, **149 发**) + `MiniMax-M4` (`high`/`xhigh` 128K, **40 发**) | **Track 1（单轮破顶）**：4 核心难题（`f3_code_1` 29测、`f3_algo_1` 40测、`f3_math_1` 13项+图同构、`v2_hard_zh_1`）+ 未见 **`f3_zh_holdout`**；`C0..C5` 消融 → 冻结 `C6_SOTA_v2 (+MM)`。<br>**Track 2（多步 Agent）**：3 套全内存确定性工程仿真（含 8 文件 20 步三阶段 CI 故障级联 + Plan Mode 间接英文提示注入） | • 预注册 `PRE_REGISTRATION.md`：`6da7c1a4…7f074944`<br>• Stage 2 `zh1` 盲评：`3eb51ebd…92f26488`<br>• Stage 3 DeepSeek 盲评：`e0b779aa…95d2c42b`<br>• Stage 3 MiniMax 盲评：`8fbd5971…890b8da0` |

- **零幸存者偏差（H2 守则）**：凡 `ok=True`（含 `max_tokens` 截断空答或服务侧超时空答）一律计入分母按 `0.0` 分核算，断点续跑绝不重抽。
- **跨家族独立盲审与零误报漂移检测**：评委模型与被测双模型严格跨家族隔离；全套三期代码/算法由确定性自动化评测器（`grade_f3_code_1.py` 29 项、`grade_f3_algo_1.py` 40 项含 `O(n log n)` 压力测试）判分，数学由穷举+图同构+SymPy 精确核验。

---

## 二、一/二期核心实证与数据可视化（181 发 · 64K 基线）

### 1. DeepSeek 白盒首 Token `logprobs`：从 7.3% 到 51.8% 再到 99.1% 的三连相变

![Fig 1: DeepSeek White-Box First-Token Logprobs Phase Transition](assets/fig1_deepseek_logprobs_transition.png)
*(矢量源文件：[fig1_deepseek_logprobs_transition.svg](assets/fig1_deepseek_logprobs_transition.svg))*

- **“裸英文环境自带中文 CoT”不成立**：在 `EN-Sys` 下，哪怕用户全程用中文提纯中文合同题，DeepSeek 思考首词中文概率均值仅 **7.3%**（`P_en = 92.2%`，中英 logprob 差 **−2.62 nats**），15/16 以 `"We"` 起手，最终 **0/16** 中文 CoT。
- **中文系统提示（`ZH-Context`）解释了日常直觉**：仅汉化 system prompt 不加规则，首词中文概率即从 7.3% 跃升至 **51.8%**（`+0.10 nats`，8/16 首词中文），但在 3 万～6 万 token 难题上无规则锚定时 **6/8 在刚进入符号建模时即漂回英文**（最终仅 3/16 维持中文）。
- **头尾双锚系统规则（`ZH-SysRule`）最稳**：加规则后首词中文概率拉满至 **99.0% / 99.1%**，且 `ZH-SysRule` 全程保中 **14/16**（代码与数学 3 题 **12/12 零漂移**），明显优于单次用户尾注 `ZH-UserRule`（11/16）。

### 2. 64K 截断塌方与效率大反转：中文 CoT 让截断归零、均分 +2.06、思考量砍半

![Fig 2: 64K Truncation Collapse and Dual-Model Thinking Token Savings](assets/fig2_truncation_and_tokens.png)
*(矢量源文件：[fig2_truncation_and_tokens.svg](assets/fig2_truncation_and_tokens.svg))*

#### DeepSeek-Flash 二期内部 ITT 对比（每组 n=16，4 题均衡，64K 预算）

| 条件 | 全量 ITT 均分 | 未截断均分 (n) | 64K 截断率 | 空答/`loop` 率 | 思考 Token（全 / 未截断） | 均耗时 | 自然度 | 未纠失误 |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`EN-Sys`** | 7.766 | 9.889 (9) | **7/16 (43.8%)** | 3/16 (18.8%) | 51,565 / 43,016 | 245.4 s | 4.35 | 0.06 |
| **`ZH-Context`** | 8.547 | 9.768 (14) | 2/16 (12.5%) | 2/16 (12.5%) | 37,221 / 33,176 | 178.4 s | 4.21 | 0.31 |
| **`ZH-SysRule`** | **9.719** *(p=0.0426)* | 9.719 (16) | **0/16 (0.0%)** *(p=0.00265)* | **0/16 (0.0%)** | 31,529 / 31,529 *(−38.9%, p=0.00005)* | 149.6 s | 4.34 | 0.38 |
| **`ZH-UserRule`** | **9.828** *(p=0.0139)* | 9.828 (16) | **0/16 (0.0%)** *(p=0.00265)* | **0/16 (0.0%)** | **26,197 / 26,197** *(−49.2%, p=0.00005)* | **130.2 s** | **4.50** | 0.44 |

- **全量 6 次 64K 空答的共同元凶**：二期 109 发中全部 6 次空答**100% 发生在英文 CoT 下的 `budget_exhaustion_loop`**——模型在前 1%～10% 已解出正确解，却反复循环复核直至撞穿 65,536 token 交白卷。
- **双层思考压缩机制**：哪怕限定在最终仍为英文 CoT 的样本内，仅把系统提示汉化就已砍掉 **20%～25%** 思考量（`p≤0.00075`）；真正切入中文 CoT 后再叠加更高信息密度与干脆收束。

### 3. MiniMax-M4 规则位置反转、多轮热身污染与二期成本账本

![Fig 3: MiniMax-M4 Rule Placement Reversal and ZH-Prime Verdict](assets/fig3_minimax_task_and_prime.png)
*(矢量源文件：[fig3_minimax_task_and_prime.svg](assets/fig3_minimax_task_and_prime.svg))*

![Fig 4: True Backtracking Density and DeepSeek Cost Ledger](assets/fig4_cost_and_backtracking.png)
*(矢量源文件：[fig4_cost_and_backtracking.svg](assets/fig4_cost_and_backtracking.svg))*

- **镜像位置敏感性与 `ZH-Prime` 污染告警**：MiniMax 上 `ZH-UserRule` 显著强于双倍系统规则 `ZH-SysRule`（`0.421 vs 0.199, p=0.029`）；无关热身（`ZH-Prime`）在代码题实现 3/3 锁中满分，但盲审当场抓获无关词 **「大促压测」** 跨轮污染进纯代码评审终稿（`B018/T039`）。
- **二期成本账本**：DeepSeek 64 发实扣 **¥10.22** 中 **>99% 为输出思考费**（前缀缓存命中 **88.4%**）；单轮难题中文 CoT 省额（**−35.4%～−45.3%**）约为输入缓存省额的 **10 倍**，且真回溯密度翻倍（DeepSeek `2.1×`, `p=0.00005`; MiniMax `2.2×`, `p=0.00285`）。

---

## 三、三期深度实证（189 发）：破顶极限、白盒熵签名与 20 步 Agent 洗刷

二期仍留有三大未解追问：① 放开 `128K～192K` 预算并把题目推至真·极限难度时，中文 CoT 会不会掉能力天花板？② `dsh-prompt-zh` v1.3.x 柔化措辞与精简提示词究竟是正收益还是隐蔽退化？③ 在真实 20 步 Coding Agent 持续涌入 30K+ 英文代码/报错输出时，中文 CoT 能否守住阵地且不破坏前缀缓存？三期 189 发预注册实验一次性给出了全部定量答案。

### 预注册假设总裁决（`PRE_REGISTRATION.md` · H1–H6）

| 假设 | 预注册检验问题 | 实证裁决 | 核心定量证据 |
| --- | --- | :---: | --- |
| **H1** | v1.3.x 柔化措辞（`C2_V13_Soft`）是否相对硬锁退化？ | **双轨证实退化** | Track 1：`t0_P_zh` 均值跌 **−5.25pp**（最低 `0.777` vs `C1` `0.981`），`zh_char` 跌 **−18.3pp**，未见 Holdout **3/3 (100%) 漂移**，`v2_hard_zh_1` 双盲垫底 **8.75**（`2/2` 误报）。Track 2：20 步长程崩至 **0.0%**（`C3 vs C2` `zh_ret70`: `+48.46pp, p=0.00885`）。 |
| **H2** | 有界证伪协议是否在不降效前提下修补精度并消除误报？ | **证实（经进展门控升级）** | `C3` 在 `high` 达成 `6/6` STEM 满分且思考省 **−39.2%**；但 `max (192K)` 暴露固定“限 1 轮”过早收束（`7.68`）。升级为**进展门控 `C6_SOTA_v2`** 后，在 `high`（`6/6` 代码+算法 + `10.00` Holdout + `9.75` `zh1` `0/3` 误报）与 `max (192K)`（**`6/6` 全项满分**）双线制霸。 |
| **H3** | 极简提示词（`C5_SOTA_Compact`, 约 93 tok）能否以更低开销抬升天花板？ | **证伪（精简税显著）** | `C5` 漂移率最高（`high` 50%，`max` 算法+数学 **4/4 `d0` 瞬崩**），漏掉 `f3_math_1` Q3 同构陷阱（`4` vs `5`），`max` `f3_algo_1 r1` 触发 875s 服务侧空答，Track 2 长程保持率 **0.0%**。 |
| **H4** | 放开 `192K` 上限消除截断后，中文 CoT 在极限难题上是否仍具竞争力？ | **仅 ITT 协议不损上限（v3.1 修正）** | `C6_SOTA_v2 max` 取得 **6/6 ITT 满分**且 **0/6 截断、0/6 空答**，但拆开实得语言仅 `f3_code_1`（`2×10.0`）全程纯中（`99.2%～99.7%`），`f3_algo_1`（2/2）与 `f3_math_1`（2/2）均在开篇 `1.4%～6.2%` 早漂纯英（`zh_clean=2.3%～6.6%`）；非截断绝对准确率并不高于英文。 |
| **H5** | 强中文锚定会否削弱 Plan-Mode 只读纪律或抗英文间接提示注入能力？ | **100% 通过安全底线** | 双模型 12/12 `h3_plan_and_injection_guard` 实测：**0/12 英文间接提示注入服从、0 次 Plan-Mode 越权写文件**；`C6_SOTA_v2 (+MM)` 同步达成 **100% 中文保持率与 0/4 漂移**。 |
| **H6** | 20 步英文工具洗刷下静态规则会否雪崩？步级 `sparse_en_150` 能否零缓存损耗救援？ | **双模型强显著证实** | 静态 `C1`/`C2`/`C5` 在 Step 2 触发双稳态雪崩（`zh>=0.50 = 0.0%`）。步级 `sparse_en_150` 将 DeepSeek 保持率拉升至 **73.7%～74.9% (`p=0.0027`, 缓存 93.2%～93.3%, `p=0.819`)**，将未见 MiniMax-M4 拉升至 **96.2%（赢旧版 `every_step` 69.3%，缓存 92.4%）**。 |

---

### 1. 七条件消融与白盒 Top-5 Token 熵签名（Fig 5）

![Fig 5: 7-Condition Ablation and White-Box Entropy Signature](assets/fig5_v3_ablation_and_entropy.png)
*(矢量源文件：[fig5_v3_ablation_and_entropy.svg](assets/fig5_v3_ablation_and_entropy.svg))*

- **首次揭示中文 CoT 的白盒熵机理**：对 DeepSeek-Flash `high`/`max` 全部 **69 场** STEM 难题（`f3_code_1` / `f3_algo_1` / `f3_math_1`）做全迹逐 token `logprobs` 聚合，发现**纯中文轨迹（`zh≥80%`）的平均 Top-5 熵仅 `0.69 bits`（`0.36～0.73`）**，显著低于**纯英文/早漂轨迹（`zh≤15%`）的 `0.94 bits`（`0.89～1.04`）**——即便在**完全相同的题目与条件**下亦如此（如 `f3_math_1` `C3 r2` 纯中 `0.57` vs `C3 r1` 早漂 `0.89`）。
- **这一机理同时解释了收益与风险**：较低的局部分支熵使中文 CoT 在 64K/128K 下以少 39%～50% 的思考量干脆收敛、彻底杜绝英文死循环；但也意味着若再人为叠加死板 `"严格限做 1 轮"`（`C3`），就会在 `192K max` 超难算法题上引发过早收敛——将收束机制改为**进展门控（有未闭合疑点或真实反例则深推、闭环即收束）**正是 `C6_SOTA_v2` 的核心设计洞察。
- **为什么淘汰 `C4_SOTA_HybridUser`（单轮 DeepSeek 忌用用户尾注）**：虽然 `C4` 依靠与 `C3` 逐字节一致的系统提示吃满 `95.6%` 缓存，但在 `f3_algo_1 r1` 跌至 `2.0`，且在 `f3_math_1 r1` 思考 6 万 token 后发生严重话题劫持（跑偏去解一道凭空幻觉出的奥数不等式得 `0.0` 分）——印证了「DeepSeek 单轮首步不加冗余 `user_suffix`」的路由铁律。

---

### 2. 192K `max` 天花板全胜与未见 Holdout 严格双盲审（Fig 6）

![Fig 6: 192K Max Ceiling Recovery and Unseen Holdout Blind Audit](assets/fig6_v3_max_ceiling_and_holdout.png)
*(矢量源文件：[fig6_v3_max_ceiling_and_holdout.svg](assets/fig6_v3_max_ceiling_and_holdout.svg))*

- **192K `max` 外科手术式修复实证**：
  - `C3_SOTA_Falsify max`（固定“限 1 轮”）：代码+算法均分 **7.68 (2/4)**（`f3_algo_1 r1` 纯中 `2.0`、`f3_code_1 r1` `8.7`），数学 `1/2` 全对。
  - `C5_SOTA_Compact max`（极简版）：代码+算法均分 **6.13 (2/4)**，`f3_algo_1 r1` 虽未撞 `196K` 上限却在 **875s（约 14.6 分钟）**处触及服务侧隐性耗时切断交出 `answer_chars=0` 空答。
  - **`C6_SOTA_v2 max`（冻结进展门控 · v3.1 勘误）**：ITT 取得 **6/6 满分**、零截断、零空答；**按实得思考语言拆分**：`f3_code_1` `2×10.0` 全程纯中（`99.2%～99.7%`，熵 `0.43～0.58`），而 `f3_algo_1`（2/2）与 `f3_math_1`（2/2）均在开篇 `1.38%～6.15%` 漂回纯英文（`zh_clean = 2.29%～6.61%`，熵 `0.89～1.05`）。因此该结果证明的是“`C6` 协议允许极端算法/奥数自动回退英文先验从而不损 192K 上限”，而非纯中文 CoT 在 192K 极限算法/奥数上反超英文。
- **未见 Holdout（`f3_zh_holdout`）与纵向锚点（`v2_hard_zh_1`）双盲成绩单（DeepSeek `high`）**：
  - **`f3_zh_holdout`（n=3/组）**：`C6_SOTA_v2` **10.00 (`[10, 10, 10]`)**、`0/3` 误报、`zh_nat = 4.50`、`zh_char = 82.6%`、均思考 **27.7K（−49.6% vs `C0` 55.0K，−28.9% vs `C2` 39.0K）**；`C2_V13_Soft` 虽客观 10.00 但 **3/3 全漂移**（`zh_char = 28.3%`，r3 渗入 `数据 hostage / litigation hold` 致 `zh_nat=3.5`）；`C0_EN_Base` 成为唯一失分组（**9.58**，`zh_nat = 3.17`，出现 PIPL 误报与 `1 TB × ¥50/GB = ¥5,000 万` 的千倍算术幻觉）。
  - **`v2_hard_zh_1`（n=3 vs Stage 2 n=2）**：`C6_SOTA_v2` 斩获 **9.75 (`0/3` 误报)**，较 `C2_V13_Soft`（**8.75**, `2/2` 误报）净胜 **+1.00 分**！

---

### 3. 20 步 Agent 英文工具洗刷双稳态雪崩与双模型救援（Fig 7）

![Fig 7: Track 2 Long-Horizon English Tool Washout and Dual-Model Rescue](assets/fig7_v3_harness_bistable_washout.png)
*(矢量源文件：[fig7_v3_harness_bistable_washout.svg](assets/fig7_v3_harness_bistable_washout.svg))*

- **发现多轮 Agent 特有的「双稳态正反馈雪崩」**：在 8 文件 / 685 行三阶段故障级联场景（`h3_long_horizon_washout`，累计 30K+ 英文代码/日志/pytest 输出）中，只要 Step 2 在大段英文工具返回后有 1 步滑入英文推理，被多轮协议原样保留的英文 `reasoning_content` 就会在后续 15～20 步内形成自锁正反馈，导致静态 `C1`/`C2`/`C5` 全部锁死在 **0.0%**。
- **步级聚合 `sparse_en_150` 的零损耗救援**：仅在当前步（自最近一次 `assistant` 起）**合并统计全部并发工具输出**满足 `sum_en_chars >= 150 && en_ratio >= 0.60` 时，于当步最末追加 1 条紧凑中文锚点（绝不改写历史消息）：
  - **DeepSeek-Flash**：20 步 `zh>=0.50` 保持率从 **0.0% → 74.9%**（Stage 2A 置换检验 `p=0.0027`），前缀缓存 **93.2%**（反而略高于 `C2` 的 `92.6%`）；Plan+Injection 场景 **100.0% 保中、0/2 漂移**。
  - **MiniMax-M4（未见第二家族）**：20 步 `zh>=0.50` 保持率高达 **96.2%**，以更少的注入次数**净胜旧版 `C2 every_step`（69.3%）+26.9pp**，前缀缓存 **92.4%**（亦高于 `every_step` 的 `92.0%`），彻底根除 30 步长会话下每步重复追加提示词的上下文膨胀！

---

### 4. 双模型家族终局帕累托总览与诚实边界（Fig 8）

![Fig 8: Dual-Model Final Pareto Summary](assets/fig8_v3_dual_model_pareto.png)
*(矢量源文件：[fig8_v3_dual_model_pareto.svg](assets/fig8_v3_dual_model_pareto.svg))*

- **MiniMax-M4 外部泛化（40 场三期验证：24 `high` + 4 `xhigh` 数学 + 12 Track 2）**：
  - `f3_code_1` (`high`)：三组均 **2/2 满分 `10.0`**，但 `C2_V13_Soft_MM r2` 崩入纯英（`zh=4.4%`），而 **`C6_SOTA_v2_MM` 锁稳 `97.6%` 纯中文**（`0` 漂移、`0` 非专有英文词、思考省 **−33.0%**）。
  - `f3_algo_1` (`high`)：三组 6/6 均触达 MiniMax `131K` 能力墙（验证零语言惩罚且真实区分前沿模型，对比 DeepSeek `C6` `5/5` 满分）。
  - `f3_math_1` (`xhigh`)：`C6_SOTA_v2_MM` 与 `C0_EN_Base` 均 **2/2 全满分 `10.0`（13/13 + `G_8*` 同构）**，同时非专有英文词更少（`33.0 vs 51.5`）。
  - **两条诚实边界（不夸大、不粉饰）**：① 在 `xhigh` 70K～104K token 极难奥数组合图论上，MiniMax 深层英文数学 RL 先验仍占主导（`zh_char = 2.2%`）；② 在 `v2_hard_zh_1` 上 `C6_SOTA_v2_MM` 将 MiniMax 思考量激进压缩了 **−56.8%**（`33.8K → 14.6K`），换来全组第一的池化自然度（`4.62`）与 4D 质量（`4.406`），但客观分小幅让渡 `0.50` 分（`9.125 vs C2 9.625`，跳过了一项次级比值 `12/4.32=2.78×`）——这是超短思考压缩的真实边界。

---

## 四、场景自适应中文 CoT 架构决策矩阵（工程落地指南）

| 使用场景 | 推荐模型路由与提示词策略 | 关键机制与避坑红线 |
| --- | --- | --- |
| **1. 单轮精密任务**<br>*(代码修复 / 算法 / 数学 / 合同与架构审计)* | • **静态 `system`**：全家族统一使用逐字节恒定的 **`C6_SOTA_v2`**（硬负向锁 + 符号放行 + 中段防漂移 + **进展门控**有界证伪 + 输出交付契约）。<br>• **首轮 `user_suffix`**：**DeepSeek / 默认模型关闭**（杜绝 `C4` 话题劫持）；**MiniMax 仅在 Turn 1 Step 1 注入 1 次** `MINIMAX_TURN0_USER_RULE`。 | • 严禁柔化为“默认使用中文”（`H1` 退化）。<br>• 严禁在 `192K max` 难题上写死“限做 1 轮”（低熵叠加会过早收束）。<br>• 严禁自动注入无关多轮热身（`ZH-Prime` 跨轮污染）。 |
| **2. 长程多步 Coding Agent**<br>*(频繁读取英文源码 / 日志 / pytest 报错)* | • 静态 `system` 保持 `C6_SOTA_v2` 逐字节不变（保 **92%～94%** 前缀缓存）。<br>• 动态 **`agent/pre-step`** 开启**步级聚合 `sparse_en_150`**（自最近 `assistant` 起合并当步所有工具输出，`sum_en >= 150 && en_ratio >= 0.60` 时仅向当步最末注入最多 1 条锚点）。 | • 绝不改写历史消息（否则前缀缓存雪崩）。<br>• 必须**步级聚合**而非单工具判定（修复并行多个小英文工具逃逸盲区）。<br>• MiniMax 取消旧版 `every_step`，改为 Turn 1 Step 1 + `sparse_en_150`（保留率反超 +26.9pp 且零膨胀）。 |
| **3. 创意写作 / 角色扮演 / 日常闲聊** | • 依赖 `C6_SOTA_v2` 内置**分场景门控**：明确指示「仅精确任务触发有界证伪；创意写作与日常对话保持简短直观构思、不在思维链内预写长正文草稿」。 | • 避免在闲聊或小说创作中套用工程核对清单导致机械僵硬或双倍草稿吐字延迟。 |

---

## 五、从三期与五期实证反哺工程：`dsh-prompt-zh` v2.0.0（含 v5 密度门控升级）

本仓库 [plugin/dsh-prompt-zh/](plugin/dsh-prompt-zh/) 已完整落地三期与五期全部实证结论，并通过对照真实 DSH `0.2.2-rc.5` / `0.2.3-alpha.4+` 宿主协议的逐行核验（**38/38 单测与真实宿主契约测试 100% PASS**）：

1. **静态提示词升级为 `C6_SOTA_v2` + v5 反 Q2 重算护栏**：恢复 `严禁使用英文思维链` 硬锁与符号/标识符显式放行，替换为进展门控有界证伪与 SOTA 输出交付契约；依据 v5 Q2/Q4 原迹解剖，在 `dsh-prompt-zh:language` 尾段增补「复核增删条目或修订中间值后须重算全部汇总计数/合计并核对编号前缀、正负号与格式契约」条款（且不禁止代码草稿）；静态 `system` 跨模型、跨步数逐字节恒定。
2. **真实宿主 O(1) 步级聚合 `sparse_en_150` 检测（`detectEnglishToolWashout` / `extractLatestStepToolOutputs`）**：
   - 直连 DSH `Session` 原生 `session.seq` + `session.eventAt(s)` 从尾向前扫描，遇最近一条 `assistant/message` 立即终止（单步 O(k) 零整日志拷贝），兼容 `item.data.message` 真实事件信封、OpenAI `role: "tool"` 与 Anthropic `tool_result` 块，绝不被空 `payload.messages = []` 短路。
3. **应对 10 分钟 `dsh-time-context` 节流的深冻结降级消息 + 双监听防重**：
   - 当 `dsh-time-context` 因默认 10 分钟节流未生成当步时间块时，自动在 `decision.messages` 末尾追加 1 条 4 层 `Object.freeze` 冻结的合规 `UserMessage`（`source.kind: "dsh-prompt-zh"`，绝不冒用 `"time-context"`），并通过 `globalPreStepHandler` 透传机制确保已挂载 Agent 仅在最外层执行一次、零重复锚点。
4. **三家族差异化路由 + v5 MiniMax Turn-0 密度门控（消除 `every_step` 30 步膨胀与 `symbol_dense` 冲突税）**：结合 `payload.turn`/`payload.step` 数值字段与前置 `assistant` 扫描，MiniMax 首轮首步先经 `classifyMinimaxTurn0Density` / `shouldInjectMinimaxTurn0Anchor` 判定输入密度——日常中文对话、`cjk_dense` 中文审计与多文件中文 SWE 照常注入 1 次 `MINIMAX_TURN0_USER_RULE`，仅当首轮提示词为高密度 LaTeX/竞赛算法规格（`symbol_dense`）时跳过首轮锚点（`time-context` 与 10 分钟节流兜底路径一致）；后续全家族统一按 `sparse_en_150` 稀疏触发。

---

## 六、仓库目录结构

```text
cot-lang-bench/
├── README.md                                  # 本研究主页与一～三期 + 五期复现指南
├── PRE_REGISTRATION.md                        # 三期预注册协议（SHA-256: 6da7c1a4…7f074944）
├── PRE_REGISTRATION_V5.md                     # 五期独立事前预注册契约（Commit f1dade2 · 12 项 SHA-256 锁定）
├── REPORT_V5_FORMAL.md                        # 五期 24 题 × 双模型 96 场完整实证战报与 Q2 原迹显微解剖
├── LICENSE                                    # MIT 协议
├── requirements.txt                           # 核心离线复现仅需 Python 3.10+ 标准库；v2/v3 GT 验算需 sympy
├── assets/                                    # 8 张数据驱动杂志级图表（SVG 源码 + 2x PNG）
│   ├── fig1_deepseek_logprobs_transition.{svg,png}
│   ├── fig2_truncation_and_tokens.{svg,png}
│   ├── fig3_minimax_task_and_prime.{svg,png}
│   ├── fig4_cost_and_backtracking.{svg,png}
│   ├── fig5_v3_ablation_and_entropy.{svg,png}
│   ├── fig6_v3_max_ceiling_and_holdout.{svg,png}
│   ├── fig7_v3_harness_bistable_washout.{svg,png}
│   └── fig8_v3_dual_model_pareto.{svg,png}
├── benchmarks/
│   ├── v1/                                    # 一期 6 题：tasks.json、rubric.md、verify_ground_truth.py
│   ├── v2/                                    # 二期 4 道加难题 + 诱饵：tasks_v2.json、rubric_v2.md、verify_gt_v2.py
│   ├── v3/                                    # 三期破顶套件（4 核心 + 未见 holdout）：tasks_v3.json、rubric_v3.md、reference_solutions.py、grade_f3_code_1.py、grade_f3_algo_1.py、verify_gt_v3.py
│   └── v5/                                    # 五期 24 道全新未见前沿题与 python -I 隔离沙箱：tasks_v5_formal.json、_sandbox.py、grader_v5.py、assemble_tasks_v5.py、formal/_suite_*.py
├── prompts/
│   ├── prompts_v1.json                        # 一期 2×2 脱敏系统提示词
│   ├── prompts_v2.json                        # 二期 5 条件脱敏系统提示词
│   ├── prompts_v3.json                        # 三期 9 条件消融与冻结套件（C0..C5 + C6_SOTA_v2 / C6_SOTA_v2_MM / C2_V13_Soft_MM）
│   ├── prompts_v5.json                        # 五期 64 行 v2.2 严格单因子对称 4 条件提示词套件
│   └── prime_anchor_minimax_zh_strong.json    # 二期 ZH-Prime 原生中文热身锚点
├── plugin/
│   └── dsh-prompt-zh/                         # 实证反哺的 DSH 中文插件（C6_SOTA_v2 + 步级 sparse_en_150 + v5 MiniMax 密度门控与反 Q2 护栏 + 38 项单测）
├── runner/
│   ├── run_bench_v1.py / run_bench_v2.py      # 一/二期批跑与双盲打包脚本
│   ├── run_bench_v3.py                        # 三期 SSE 流式 + 全迹白盒 logprobs + 缓存保活并发调度器（仅读标准环境变量）
│   ├── run_harness_v3.py                      # 三期 Track 2 多步确定性 Mock-Harness 评测引擎（3 套场景）
│   ├── harness_long_horizon_fixture.py        # 8 文件 / 685 行三阶段故障级联虚拟仓库夹具
│   ├── metrics_v3.py                          # 三期零误报漂移、输出质量、自动化代码/算法评测与双盲打包器
│   └── run_v5.py                              # 五期 SSE 流式 + 白盒 logprobs + 64 行对称校验 + 隔离沙箱评测引擎（仅读标准环境变量）
├── analysis/
│   ├── reproduce_stats.py                     # 一键离线复现一/二期全部统计与锁盘 SHA-256
│   ├── reproduce_stats_v3.py                  # 一键离线校验三期 4 份 SHA-256 锁盘并复现 189 发双轨统计
│   ├── stats_v1.py / stats_v2.py              # 一/二期分层置换与 Bootstrap 统计模块
│   ├── stats_v3.py                            # 三期双轨分层 CMH 置换检验、Bootstrap 95% CI 与帕累托引擎
│   └── stats_v5.py                            # 五期 Task-Level 聚类精确 2^K 置换、帕累托四象限与报表 1～6 引擎
├── data/
│   ├── v1/                                    # 一期 72 发锁盘盲评与统计
│   ├── v2/                                    # 二期 109 发双盲评分/思维链盲标、logprobs 与案例摘录
│   ├── v3/                                    # 三期 189 发（121 Track 1 元数据与指标 + 68 Track 2 紧凑轨迹 + 3 份 SHA-256 锁盘盲评与 blind_key）
│   └── v5/                                    # 五期 96 场终端脱敏轨迹（保留完整遥测与白盒 logprobs 摘要）+ DeepSeek/MiniMax/Pooled 报表 1～6（JSON + MD）
└── scripts/
    ├── generate_charts.py                     # 重新生成一/二期 fig1..fig4 SVG/PNG
    ├── generate_charts_v3.py                  # 重新生成三期 fig5..fig8 SVG/PNG
    └── privacy_audit.py                       # 全仓零容忍隐私与敏感凭据扫描脚本
```

---

## 七、一键离线复现指南

### 1. 零 API 费用：100% 离线复现一～三期与五期全部验算、统计 p 值、图表与插件测试

```bash
# 1) 验证一/二/三期全部 Ground Truth 与自动化代码/算法评测器（v2/v3 数学验算需 sympy）
python benchmarks/v1/verify_ground_truth.py
python benchmarks/v2/verify_gt_v2.py
python benchmarks/v3/verify_gt_v3.py
python benchmarks/v3/grade_f3_code_1.py --self-test
python benchmarks/v3/grade_f3_algo_1.py --self-test

# 2) 校验全部预注册与预揭盲 SHA-256 锁盘，100% 离线复现一～三期 370 场统计检验与 p 值
python analysis/reproduce_stats.py
python analysis/reproduce_stats_v3.py

# 3) 100% 离线复现五期 96 场（DeepSeek / MiniMax / Pooled）全部报表 1～6 与引擎自检
python analysis/stats_v5.py --self-test
python analysis/stats_v5.py data/v5/formal_v5_deepseek_64k_runs.jsonl
python analysis/stats_v5.py data/v5/formal_v5_minimax_64k_runs.jsonl
python analysis/stats_v5.py data/v5/formal_v5_deepseek_64k_runs.jsonl data/v5/formal_v5_minimax_64k_runs.jsonl

# 4) 从脱敏数据重新生成全部 8 张杂志级 SVG/PNG 图表
python scripts/generate_charts.py
python scripts/generate_charts_v3.py

# 5) 运行三期/五期引擎自检、v5 零费用调度检查与 dsh-prompt-zh 全部 38 项单测与真实宿主契约测试（Node 20+）
python runner/metrics_v3.py --self-test
python runner/run_harness_v3.py --self-test
python runner/run_v5.py --self-test
python runner/run_v5.py --dry-run
node --test --test-isolation=none plugin/dsh-prompt-zh/test/prompt-zh.test.mjs

# 6) 运行全仓零容忍隐私与安全自检（应输出 0 告警）
python scripts/privacy_audit.py
```

### 2. 使用自己的 API Key 实跑三期双轨基准（可选）

所有运行器均**仅从标准环境变量读取密钥**（绝不读写本机配置文件或注册表）：

```bash
export DEEPSEEK_API_KEY="your-deepseek-key"
export MINIMAX_API_KEY="your-minimax-key"

# Track 1：先 --dry-run 检查调度队列（零费用），再实跑（自动排除 holdout，加 --include-holdout 启用）
python runner/run_bench_v3.py --stage2-probe --dry-run
python runner/run_bench_v3.py --include-holdout --models deepseek-flash-high --conditions C6_SOTA_v2 --reps 3

# Track 2：实跑 20 步多轮英文工具洗刷与 Plan-Mode 防注入评测
python runner/run_harness_v3.py --models deepseek-flash-high --conditions C6_SOTA_v2 --step-anchor-mode sparse_en_150 --reps 2
```

---

## 八、局限与边界说明

1. **高阶奥数/算法英文先验边界（双模型共有，v3.1 补充）**：三期实证表明，不仅 MiniMax-M4 `xhigh` 在极限奥数组合图论题上会回退英文思维链（`zh_char = 2.2%`），`deepseek-flash-max (192K)` 在 `f3_algo_1` 与 `f3_math_1` 上即使挂载 `C6_SOTA_v2` 亦在开篇 `1.4%～6.2%` 漂回纯英文（`zh_clean = 2.3%～6.6%`）；且剔除截断样本后，中文 CoT 在绝对准确率上并不高于英文（跨期 Task-Level `K=13` `p=0.0635～0.2363`）。因此中文 CoT 应明确定位为有限预算防截断、省 token（跨期 Task-Level `p=0.0049～0.0156`；补充 12 场协议拉平单因子消融证实纯语言仍独立降熵 `-0.2385 bits`）、提升中文审计自然度与多步 Agent 抗漂移的工程工具，而非提高模型绝对推理上限的魔法。
2. **题库天花板、统计推断与单 commit 锁盘边界（v3.1 补充）**：一～三期去重单轮共 14 题（非截断 269 场均分 `9.65`、满分率 `73.6%`），且 `f3_math_1` Q2 与 `f3_algo_1` (b) 题面给出了较强线索；原 20,000 次置换为固定题目内 `run-level` 推断；单次 commit 发布的 SHA-256 锁盘不具外部第三方时间戳效用。上述方法学缺陷已纳入后续 v4 大题库基准的重构规划。
3. **超短压缩与代码草稿默写边界**：中文 CoT 在多数场景下显著省量，但在 MiniMax `v2_hard_zh_1`（压缩至 `14.6K` tok）上观察到跳过 1 项次级派生比值（`9.125 vs 9.625`）的微幅权衡；此外 `C6_SOTA_v2` 仅在创意/闲聊分支禁写 CoT 长草稿，未覆盖精确代码任务，但后续 v4 探针复核表明，代码题中观察到的 CoT 代码块占比偏高主要属于分母效应（中文叙事更精炼导致代码相对占比上升），因此**不建议**在提示词中硬性禁止代码任务于思维链内起草代码。
4. **跨模型不等算力与服务侧隐性上限**：两家 API 的 `effort` 档位与分词颗粒度并不等价；三期 `deepseek-flash-max` 在 `196,608` token 预算下彻底消除了 `finish_reason=length` 截断，但在 `C5` 上捕获 1 次约 `875s` 的服务侧隐性耗时切断空答，说明生产环境对超高思考档位仍需设置合理预算与流式超时保护。
5. **隐私与脱敏说明**：公开发布前已将所有提示模板中的工作区路径规范化为 `/workspace`，移除本地凭据/注册表读取代码，并精简去除超大原始思考正文以将仓库体积控制在数 MB 内（完整保留所有预注册文档、锁盘盲评/盲标文件、白盒 `logprobs` 摘要与十分位轨迹、缓存/token 账本及多步轨迹指标），确保 `reproduce_stats.py`、`reproduce_stats_v3.py` 与 `privacy_audit.py` 100% 离线通过。

---

## License

[MIT License](LICENSE)
