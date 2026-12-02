# agy-delegate

在 Codex 中，通过官方 Antigravity CLI（`agy`）的无头模式委派边界明确的子任务。适合独立代码审查、方案比较、已批准模型的实现核查，以及授权范围内的文件修改。

这是个人使用的 Codex Skill 和轻量 Python 包装器，不是 Antigravity 官方项目。已在 macOS、`agy 1.5.21` 环境完成实际调用验证。

## 能做什么

- 由 Codex 把本次相关的偏好、项目规则、执行边界、交付物和验收条件整理成任务说明。
- 使用 `plan` 做只读分析，使用 `auto --sandbox` 执行已授权的修改。
- 保留 CLI 的 JSON 结果和 stderr 提示，区分调用成功与任务实际完成。
- 对指定文件做调用前后变化检测，帮助发现已有内容被意外修改。
- 按项目工作目录和子任务名保存少量续聊信息，继续同一个 Antigravity 会话。

普通简单问答和无需委派的本地小改动不自动调用 `agy`。每次调用应是一个完整子任务，不把它用作高频轮询或外部 agent 循环中的原始模型代理。

## 安装与准备

需要已安装 Codex、Git、Python 3，以及已登录的官方 Antigravity CLI。Python 包装脚本只使用标准库；记录模块使用 `fcntl`，Windows 目前需要另行适配。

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

### 从旧名称升级

本项目原名为 `antigravity-cli`。已有安装需将 `~/.codex/skills/antigravity-cli/` 更名为 `~/.codex/skills/agy-delegate/`，同步新版文件，并将调用入口改为 `$agy-delegate`。

默认续聊目录也改为 `~/.codex/agy-delegate/tasks/`。若此前在 `~/.codex/antigravity-cli/tasks/` 保存过记录，应在没有相关任务运行、且新目录尚不存在时迁移原记录，保持工作目录与任务键不变；新旧目录都存在时先核对，不能直接覆盖。显式使用 `--records-dir` 的记录位置不受改名影响。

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
  --task parser-review --task-summary '只读核查解析器边界条件，返回证据与建议' \
  --prompt-file /absolute/review.txt
```

在同一工作目录续接：

```bash
python3 ~/.codex/skills/agy-delegate/scripts/run_agy.py \
  --workdir /absolute/project --mode plan \
  --resume-task parser-review \
  --prompt '继续保持只读，补充上一结论的最小复现步骤和证据。'
```

记录按规范化后的工作目录与任务名隔离，不会猜选最近会话，也不会覆盖已有同名任务。不同子目录会被视为不同的记录项目；续聊时保持工作目录一致。

默认保存在 `~/.codex/agy-delegate/tasks/`。每个子任务一份最新 JSON 和一个空锁文件，不保存完整 prompt、响应、stderr 或逐轮日志。未指定命名任务就不落盘；可用 `--records-dir` 指定其他记录目录。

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

同时检查包装器退出码、JSON、stderr 和实际交付。权限 soft-deny 可能伴随 `SUCCESS`；文件保护或记录保存失败也可能发生在 CLI 成功之后。不要只看 `status`，更不能据此自动标记任务已完成。

当前版本已验证：Skill 格式校验、21 项记录/文件保护检查、16 项模式参数回归检查，以及真实两轮只读续聊。两轮测试使用同一个会话 ID，正确延续上下文，指定保护的文件未变。测试临时记录和会话内容未纳入仓库。

## 文件导航

| 文件 | 用途 |
| --- | --- |
| [SKILL.md](SKILL.md) | Codex 的触发条件、执行规则和本机偏好 |
| [agents/openai.yaml](agents/openai.yaml) | 显示名称、默认提示与自动发现设置 |
| [scripts/run_agy.py](scripts/run_agy.py) | 无头调用、JSON 返回、文件变化检测和命名续聊 |
| [scripts/task_records.py](scripts/task_records.py) | 记录存储、查询与验收标记 |
| [references/task-brief.md](references/task-brief.md) | 按任务组织上下文、交付与验收要求 |
| [references/execution-and-records.md](references/execution-and-records.md) | 环境限制、已有改动保护和记录细节 |
