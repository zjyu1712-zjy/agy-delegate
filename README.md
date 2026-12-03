# agy-delegate

在 Codex 中，通过官方 Antigravity CLI（`agy`）的无头模式委派边界明确的子任务。适合独立代码审查、方案比较、已批准模型的实现核查，以及授权范围内的文件修改。

这是个人使用的 Codex Skill 和轻量 Python 包装器，不是 Antigravity 官方项目。已在 macOS、`agy 1.5.21` 环境验证无头调用、结构化交付和流式续聊。

## 能做什么

- 由 Codex 把本次相关的偏好、项目规则、执行边界、交付物和验收条件整理成任务说明。
- 使用 `plan` 做只读分析，使用 `auto --sandbox` 执行已授权的修改。
- 保留 CLI 的 JSON 结果和 stderr 提示，区分调用成功与任务实际完成。
- 按需要求结构化审查、代码修改或建模核查报告，检查证据字段和指定文件交付。
- 按需显示真实步骤进度，并尽早保存命名任务的会话 ID，便于中断后核对与续接。
- 对指定文件做调用前后变化检测，帮助发现已有内容被意外修改。
- 按项目工作目录和子任务名保存少量续聊信息，继续同一个 Antigravity 会话。
- 用户要求时只读复盘本机 App 已保存的消息、工具参数、输出与 `thinking` 中间文本，不发送新消息。

普通简单问答和无需委派的本地小改动不自动调用 `agy`。每次调用应是一个完整子任务，不把它用作高频轮询或外部 agent 循环中的原始模型代理。

## 安装与准备

委派任务需要已安装 Codex、Git、Python 3，以及已登录的官方 Antigravity CLI。只读复盘入口只需要 Python 3 和本机 App 保存的数据。脚本只使用标准库；记录模块使用 `fcntl`，Windows 目前需要另行适配。

先按 [Antigravity 官方文档](https://antigravity.google/docs/cli/headless/)安装并完成登录，然后检查：

```bash
which agy
agy --version
agy models
agy -p "Reply with exactly: ok" --output-format json
```

在 Codex 中执行这些命令需要请求沙箱外运行，以访问网络和 macOS Keychain。若未安装或未登录，先解决对应问题。

在新环境中，可以用 Git 克隆这个公开仓库：

```bash
git clone https://github.com/zjyu1712-zjy/agy-delegate.git "$HOME/.codex/skills/agy-delegate"
```

目标目录需不存在。已有安装时先比较并保留本地改动，再同步所需文件，不要直接覆盖；当前作者本机已经安装，无需重复克隆。

本 Skill 包含个人约定，包括 `humanizer-zh`、Kiterlin 版论文去防御规则、建模分工和 PPT Master 专用解释器路径。用于其他机器或账号时，应先检查 [SKILL.md](SKILL.md) 中的本机配置。包装器不会安装这些技能或自动读取个人规则；由 Codex 筛选并写入本次 prompt。

## 在 Codex 中使用

直接输入：

```text
$agy-delegate 对当前项目的解析器做一次只读独立审查，返回问题位置、证据和建议，禁止修改文件。
```

需要实际修改时，明确目标和范围：

```text
$agy-delegate 只修复 src/parser.py 中已确认的边界问题，保留现有改动，运行相关最小测试并报告结果。
```

Codex 会选择适用的模式、组织任务说明，并检查返回结果。细节见 [任务说明与验收模板](references/task-brief.md)。

## 直接运行包装脚本

下面的 `/absolute/project`、文件路径和任务文本均需替换为实际值。直接运行脚本时，由调用者提供完整的规则与边界。

```bash
python3 ~/.codex/skills/agy-delegate/scripts/run_agy.py \
  --workdir /absolute/project --mode plan \
  --prompt '只读审查 src/parser.py，禁止修改文件。本轮返回实际发现、证据与未验证项，不只返回审查计划。'
```

多行任务优先放入 UTF-8 文件：

```bash
python3 ~/.codex/skills/agy-delegate/scripts/run_agy.py \
  --workdir /absolute/project --mode auto --sandbox \
  --prompt-file /absolute/task.txt \
  --protect-file data/raw.csv \
  --print-timeout 10m
```

也可以通过 stdin 输入。模型使用当前账号的 `agy models` 输出中的真实 slug，通过 `--model` 指定；省略时沿用 CLI 当前默认模型。

| 模式 | 默认 slash 行为 | 用途 |
| --- | --- | --- |
| `plan`，也是脚本默认模式 | 允许展开，让 CLI 内部 `/plan` 生效 | 只读分析、审查、在响应中给出修改稿 |
| `auto` | 禁用 slash commands | 已授权的文件修改与工具执行；包装器要求 `--sandbox` |
| `accept-edits` | 禁用 slash commands | 需要该编辑模式时使用；包装器同样要求 `--sandbox` |

`--enable-slash-commands` 和 `--disable-slash-commands` 可显式覆盖默认值。允许展开会启用整个 slash command/skill 解析机制，并非只放行 `/plan`。在已验证的 `agy 1.5.21` 中，显式组合 `plan` 与禁用 slash 会导致原生 plan 不生效。

完整参数可查看：

```bash
python3 ~/.codex/skills/agy-delegate/scripts/run_agy.py --help
```

## 只读复盘已有 App 会话

```text
$agy-delegate 只读复盘 Antigravity App 中名为“会话标题”的已有会话，结合工具参数、输出和已保存的 thinking，整理关键决定与遗漏项，不新增消息、不打断任务。
```

独立入口不会启动 `agy`，不需要网络或 Keychain，也不保存内容日志：

```bash
python3 ~/.codex/skills/agy-delegate/scripts/read_app_session.py list
python3 ~/.codex/skills/agy-delegate/scripts/read_app_session.py trace \
  --conversation CONVERSATION_UUID --start-step 0 --limit 20 \
  --fields content,tool_calls,thinking,error

python3 ~/.codex/skills/agy-delegate/scripts/read_app_session.py output \
  --conversation CONVERSATION_UUID --step 21 --offset 0 --max-chars 24000
```

已验证 Antigravity App 2.37.0 的本地日志格式。`trace` 优先读取现有 `transcript_full.jsonl`，缺失时读取 `transcript.jsonl`；按步骤和字符预算分页，保留源截断提示。默认字段不含 `thinking`，需要时如上显式选入。`output` 按字符偏移读取指定步骤的现存输出文件；原有 `read` 仍可读取搜索索引。

这些是保存的过程记录，不保证完整内部推理或全部原始输出。闲置状态不等于任务验收通过，历史 `RUNNING` 也不代表实时状态。读取遇到活跃会话、数据库日志或源变化会退出，不恢复任务、不生成缺失日志。详细字段、分页和边界见 [只读复盘说明](references/app-session-review.md)。

## 结构化交付与进度

需要统一报告时，使用 `--deliverable review|code|model-check`。包装器追加对应的报告要求，并检查 `structured_output` 的结构、非空证据字段和报告中列出的产物；`partial`、`blocked` 或检查失败会非零退出。它与自定义的 `--json-schema` 互斥，简单问答无需启用。

文件交付可加 `--expect-artifact` 指定必交文件，以及 `--artifact-root` 限定所报产物目录；这两个选项都可重复且需要 `--deliverable`。默认允许工作目录，显式目录会替换默认值，且目录需已存在。检查只确认所报文件的存在与真实路径范围，不证明其由本次生成，也不检查所有未报告的改动。

长任务可加 `--progress`，通过官方 `stream-json` 显示简短步骤并保留原始 stderr；stdout 仍然只输出最终单行 JSON。命名任务会在收到初始化事件的会话 ID 后立即更新记录，不保存事件日志。详细格式、检查边界和示例见 [结构化交付与流式进度](references/delivery-and-progress.md)。

## 文件保护与执行边界

`--protect-file` 可重复，路径相对 `--workdir`。它检查普通文件的内容与权限位；也可检查原本不存在的文件是否被创建，其父目录必须存在。允许修改的目标不要加入保护列表。

**这是一种前后变化检测，不是写入拦截、备份或自动恢复。** 检测到变化、删除或无法核验时，包装器非零退出，但不会回滚文件。Git 中已有的工作区和暂存区改动仍需由 Codex 保留基线、检查增量。

`plan` 不是操作系统级只读隔离；`--add-dir` 也不保证目录只读。`auto --sandbox` 不自动授权扩大计算规模、运行全年模型或安装依赖。执行前要明确解释器、允许运行的范围和写入边界。

`--dangerously-skip-permissions` 从不默认启用，仅在用户当次明确要求并授权时传入。更多说明见 [执行边界与已有改动保护](references/execution-and-records.md)。

## 轻量续聊记录

首次创建一个命名子任务：

```bash
python3 ~/.codex/skills/agy-delegate/scripts/run_agy.py \
  --workdir /absolute/project --mode plan \
  --deliverable review --progress \
  --task parser-review --task-summary '只读核查解析器边界条件，返回证据与建议' \
  --prompt-file /absolute/review.txt
```

在同一工作目录续接：

```bash
python3 ~/.codex/skills/agy-delegate/scripts/run_agy.py \
  --workdir /absolute/project --mode plan \
  --deliverable review --progress \
  --resume-task parser-review \
  --prompt '继续保持只读，补充上一结论的最小复现步骤和证据。'
```

记录按规范化后的工作目录与任务名隔离，不会猜选最近会话，也不会覆盖已有同名任务。不同子目录会被视为不同的记录项目；续聊时保持工作目录一致。

默认保存在 `~/.codex/agy-delegate/tasks/`。每个子任务一份最新 JSON 和一个空锁文件，不保存完整 prompt、响应、stderr 或逐轮日志。未指定命名任务就不落盘；可用 `--records-dir` 指定其他记录目录。

使用 `--progress` 时，超时或中断会保留已收到的会话 ID；未取得 ID 则不能续接。强制终止后残留的 `RUNNING` 只是最后已知状态，续聊前仍需核对实际任务与文件状态，不自动重试。

查询或在实际验收后标记状态：

```bash
python3 ~/.codex/skills/agy-delegate/scripts/task_records.py list \
  --workdir /absolute/project

python3 ~/.codex/skills/agy-delegate/scripts/task_records.py show \
  --workdir /absolute/project --task-key parser-review

python3 ~/.codex/skills/agy-delegate/scripts/task_records.py mark \
  --workdir /absolute/project --task-key parser-review \
  --review-status complete
```

CLI 返回 `SUCCESS` 后，记录中的验收状态仍为 `pending`。只有检查实际交付后才标记 `complete`；有缺口则使用 `needs-work`。`mark` 可用 `--artifact` 记录已存在的产物路径。使用自定义记录目录时，查询、标记和续聊都应传入同一个 `--records-dir`。

## 如何判断是否成功

stdout 返回一行 JSON，保留 `status`、`conversation_id`、`response`、`structured_output`、`usage`、`duration_seconds` 和 `error`。stderr 保留鉴权、Keychain、权限软拒绝等提示。

同时检查包装器退出码、JSON、stderr 和实际交付。权限 soft-deny 可能伴随 `SUCCESS`；交付检查、文件保护或记录保存失败也可能发生在 CLI 成功之后。报告中的检查失败或未运行需要结合任务要求判断，包装器不代替实质验收。不要只看 `status`，更不能据此自动标记任务已完成。

## 验证

在仓库根目录运行标准库回归测试：

```bash
python3 -B -m unittest discover -s tests -v
```

2026-12-02 已用合成材料完成两轮真实只读测试：结构化建模核查通过，运行中提前保存了会话 ID，后续调用沿用同一 ID 并正确延续上下文，保护文件未变。中断、超时、无最终结果及产物路径边界另由本地测试覆盖。

2026-12-03 已在 App 2.37.0 的一条已结束会话上验证本地复盘：119 个保存步骤与数据库一致，工具参数、结果及独立输出文件可核对，`thinking` 可按需读取且默认省略。5 个相关源文件读取前后的哈希及修改时间未变，未发送新消息。回归测试覆盖活动状态拒绝、源变化、过期记录、截断分页、日志回退和异常 Unicode 等情形。

在新环境中仍需核对本机登录和实际调用。测试记录、完整响应和会话 ID 未纳入仓库。

## 文件导航

| 文件 | 用途 |
| --- | --- |
| [SKILL.md](SKILL.md) | Codex 的触发条件、执行规则和本机偏好 |
| [agents/openai.yaml](agents/openai.yaml) | 显示名称、默认提示与自动发现设置 |
| [scripts/run_agy.py](scripts/run_agy.py) | 调用入口、JSON 返回、文件变化检测和命名续聊 |
| [scripts/task_records.py](scripts/task_records.py) | 记录存储、查询与验收标记 |
| [scripts/deliverables.py](scripts/deliverables.py) | 固定交付 schema、报告与产物检查 |
| [scripts/stream_runner.py](scripts/stream_runner.py) | 官方流式事件处理、简短进度和早期会话 ID |
| [scripts/read_app_session.py](scripts/read_app_session.py) | 本地会话索引、过程日志及步骤输出的只读入口 |
| [references/task-brief.md](references/task-brief.md) | 按任务组织上下文、交付与验收要求 |
| [references/execution-and-records.md](references/execution-and-records.md) | 环境限制、已有改动保护和记录细节 |
| [references/delivery-and-progress.md](references/delivery-and-progress.md) | 结构化交付格式、产物范围及流式恢复边界 |
| [references/app-session-review.md](references/app-session-review.md) | 只读复盘的范围、用法和限制 |
| [tests/](tests/) | 可重复执行的本地回归测试 |
