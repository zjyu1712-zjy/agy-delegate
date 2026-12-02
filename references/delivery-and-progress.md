# 结构化交付与流式进度

只在任务需要统一报告、明确文件交付，或需要观察长任务进度时读取。两项能力均可选，继续沿用本次任务的权限、运行限制和实际验收要求。

## 选择交付类型

`--deliverable` 为官方 `--json-schema` 提供固定 schema，并在已有 prompt 后追加对应的交付说明；不扫描个人偏好、读取项目规则或扩大授权。它与调用者自定义的 `--json-schema` 互斥。

| 值 | 用途 |
| --- | --- |
| `review` | 完成只读审查，返回具体发现、位置和证据；无发现时说明检查范围。 |
| `code` | 报告授权范围内的实际修改、产物和验证；无需修改时说明依据。 |
| `model-check` | 核查已批准模型的公式、单位、约束和实现对应，不替换假设或启动未授权计算。 |

短问答、仅返回修改正文等任务可不使用这些预设；交付规则与用户要求不匹配时，直接使用任务 prompt 或自定义 schema。

报告位于最终 JSON 的 `structured_output`，字段固定如下：

| 字段 | 内容 |
| --- | --- |
| `task_type` | 本次选择的 `review`、`code` 或 `model-check`。 |
| `outcome` | `complete`、`partial` 或 `blocked`，说明请求的任务是否完成。 |
| `summary`、`scope` | 非空的结果摘要和实际处理范围。 |
| `findings` | 数组，每项包含非空的 `issue`、`location`、`evidence`、`recommendation`；无发现可为空。 |
| `checks` | 至少一项，每项包含 `name`、`result`、`evidence`；`result` 为 `passed`、`failed` 或 `not_run`，未运行时说明具体原因。 |
| `artifacts` | 实际交付文件数组，每项包含非空的 `path`、`description`；纯文本审查或有依据的无改动结果可为空。 |
| `limitations` | 实质性未解决或未核实事项的字符串数组；没有此类事项时为空，不为填表添加套话。 |

包装器检查字段、类型、枚举和非空证据字段，并检查所报产物。缺字段、空证据、产物检查失败，以及 `outcome=partial` 或 `blocked` 都导致非零退出，即使 CLI 本身返回 `SUCCESS`。

证据字段非空不等于证据真实。`checks` 中的 `failed` 或 `not_run` 不自动导致包装器失败：发现失败可能正是审查结果；是否满足任务要求仍需 Codex 判断。必要工作未完成时应如实报告 `partial` 或 `blocked`。包装器不执行报告中提到的测试，通过检查后的命名记录仍为 `pending`。

## 文件交付检查

- `--artifact-root` 可重复，指定所报产物允许位于的目录；目录必须已存在。省略时默认只允许工作目录，显式传入时**替换默认范围**，如还需允许工作目录，须一并列出。
- `--expect-artifact` 可重复，指定必须交付的普通文件；文件不仅要存在，还必须列入报告的 `artifacts`。
- 这两个选项都需要 `--deliverable`。选项路径与报告中的相对文件路径均按 `--workdir` 解析。检查使用解析符号链接后的真实路径，不能用链接指向允许目录之外。
- 工作目录与允许的产物目录在调用前确定；执行中若目录被符号链接替换、解析位置发生变化，检查会失败，不将新的目标位置当作允许范围。
- 包装器只检查报告列出的文件及显式必交文件，不创建文件，也不授予目录写入权限。存在于允许目录内的旧文件也可能通过检查；这不证明文件由本次生成、内容正确或报告列全了所有改动。Codex 仍需核对基线、`git diff` 和实际交付。

示例中的输出目录需已存在，prompt 应明确只读材料、允许写入范围和具体交付要求：

```bash
python3 ~/.codex/skills/agy-delegate/scripts/run_agy.py \
  --workdir /absolute/project --mode auto --sandbox \
  --deliverable code \
  --artifact-root /absolute/project/output \
  --expect-artifact output/result.py \
  --prompt-file /absolute/task.txt
```

若任务还修改 `src/` 等目录中的文件，应让报告列出实际产物，并明确提供相应允许目录；产物目录检查不是整个工作区的写入白名单或隔离机制。

## 流式进度与恢复

`--progress` 显式选择官方 `--output-format stream-json`。包装器将实际收到的步骤类别、工具名和状态简短写入 stderr，不输出工具参数、结果正文或推理内容，不按时间伪造进度。CLI 原始 stderr 继续实时透出；stdout 仍只输出最终七字段的单行 JSON。省略 `--progress` 时保持原来的 `--output-format json` 行为。

```bash
python3 ~/.codex/skills/agy-delegate/scripts/run_agy.py \
  --workdir /absolute/project --mode plan \
  --deliverable review --progress \
  --task parser-review --task-summary '只读审查解析器，返回位置、证据和建议' \
  --prompt-file /absolute/review.txt --print-timeout 10m
```

- 收到有效 `init` 事件后立即获得会话 ID；命名任务会将其写入同一份最新记录，状态仍为 `RUNNING`。未使用命名任务时不保存记录。
- 必须收到最终 `result` 并检查 CLI 退出码，才可判断调用结果。未知事件类型可忽略，但不能替代最终结果；只有进度、没有最终结果属于失败。
- 超时、SIGINT 或 SIGTERM 中断时保留已经收到的会话 ID；未取得 ID 时不能凭空恢复，也不自动新开任务或重试。已有 ID 仅提供续接依据，不保证远端任务已停止。
- 强制终止后记录可能保留 `RUNNING`，它只是最后已知状态，不能证明服务器仍在运行或已经停止。续聊前先检查实际任务与文件状态，再使用同一工作目录下的 `--resume-task`；用法见 [执行边界与续聊记录](execution-and-records.md)。

整个过程只更新命名任务的一份小 JSON，沿用一个空锁文件；不保存事件日志、完整 prompt、响应正文或 stderr。

事件格式与结构化输出依据 [Antigravity 官方无头模式文档](https://antigravity.google/docs/cli/headless/)，本机 `agy 1.5.21` 已验证 `init`、`step_update`、`result` 流程。
