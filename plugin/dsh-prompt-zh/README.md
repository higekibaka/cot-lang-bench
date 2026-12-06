# dsh-prompt-zh

DSH 系统提示词与动态上下文中文汉化插件（当前 `package.json` 版本 `1.3.0`，含 Unreleased / 1.3.x 双模型实证增强），兼容 DSH `0.2.2-rc.1`～`0.2.2-rc.5` 与 `0.2.3-alpha.4+`。

## 核心能力
- **静态提示词汉化**：拦截 `system-prompt/assemble`，将规划模式、顾问工具、智能体团队、PTC 代码规范、MCP / `cua-driver` 及基础工具守则转化为精炼地道的中文，并保持静态 `system` 段逐字节恒定以吃满前缀缓存（Prompt Cache）。
- **解耦式语言规范与尾段反算护栏**：在首部 `deployment:persona-prefix` 与尾部独立段 `dsh-prompt-zh:language` 双锚定中文思维链与输出文风，并附加 25-token 尾段反算核对护栏。
- **按模型家族差异化路由**：在 `agent/pre-step` 阶段按 `modelSelection` / `agent` 自动识别模型家族（`deepseek` / `minimax` / `default`），仅在前缀缓存断点之后的 `time-context` 用户消息通道按需追加轻量 `UserRule`，零前缀缓存损耗。
- **每步动态上下文汉化**：通过全局 + Agent 作用域最外层 `agent/pre-step` 拦截与运行时快照包装，覆盖 `runtime-context`、`agent-instructions`、`skill-catalog`（含 `agy-*` 等扩展技能）、`plan-mode` 切换通知、`time-context` 与 `model-selection` 模型切换通知。
- **无残留启停**：通过 `ctx.effect` 管理原型链包装器与 Agent 作用域监听器的生命周期，插件停用、卸载或 Agent 销毁时自动恢复宿主原始方法描述符并清理监听。

## Unreleased / 1.3.x 实证增强（181 发双模型全双盲实验反哺）

基于一、二期共 181 发双模型（DeepSeek-Flash × MiniMax-M4）全双盲对照实验结论（实验代码、脱敏数据与统计复现见开源仓库 [cot-lang-bench](https://github.com/higekibaka/cot-lang-bench)），本轮落地以下 5 项精准改进：

1. **修复 `time-context` 与 `model-selection` 漏网 Bug**：
   - **根因**：上游 `@deepseek-ai/dsh-time-context`（预设内加载）与 `installModelSelection`（Agent 创建阶段安装）均在全局 `dsh-prompt-zh` 挂载**之后**以 `{ prepend: true }` 注册 `agent/pre-step`，在 Cordis waterfall 中包覆到了本插件外层，导致两者在 `next()` 返回后追加的英文消息绕过汉化。
   - **修复**：除保留全局 `{ global: true, prepend: true }` 兜底外，在 `ctx.agents.list()`、`agent/created` 及 `system-prompt/assemble` 处为每个活跃 Agent 幂等挂载最外层 `agent.ctx.on("agent/pre-step", ..., { prepend: true })`（并在 `agent/disposed` 与插件卸载时彻底清理）；同时兼容 `dsh-v0.2.2-rc.5` 原始快照块、`dsh-v0.2.3-alpha.4` `<system-reminder>` 包裹格式、字符串/多块 `content` 及 `step context: unavailable.`。
2. **按模型家族差异化路由（`detectModelFamily` / `shouldInjectTimeContextLangRule`）**：
   - **`deepseek`（`deepseek-*` 等）**：仅使用静态头尾 `ZH-SysRule`，**关闭** `time-context` 的重复 `UserRule` 追加（仍正常汉化时间信息），保留 99% 首词中文率、0/16 截断与 14/16 稳态保中，同时杜绝 `ZH-UserRule` 下的规则元话语碎碎念与漂移；
   - **`minimax`（`minimax*` / `MiniMax-*` 等）**：保留完整中文静态 `system`（吃约 25% 思考降耗与 86.7% 前缀缓存命中），并**开启** `time-context` 轻量 `UserRule` 追加，在前缀缓存断点之后零缓存损耗撬动代码与审阅任务切入中文思维链；
   - **`default`（其他或未知模型）**：优雅降级为稳妥的纯静态 `ZH-SysRule`，不在 `time-context` 追加多余 `UserRule`。
3. **拆分并柔化语言规范（解耦“思考语言”与“输出文风”）**：
   - **思考层**：默认全程使用中文进行内部思考（思维链/Reasoning），明确允许代码标识符、报错信息、命令名与数学符号自然保留原文，去除生硬的“严禁使用英文思维链”措辞；
   - **输出层**：独立约束最终回复使用自然、地道的中文表达，避免英文直译腔与非专有英文词汇/动词混入中文句式（如 `sprint/spike` 等）。
4. **静态尾段 `dsh-prompt-zh:language` 补齐 25-token 反算核对护栏**：
   - 固定追加静态句：`输出最终结论前，对关键数值、边界条件、计数与代码修复覆盖点做一次简短反算核对。`
   - 同步移除旧版 Web GUI 替换条目中硬编码的重复标题，确保任何会话下 `dsh-prompt-zh:language` 均独立且唯一落位在静态 `system` 末尾（逐字节恒定，100% 吃前缀缓存），弥补中文 CoT 压缩思考量后尾段细微漏检风险。
5. **严守两项实证禁区**：
   - 严禁自动注入无关多轮热身（二期盲审实证无关热身会产生跨轮语境污染）；
   - 严禁向静态 `system` 写入任何随步数或时间变化的动态字段，确保多轮前缀缓存零失效。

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
