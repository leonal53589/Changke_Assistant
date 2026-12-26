# 命令行工作流

在项目根目录执行以下命令。Windows 可将 `python3` 换成 `.\.venv\Scripts\python.exe`。示例中的数字是虚构的，请按本机任务编号替换。若使用自定义下载目录，涉及作业或账号的命令请加同一个 `--dir` 参数，路径指向包含「待办作业」的下载目录。这些命令都不会提交作业。

## 先看本地状态

```bash
python3 main.py --status
python3 main.py --status 12-34 --account 7 --json
```

`--status` 只读本地待办和队列索引。它不会登录、同步、调用 AI 或启动队列。省略任务编号时显示全部本地任务，包括已归档的任务。下载目录内仅有一个账号时可省略 `--account`。请使用本地「待办作业」下的数字目录名，通常与学号不同。若找到多个下载目录，请用 `--dir` 指定。自定义下载目录也可以通过 `CHANGKE_DOWNLOAD_DIR` 设置。

## 配置隔离实验

以下命令只接受可选的 `--lab-image` 和 `--json`，无需登录或调用模型。按需选择一行。

```bash
python3 main.py --check-lab --json
python3 main.py --check-lab --lab-image local-python --json
python3 main.py --prepare-lab --lab-image changke-student-lab:1.7 --json
```

- `--check-lab` 只检查本机环境。`local-python` 仅供 [Linux 标准库任务](local-python.md)。省略名称时先使用环境变量 `CHANGKE_LAB_IMAGE`，为空则检查标准容器镜像。
- `--prepare-lab` 在缺少标准镜像时联网构建，指定自定义镜像或 `local-python` 时只检测。与批量生成用的 `--prepare` 分开使用。
- 这两条命令不会改变账号设置。开始生成前，在「AI 设置」启用[实验环境](lab.md)，或设置 `CHANGKE_LAB_IMAGE`。已保存的账号设置优先，包括主动关闭。要允许额外的修复请求，在「隔离实验与自动修复」设置 1 或 2 次并保存。

## 同步和生成

以下列出几种独立用法。选择自己要用的一种引擎。测试和生成都会实际请求模型，可能消耗额度。

```bash
python3 main.py --todos --json
python3 main.py --test-engine --engine antigravity --model gemini-helium --effort high --json
python3 main.py --generate 12-34 --engine antigravity --model gemini-helium --effort high --json
python3 main.py --generate 12-34 --engine deepseek --model deepseek-flash --effort high --json
python3 main.py --generate 12-34 --engine gemini --model gemini-3.8-flash --effort medium
python3 main.py --generate 12-34 --engine codex --feedback "补充实验误差分析"
python3 main.py --test-engine --engine api --model vendor/chat --effort high --json
```

- `--todos` 只同步待办、作业附件和相关课件，不调用模型。同步和生成都可能需要在浏览器登录畅课。
- `--generate` 操作单个已同步任务。本次显式指定的 `--engine` 优先，其次是本题专属引擎，再按工作台设置选择。仅传 `--effort` 会保留所选模型，仅传 `--model` 使用该引擎的新模型和模型默认强度。命令行选项不会改写工作台配置。
- 智能路由只在已勾选的引擎中选择一次。需要临时调整模型或强度且路由允许多个引擎时，请同时传 `--engine`，已有单题专属引擎的单题生成除外。未开启路由、全局引擎关闭且没有本题选择时，保留旧版 `--model` 指定 Codex 型号的用法。
- 兼容 API 可用 `--engine api` 指定。请在环境中配置 `CHANGKE_AI_BASE_URL`、服务所需的 `CHANGKE_AI_KEY` 及模型名。模型也可以通过 `CHANGKE_AI_MODEL` 指定。只有确认服务支持 `reasoning_effort` 时才传 `--effort`。
- `--prepare` 会同步并批量生成符合条件的任务，可能产生多次推理费用。它不接受下载页的课程筛选参数。若存在单题专属模型，批量覆盖模型或强度时请明确提供 `--engine`，该批次将统一使用这个引擎。
- [Antigravity CLI](antigravity.md) 使用 `agy`，先执行 `agy login --status` 和 `agy models` 核对登录与可用型号。`--engine gemini` 使用另一个程序 [Gemini CLI](gemini.md)。
- `--test-engine` 用合成题实际请求所选模型并检查 Word 内容，不登录畅课。显式提供 `--account 7` 才会将本次用量记入该已有账号，任务编号为 `probe`。示例中的 `vendor/chat` 需换成服务提供的模型标识。
- 需要[图片处理](vision.md)时可用原生图片或本地 OCR。已经人工转录并核对全部图片时，使用 `--generate 12-34 --confirm-transcription --feedback "转录内容"`。命令行参数可能写入终端历史，请勿填写密钥或敏感资料。

## 继续或复用

```bash
python3 main.py --resume 12-34 --json
python3 main.py --reuse 12-34 --feedback "沿用实测数据，在结论中解释异常值" --json
```

`resumable` 为真时可继续未完成任务。`can_reuse` 为真时可复用已验证的实验结果重新写报告。这两个操作都会核对最新作业和输入，仍可能调用原模型。它们沿用队列中的模型和强度，不接受 `--engine`、`--model` 或 `--effort`。`--resume` 保留原先要求，只有 `--reuse` 可追加写作意见。模型凭据需在本次运行环境中可用。

若进程异常退出，离线查询仍可能显示上次保存的 `running`。此时可以直接执行 `--resume 12-34`。助手取得工作流锁后会处理上次中断的任务，若另一个进程仍在执行，则不会重复运行。

## 查询用量与设置单价

```bash
python3 main.py --usage --account 7 --json
python3 main.py --usage 12-34 --account 7 --json
python3 main.py --usage probe --account 7 --json
```

查询只读本机用量。按引擎和型号设置每百万输入与输出 Token 的人民币单价时，使用 `--usage` 配合 `--engine`、`--model`、`--input-price` 和 `--output-price`，不指定任务编号。新单价会用于重新估算已有记录。`--clear-price` 可清除单价并保留用量。详见[计费示例与统计范围](usage.md)。

## 脚本读取结果

`--json` 输出一行 JSON。作业状态省略进度日志、账号、课程名、题目、路径、文件名、反馈和模型标签。下例展示一次离线查询的结果。

```json
{"ok":true,"action":"status","tasks":[{"id":"12-34","type":"homework","status":"generated","job_status":"done","stage":"已完成","attempt":2,"resumable":false,"can_reuse":true,"verification":{"passed":3,"total":3,"report":"passed"}}]}
```

`status` 表示作业状态，`job_status` 表示生成进度。再次修改时，原有交付件可能仍处于 `generated`，这时应同时查看队列状态。队列可能为 `queued`、`running`、`paused`、`failed`、`done` 或 `stale`，未入队则为 `null`。`stage` 是当前或中断阶段。`attempt` 统计任务开始或继续的次数。

有[验证记录](verification.md)时，`verification` 给出最近一次实验的通过组数 `passed`、总组数 `total` 和报告检查 `report`。`report` 可为 `passed`、`failed`、`unmatched` 或 `null`。没有记录或组数为零时，不能据此认定数值验证通过。

环境命令的 `lab` 包含运行时、镜像、可用命令和模块等明细。用量命令的 `usage` 包含模型名、任务编号、Token 和费用估算。公开分享前请自行核对。

退出码 0 表示命令成功，查询本身成功不代表作业已完成。退出码 2 表示参数有误。退出码 1 表示处理失败或未完成，查看 `error` 字段。查询可能返回 `directory_required`、`account_required`、`index_not_found`、`invalid_index`、`task_not_found`、`usage_incomplete` 或 `usage_not_found`。环境不可用时返回 `lab_unavailable`。处理时若返回 `incomplete`，请按任务检查状态。若返回 `operation_failed`，请在工作台查看详细原因。
