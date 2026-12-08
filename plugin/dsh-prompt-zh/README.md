# dsh-prompt-zh

DSH 系统提示词与动态上下文中文汉化插件（v2.0.0，基于三期双模型白盒实验反哺升级），兼容 DSH `0.2.2-rc.1`～`0.2.2-rc.5` 与 `0.2.3-alpha.4+`。

## 核心能力
- **静态提示词汉化（`C6_SOTA_v2` 逐字节恒定）**：拦截 `system-prompt/assemble`，将规划模式、顾问工具、智能体团队、PTC 代码规范、MCP / `cua-driver` 及基础工具守则转化为精炼地道的中文，并保持静态 `system` 段跨步、跨模型逐字节恒定以吃满 `92%～95%` 前缀缓存（Prompt Cache）。
- **硬锁定中文思维链 + 进展门控有界证伪 + 输出交付契约**：在首部 `deployment:persona-prefix` 恢复高强度负向锁（`严禁使用英文思维链`，显式放行代码标识符、报错原文、命令名、专有协议名与数学符号），并在尾部唯一落位 `dsh-prompt-zh:language`（中段防漂移 + 分场景进展门控有界证伪 + 零草稿残留与高置信反误报输出契约）。
- **步级聚合 `sparse_en_150` 英文工具洗刷稀疏锚点（零历史改写 + 真宿主节流兜底）**：在 `agent/pre-step` 通过真实 DSH `session.seq` + `session.eventAt(s)` O(1) 逆向扫描当前步（自最近一条 `assistant/message` 起，支持嵌套 `event.data.message`、OpenAI `role: "tool"` 与 Anthropic `tool_result` 块）的全部工具输出并合并统计英文字符数与占比；当 `sum_en_chars >= 150 && en_ratio >= 0.60` 时，仅向当前步 `time-context` 消息追加最多 1 条紧凑中文锚点（若 `dsh-time-context` 处于 10 分钟节流窗口而未发出 `time-context`，自动追加 1 条深冻结 `source.kind: "dsh-prompt-zh"` 提醒消息），绝不改写历史消息。
- **三家族差异化路由（消除旧版 `every_step` 膨胀 + v5 密度门控）**：
  - `deepseek` / `default`：首轮（Turn 0）不注入冗余 `user_suffix`，后续仅在触发 `sparse_en_150` 英文工具洗刷时追加稀疏锚点；
  - `minimax`：首轮首步（Turn 1 Step 1 且无前置 `assistant` 轮次）先经 `classifyMinimaxTurn0Density` / `shouldInjectMinimaxTurn0Anchor` 判定 Turn-0 用户输入密度——常规日常中文对话与高中文密度任务（`neutral` / `cjk_dense`，含中文合同审计与多文件中文 SWE 修复）照常注入 1 次紧凑 `MINIMAX_TURN0_USER_RULE`，仅当首轮提示词明确为低中文、高符号/公式/纯算法竞赛规格（`symbol_dense`）时跳过首轮锚点（在 `time-context` 槽位与 10 分钟节流兜底路径保持完全一致）；后续步骤仍仅在 `sparse_en_150` 命中英文工具洗刷时追加稀疏锚点。
- **无残留启停**：通过 `ctx.effect` 管理原型链包装器与 Agent 作用域监听器的生命周期，插件停用、卸载或 Agent 销毁时自动恢复宿主原始方法描述符并清理监听。

## v5 实证反哺升级（CoT-Lang-Bench v5 96-Run）

基于 CoT-Lang-Bench v5 正式 24 题 × 4 臂（96 runs）实证发现，在不改动版本号、保持静态 `system` 跨步跨模型逐字节恒定（零前缀缓存损失）的前提下完成两项定向加固：

1. **MiniMax Turn-0 密度门控路由（`classifyMinimaxTurn0Density` / `shouldInjectMinimaxTurn0Anchor`）**：v5 正式实验发现 MiniMax-M4-High 存在 `+66.7pp` 依从悬崖——`cjk_dense`（中文审计 + 多文件中文 SWE）中文思维链依从率达 `66.7%` 且审计赛道 token 降幅达 `-40.1%`（`p = 0.02344`），而 `symbol_dense`（高密度 LaTeX 数学与纯算法规格）在 Token 0 即 `0/12 (0.0%)` 抗拒中文且强推锚点会带来跨语冲突税（`+81.6%` / 截断）。新路由通过无副作用提取 Turn-0 用户原文（过滤宿主 `runtime-context` / `time-context` / `<system-reminder>` 元数据），在 `symbol_dense` 跳过首轮锚点，同时保证全部日常中文对话、中文审计与多文件 SWE 保持 `injectTurn0Anchor = true`；DeepSeek / `default` 与多步 `sparse_en_150` 洗刷救援逻辑 100% 不变。
2. **静态尾段反 Q2 重算与前缀/符号核对护栏**：针对 v5 Q2/Q4 轨迹中观察到的“二轮复核删项后残留旧汇总计数、漏写编号前缀（如 `D4-`）或截断正负号”问题，在 `dsh-prompt-zh:language` 的 `输出交付契约` 中增补 1 条精炼条款，要求复核增删条目或修订中间值后发稿前重算全部汇总计数/合计并核对编号前缀、正负号与格式契约（同时不禁止代码类思维链草稿）。

## v2.0.0 升级摘要（三期双模型白盒与长程多步实证反哺）

1. **修复 v1.3.x 柔化语言锁导致的双轨退化（H1）**：三期白盒 logprobs 实证显示，v1.3.x 柔化措辞（`默认全程使用中文`）会令首 token 中文概率显著下降并在 20 步英文工具洗刷与未见 holdout 任务上触发 100% 漂移；v2.0 恢复 `严禁使用英文思维链` 同时保留符号/标识符显式放行。
2. **进展门控有界证伪取代死板“限做 1 轮”**：允许在发现真实反例或未闭合疑点时继续深推直至逻辑闭环，闭环即收束；实证在 `deepseek-flash-max`（192K）上实现代码/算法/数学全胜，同时对创意写作与闲聊保持轻思考门控。
3. **步级聚合 `sparse_en_150` 取代旧版 MiniMax `every_step`**：解决单步并发多个小英文工具输出逃逸阈值的盲区，同时消除长程多步场景下 30 次重复提示词膨胀，双模型前缀缓存均维持在 `92%～94%`。

## 1.3.0 双版本兼容说明

- 新旧 Agent Teams 规则并存：rc.1 保留 target / spawn_teammate；rc.2 保留具名智能体、send_message 的 agent 参数、任务领取与重新分配规则。不向原文中没有中断工具的提示词添加 interrupt_agent。
- rc.2 子智能体结果会在父智能体仍在线时自动交付；最后一步若向父智能体发消息，则完成通知省略最终答复。译文保留这两项条件，不强制沿用 rc.1 的手动回报规则。
- 首次运行时快照只介绍当前会话，后续快照明确覆盖旧上下文及摘要中的旧信息；完整保留 system-reminder 标签和清空快照归属。
- 投影包装器透传原始参数，不改写 retained 或 source.sections。rc.2 使用上游结构化去重；rc.1 对已翻译的已提交文本做等价比较，防止普通快照及清空通知重复发出。提案不推进已提交状态。
- 语言规范在系统提示词组装阶段独立补挂并防重，不依赖某条英文尾句能否匹配。
- 新增 dsh-doc 摘要；Office 新摘要按精确原文选择，旧版摘要仍保持旧版语义。docx、pptx、xlsx 摘要已核对，原映射无需改变。旧技能映射保留，仅处理目录里实际存在的技能行。
- 补齐 read 的 sed/head/tail 与行范围说明、web_search 无 web_fetch 分支、grep 无 read 分支，以及 PTC 插入可选 bash 示例后的分段匹配和两种程序格式。

## 取证与验证

上游来源固定核对自 GitHub 标签 `dsh-v0.2.2-rc.2` / `dsh-v0.2.2-rc.5` 与 `dsh-v0.2.3-alpha.4`（运行时投影另取 `rc.1` 对照）。真实提示词、Office 摘要、PTC 生成函数及两版 `RuntimeContextProjection` 源码保存在 [测试夹具](<test/fixtures/upstream-rc2.json>)；[单元测试](<test/prompt-zh.test.mjs>) 完整覆盖上游投影、Cordis `prepend: true` waterfall 乱序复现、三家族差异化路由、解耦语言规范、尾段反算护栏及静态 `system` 逐字节幂等稳定性。

验证命令（Windows 沙盒必须关闭 Node 测试隔离）：

```powershell
node --check index.js
node --check index-v5.js
node --test --test-isolation=none test/prompt-zh.test.mjs
```

真实上游 TypeScript 夹具测试使用 Node 24 的 `stripTypeScriptTypes`，可能输出实验性 API 警告；插件生产入口不依赖该 API。
