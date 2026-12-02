# 执行边界、已有改动与轻量续聊

只在任务涉及本机工具、文件改动或命名续聊时读取。任务说明由 Codex 筛选和组织，脚本不推断模型运行许可、计算规模或文件授权。

## 执行前后的文件与环境检查

1. 明确工作目录、目标文件与输出位置，采用项目已有的解释器和运行约定。只在执行 PPT Master 时使用其专用 Python。不要修改全局软件源、系统 Python 或安装依赖来扩大当前任务。
2. 将必要的运行限制写入 prompt，例如仅静态核查、一次已批准的小样本检查、不得在本机启动某题求解器、用户约定的时限或并发上限。`--print-timeout` 限制此次 CLI 等待，不等于 CPU/内存/所有后代进程的硬限制。
3. 对 Git 项目，读取 `git status --porcelain=v1`，检查目标及相邻受影响文件的 `git diff -- <paths>` 与 `git diff --cached -- <paths>`。区分已暂存、未暂存和未跟踪文件。仅对需要保护的已有工作保留必要的临时副本/差异，不复制整个仓库或制造持久报告。
4. 目标本身已有用户改动时，沿用已授权的编辑范围，在当前内容基础上修改；用调用前后的内容核对本次增量。无关改动不得重置、清理、提交、暂存或回滚。若并行操作会编辑同一文件，先采用合适的隔离副本或协调执行，不能依靠事后差异推断谁写了什么。
5. 非 Git 的论文/PPT/表格等，优先保留输入原件并输出到明确的新文件。只有用户已授权覆盖时才覆盖，并先保留必要的临时基线。
6. 完成或失败后都核对实际状态、写入范围和适用的测试；不能因 CLI 失败就假定没有修改。发现越界变化时停止继续修改并报告具体文件，不自动执行 `git reset`、`checkout`、`restore`、`clean` 或用旧副本覆盖，避免抹去并行变化。

## 指定文件的变化检测

```bash
python3 ~/.codex/skills/agy-delegate/scripts/run_agy.py \
  --workdir /absolute/project --mode auto --sandbox \
  --protect-file data/raw.csv --protect-file notes/user-draft.md \
  --prompt-file /absolute/task.txt
```

`--protect-file` 可重复，路径相对工作目录。只针对普通文件检查内容指纹与权限位，不自动扫描目录；可以指定尚不存在的文件以检测意外创建，其父目录必须已存在。符号链接或其他非普通文件不作为初始保护对象。

调用前记录指纹，完成、CLI 失败、超时或中断后再检查；内容/权限变化、删除、创建或无法核验均使包装器非零退出。原始 CLI 状态可能仍为 `SUCCESS`，应同时检查包装器退出码与 `error`。检测不会阻止写入，不保留文件内容、不自动恢复，也无法发现两次检查之间发生又被撤销的修改。对必须不被写入的资料，应配合真实隔离/权限措施；不要把允许修改的目标文件加入保护列表。

## 创建与续接子任务

短任务继续直接使用 prompt，不产生记录。需要跨次续接时，选择稳定、具体的任务名及不含敏感内容的短摘要（最多 400 字符）：

```bash
python3 ~/.codex/skills/agy-delegate/scripts/run_agy.py \
  --workdir /absolute/project --mode plan \
  --task parser-review --task-summary '只读核查解析器的边界条件，返回证据与建议' \
  --prompt-file /absolute/review.txt

python3 ~/.codex/skills/agy-delegate/scripts/run_agy.py \
  --workdir /absolute/project --mode plan \
  --resume-task parser-review \
  --prompt '继续保持只读，补充上一结论的具体证据；直接返回结果，不修改文件。'
```

- 规范化后的 `--workdir` 就是记录中的项目身份。不同路径的同名子任务隔离；同一仓库不同子目录也会分开，选定工作目录后保持一致。符号链接形式的同一真实目录归为同一身份。
- 新建时必须给摘要，已有同名记录则报错。续聊必须找到匹配工作目录和任务名且含有效会话 ID 的记录；不选择“最近的会话”，不覆盖坏记录，也不静默启动新会话。
- `--conversation` 仍可直接使用，但不享受命名记录的项目匹配检查，Codex 要自行确认其来源；不能与 `--task` / `--resume-task` 同用。
- 默认目录为 `~/.codex/agy-delegate/tasks/`。可用 `--records-dir` 指向专用记录目录或项目已有的合适元数据目录；其相对路径以启动包装器的目录为准。续聊与查询必须使用同一个记录目录。不要把记录目录当作默认上下文交给 Antigravity。
- 每个子任务只保留最新 JSON，另有空锁文件用于防止同时写同一记录；不生成逐轮日志。存储摘要、工作目录、会话 ID、请求的模型/模式、CLI 状态、包装器退出码、验收状态、时间及显式产物路径；不保存完整 prompt、响应、stderr 或文件内容。省略模型时只记录未指定，不能声称知道 CLI 实际默认模型。
- 每次调用将验收状态设为 `pending`，即使 CLI 返回 `SUCCESS`。失败时保留已有有效 ID 以供检查；若没有 ID 则不能续接。上次处于 `RUNNING`、超时或失败时，先检查实际文件和任务状态再决定下一步，不自动重跑。

长任务或需要中断恢复的命名任务可加 `--progress`：收到官方初始化事件后立即把会话 ID 写入同一份记录，仍标记 `RUNNING`；不保存事件日志。超时、SIGINT 或 SIGTERM 时保留已知 ID。强制终止后留下的 `RUNNING` 仅表示最后已知状态，不能证明服务器仍在运行或已经停止。检查现场后再续接；事件与结果约定见 [结构化交付与流式进度](delivery-and-progress.md)。

## 查询与记录验收

```bash
python3 ~/.codex/skills/agy-delegate/scripts/task_records.py list \
  --workdir /absolute/project

python3 ~/.codex/skills/agy-delegate/scripts/task_records.py show \
  --workdir /absolute/project --task-key parser-review

python3 ~/.codex/skills/agy-delegate/scripts/task_records.py mark \
  --workdir /absolute/project --task-key parser-review \
  --review-status complete
```

`list` 只列当前项目摘要，`show` 读取一份记录；两者不会创建缺失的目录。`mark` 仅由 Codex 在实际验收后调用，状态为 `complete`、`needs-work` 或 `pending`。需要记录产物时加可重复的 `--artifact /absolute/existing-output`，只记录已存在路径，不复制文件。项目与任务不变时可有限续聊，续聊后重新验收。

记录损坏、同任务正在运行或保存失败会明确报错。先处理实际状态，不通过删除锁文件、猜会话 ID、改目录或重试掩盖问题。状态记录不是权限授权，也不是任务已完成的证据。
