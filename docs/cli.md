# 命令行工作流

在项目根目录执行以下命令。Windows 可将 `python3` 换成 `py`。示例中的数字是虚构的，请按本机任务编号替换。若使用自定义下载目录，请为每条命令加上同一个 `--dir` 参数，路径指向包含「待办作业」的下载目录。

## 先看本地状态

```bash
python3 main.py --status
python3 main.py --status 12-34 --account 7 --json
```

`--status` 只读本地待办和队列索引。它不会登录、同步、调用 AI 或启动队列。省略任务编号时显示全部本地任务，包括已归档的任务。下载目录内仅有一个账号时可省略 `--account`。请使用本地「待办作业」下的数字目录名，通常与学号不同。若找到多个下载目录，请用 `--dir` 指定。自定义下载目录也可以通过 `CHANGKE_DOWNLOAD_DIR` 设置。

## 同步和生成

```bash
python3 main.py --todos --json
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
- `--test-engine` 用合成题实际请求所选模型并检查 Word 内容，不登录畅课。示例中的 `vendor/chat` 需换成服务提供的模型标识。
- 需要[图片处理](vision.md)时可用原生图片或本地 OCR。已经人工转录并核对全部图片时，使用 `--generate 12-34 --confirm-transcription --feedback "转录内容"`。命令行参数可能写入终端历史，请勿填写密钥或敏感资料。

## 继续或复用

```bash
python3 main.py --resume 12-34 --json
python3 main.py --reuse 12-34 --feedback "沿用实测数据，在结论中解释异常值" --json
```

`resumable` 为真时可继续未完成任务。`can_reuse` 为真时可复用已验证的实验结果重新写报告。这两个操作都会核对最新作业和输入，仍可能调用原模型。它们沿用队列中的模型和强度，不接受 `--engine`、`--model` 或 `--effort`。`--resume` 保留原先要求，只有 `--reuse` 可追加写作意见。模型凭据需在本次运行环境中可用。

若进程异常退出，离线查询仍可能显示上次保存的 `running`。此时可以直接执行 `--resume 12-34`。助手取得工作流锁后会处理上次中断的任务，若另一个进程仍在执行，则不会重复运行。

以上命令都不会提交作业。

## 脚本读取结果

`--json` 仅输出一行 JSON，省略进度、账号、课程名、题目、路径、文件名、反馈、模型标签和运行日志。下例展示一次离线查询的结果。

```json
{"ok":true,"action":"status","tasks":[{"id":"12-34","type":"homework","status":"generated","job_status":"paused","stage":"执行实验","attempt":2,"resumable":true,"can_reuse":true}]}
```

`status` 表示作业状态，`job_status` 表示生成进度。再次修改时，原有交付件可能仍处于 `generated`，这时应同时查看队列状态。队列可能为 `queued`、`running`、`paused`、`failed`、`done` 或 `stale`，未入队则为 `null`。`stage` 是当前或中断阶段。`attempt` 统计任务开始或继续的次数。

退出码 0 表示命令成功，查询本身成功不代表作业已完成。退出码 2 表示参数有误。退出码 1 表示处理失败或未完成，查看 `error` 字段。查询可能返回 `directory_required`、`account_required`、`index_not_found`、`invalid_index` 或 `task_not_found`。处理时若返回 `incomplete`，请按任务检查状态。若返回 `operation_failed`，请在工作台查看详细原因。
