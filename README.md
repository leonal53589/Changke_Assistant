# 荔园畅课助手

**1.8.0 公开测试版** · Windows 10/11 x64 · Ubuntu / Debian 桌面 · [MIT](LICENSE)

面向深圳大学学生的非官方荔园畅课桌面助手。查看近期截止的作业、跟踪要求变化、按文件下载资料，也可以用 AI 生成和修改实验报告，查询本人的提交记录。助手仅提供学生个人学习功能，无教师管理功能。

**查待办和下载资料无需配置 AI。新账号默认关闭自动生成。「已生成」表示文件保存在本机。默认启动时，助手不会向畅课上传文件或提交作业。**

[安装与打包](docs/platforms.md) · [数据与隐私](docs/privacy.md) · [更新记录](CHANGELOG.md) · [参与开发](CONTRIBUTING.md) · [安全反馈](SECURITY.md)

[连接 Antigravity CLI](docs/antigravity.md) · [配置实验环境](docs/lab.md) · [查看验证依据](docs/verification.md) · [估算模型费用](docs/usage.md)

![学业总览示例，显示近期截止、日历和课程更新](docs/images/overview.png)

[登录界面](docs/images/login.png) · [课程选择](docs/images/download.png) · [文件清单](docs/images/files.png) · [我的作业](docs/images/board.png) · [AI 设置](docs/images/deepseek.png)

## 安装与启动

如已取得对应版本的安装包，请先[核对 SHA256SUMS](docs/releasing.md#持续集成与校验)。打包版无需另装 Python。使用源码时先完整解压，在项目根目录操作，推荐 Python 3.12。

| 系统 | 桌面环境与登录浏览器 | 启动方式 |
| --- | --- | --- |
| Windows 10/11 x64 | .NET Framework 4.8、[WebView2](https://developer.microsoft.com/microsoft-edge/webview2/)、Edge 或 Chrome | 运行对应版本的安装包或便携目录中的 `ChangkeFetch.exe`。源码用户安装 64 位 Python 3.12 和 Python Launcher 后双击 `scripts\start_windows.bat`，首次启动会联网安装依赖 |
| Ubuntu / Debian | GTK 3、WebKitGTK、Chrome / Edge / Chromium | 在安装包目录执行 `sudo apt install ./实际文件名.deb`，再运行 `changke-fetch`。安装前核对系统架构和 glibc 版本 |

<details>
<summary>Ubuntu 24.04 从源码启动</summary>

```bash
sudo apt install python3-venv python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1 poppler-utils xdg-utils libnotify-bin
/usr/bin/python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 gui_app.py --check-runtime
python3 gui_app.py
```

其他系统的 WebKitGTK 版本、Windows PowerShell 命令、PDF 和 RAR 提取依赖见[平台说明](docs/platforms.md)。

</details>

Windows 的安装、图形界面和本机沙箱兼容性仍需在目标设备上验证。

## 第一次同步

1. 点「统一身份认证登录」，在浏览器弹出的学校认证页面完成登录。共用设备可取消勾选「在此设备保留登录状态」。临时登录仍会在磁盘留下下载文件和作业记录。
2. 打开「学业总览」查看近期截止和月历。默认登录后同步一次，应用打开时每 15 分钟同步，可在「我的作业」关闭「自动同步」。首次同步建立基线，此后记录待办增减、标题或正文变动、附件更新、改期及相关课程的课件变化。
3. 在「提醒设置」开启桌面通知。应用运行期间按截止前 72 小时和 24 小时提醒。希望退出后也收到提醒，可「导出日历」并将 ICS 导入自己的日历。导出文件是当时的快照，遇到改期请重新导出并核对日历。

## 下载资料

| 入口 | 会下载什么 |
| --- | --- |
| 「我的作业」同步 | 作业说明、开放下载的作业附件和相关课程的可读课件。课件按可提取的文件类型和大小筛选，作业附件单独处理，不受课件筛选限制 |
| 「资料下载」 | 按学期、课程名或编号选择课程，指定课件、作业附件或两者，预览文件清单后点「下载所选」 |

文件清单默认只勾选**新增或有更新、大小已知且单个不超过 50 MiB 的常用文档**。安装包、视频、压缩包、大文件和大小未知的文件请按需勾选。筛选列表后请留意底部的已选总数，筛选外的勾选也会保留。平台未开放下载的文件无法勾选，作业必需的附件受限时会暂停生成。

![资料下载的文件选择示例](docs/images/files.png)

两种入口可以复用已核实的下载记录。下载中断后再次选择相同目录，服务器支持时可续传。**旧版本升级后首次同步可能重新下载部分文件**，旧清单缺少账号或文件版本等校验信息。升级前请退出旧版并保留原目录和清单。

## 生成、修改与提交作业

1. 打开「我的作业」选中题目。在「作业要求」查看步骤、格式和缺失提示。助手在本机从题目和至多两份小型指导附件中摘取要求，可能漏掉扫描件、表格或例外条款，请对照原文。
2. 在「实验材料」添加 CSV、XLSX、源码、日志、Notebook、截图或已有报告，也可以导入工程目录。导入时保存副本，保留工程相对路径。以后在原目录修改过文件，请重新导入。移除只解除关联。XLSX 预览和模型输入仅提取可见的原始值和单元格坐标，跳过隐藏表、隐藏行列及公式。请将公式结果另存为数值后再导入。
3. 在「AI 设置」保存默认引擎、模型和推理强度。「测试连接」使用合成数据生成 Word 报告，会实际调用模型并可能消耗额度。只想调整一份作业时，点该题上方的模型按钮，保存后仅影响这题后续生成。兼容 API 可在界面填写服务支持的模型标识和推理强度。
4. 单独生成后，在「执行记录」检查本版实际运行的命令、退出码、可用的输出摘要和结果文件。普通命令只留摘要。没有执行记录时，报告里的描述不能证明程序跑过。退出码为零也不能保证实验结论正确。
5. 在「交付文件」预览 PDF、DOCX、代码或 PNG、JPEG。PDF 可以翻页，Word 可看图文和表格，精确排版请用原件核对。点「继续修改」可勾选要沿用的本版文件，读取本机已保存的修改。取消全部勾选可从题目与材料重新开始。新版本另存，失败时保留原件。手动修改后会标注文件变化，原版运行记录不能证明修改后的代码已验证。
6. 用「选择定稿」另存勾选的文件，或用「导入最终文件」直接定稿自己完成的作业。定稿不调用 AI，也不会上传。可从「历史版本」恢复至多五个要求、材料和文件校验仍相符的版本。
7. 点「去畅课提交 ↗」，在畅课页面选择文件并完成提交。返回助手，点「查询提交记录」查看本人的提交情况。**请以畅课正式回执为准。** 平台草稿、移出待办或本机已有文件都不能证明已交。如显示「待核实」，请在畅课原页检查提交记录和附件。

![学生工作台中的作业要求拆解和缺失材料提示](docs/images/board.png)

[实验执行记录](docs/images/runs.png) · [课程自动化设置](docs/images/policies.png) · [交付文件管理](docs/images/delivery.png)　界面截图使用虚构课程和示例数据。

### 总提示词与 Skills

在「AI 设置 → 总提示词与 Skills」管理当前账号的写作偏好。**高分实验报告** 默认启用，适用于所有引擎的报告写作。可以调整适用范围、停用、删除或点「恢复高分实验报告」。内置原文只读，想改写时可以复制到「手写 Skill」并停用原版。

1. 在「总提示词」填写通用要求，点「保存总提示词」。例如「先写结论，再用实验数据解释。注明统计单位，缺测项标为未测量。」这段文字适用于所有引擎的作业生成、实验修复和报告重写。
2. 点「手写 Skill」，或导入 UTF-8 编码的 `.md`、`.txt`、含 `SKILL.md` 的目录或 ZIP。单选文本文件只读该文件。需要一起加载参考清单时，选择整个目录或压缩包。
3. 也可以点「从 GitHub 安装」，粘贴[公开仓库链接](https://github.com/hanyu0510/SZU-CS-high-score-lab-report-skill.git)或具体目录、文件链接，再点「获取预览」。如有多个 Skill，指定其中一个目录。上面的示例已内置，无需重复安装。
4. [检查并编辑正文](docs/images/skill-install.png)，选择「仅撰写报告」或「整个生成流程」，勾选全部或部分引擎，再保存或确认安装。支持 Codex CLI、Antigravity CLI、Gemini CLI、DeepSeek API 和兼容 API。开启智能路由时按任务实际选中的引擎加载。

![按引擎管理总提示词和 Skill 的示例](docs/images/skills.png)

导入的是本地文本副本，目录和仓库中的 `references/` 可附带最多 32 个直接下属的 Markdown 或 TXT 文件。助手不安装依赖、不运行仓库脚本、不自动跟随远程更新。仓库或 ZIP 上限为 8 MiB，解压总量最多 32 MiB。GitHub 分支名暂不支持斜杠，可改用提交 SHA 或本地导入。

总提示词最多 8,000 字，最多保存 20 条 Skill，每条最多 40,000 字，每个引擎启用的正文合计最多 60,000 字。较长提示词会占用模型上下文，也可能增加费用。保存或安装本身不调用模型。个人设置不用于批注修改或连接测试。

桌面端与使用同一账号和目录的命令行共用这些设置。变更适用于新开始的生成，已有文件保持原样。中断后若适用的提示词已变化，请重新生成，或复用已验证的实验结果重写报告。

### 选中文字，按批注修改报告

1. 在「我的作业 → 报告预览」选中要改的词句，点「添加批注」。也可以打开「批注修改」，在左上角选择本次要修改的报告。如果摘要和文件无法唯一对应，请直接在左侧原文重新选取。
2. 在右侧写明每处要求。例如选中「效果很好」，写「改成对照组和实验组的差异，保留原数值」。再标记另一处重复的文字，写「删除」。点击编号可以回到原文。
3. 检查右上角的模型，点「发送 2 条批注」。助手把同一份报告的批注合并为一次请求。Codex CLI、Gemini CLI、Antigravity CLI、DeepSeek API 和兼容 API 都支持。批注跳过报告写作 Skill、课件读取和实验执行。
4. [对照原文和建议](docs/images/annotation-review.png)，取消勾选不想采纳的项，再点「另存为新版本」。原文件保留在本机。核对新稿和排版后再定稿。只需重跑实验或重新生成多份文件时，请用原有的「继续修改」流程。

![在报告中定位两条批注，虚构课程示例](docs/images/annotations.png)

可修改普通 DOCX、Markdown、TXT，以及助手保留了生成原文的 PDF。支持 ZIP 内的这些文件。Word 中带外链、域或特殊对象的文档可能无法编辑。PDF 会按原文重新排版。导入的 PDF、扫描件和旧版 PDF 需要另行提供可编辑原稿。

每次最多 32 条。每处选文在同一段内，不可重叠，最多 2000 字。每条指令最多 1000 字，选文与指令合计最多 16000 字。关闭批注窗口后可在当前登录会话内继续编辑，退出账号或关闭程序前请先保存需要的版本。

### 排队、恢复和实验复用

从 1.6.0 升级后可继续使用原工作区。启动新实验前，请检查已有的自动生成、模型和实验设置。升级前未记录的用量无法补算。

1. 只配置你要用的一家引擎。默认每份作业使用一个模型，实验修复和报告也沿用它。智能路由默认关闭。开启后勾选允许接收材料的引擎，助手按看图能力、工程需求和默认偏好在开始前选一次。本题单独指定的模型优先。调用失败会提示原因，不会转给其他厂商。
2. 需要实测时，先按下方说明设置隔离环境。确认本题材料完整，选好修复次数。
3. 在「我的作业」点「加入队列」。助手按账号记录进度，串行生成，可在另一题运行时继续添加任务或移除等待项。含个人材料的作业请单独启动。停止或重启后，在「队列」点「从断点继续」。已经发出的请求可能产生费用，未收到结果的阶段可能重新请求。
4. 实验成功后即保存输出。若写报告时断网，可从队列继续。若只要调整报告，点「复用实验结果」并填写修改意见。助手会核对题目、已选文件和材料摘要，保留已验证的结果并请原模型写新版本。改动代码或数据后请重新生成并运行。
5. 要做脚本集成，先用 `python3 main.py --status --json` 查看本机状态，再按需调用 `--resume` 或 `--reuse`。详见[命令行工作流](docs/cli.md)。

### 实验怎么验证

在「AI 设置」展开「隔离实验与自动修复」。五种引擎都可以使用同一套[实验环境](docs/lab.md)。每个任务只需选一个引擎。

| 你的实验 | 操作 |
| --- | --- |
| Linux 上的 Python 标准库任务 | 点「启用隔离 Python」。需要 [Bubblewrap 和 systemd 用户服务](docs/local-python.md)，无需下载镜像。 |
| Python 数据分析、绘图、Node.js、C 或 C++ | Windows 启动 Docker Desktop 的 Linux 容器模式，Linux 启动 Docker 或 Podman。点「准备容器环境」，缺少标准镜像时会联网构建。 |
| 已有可信的课程镜像 | 填写本地镜像名，点「检测环境」检查工具与常用模块，确认后保存。检测不会下载镜像。 |

启用后，助手在隔离环境运行程序。对可识别的单列统计、二分类指标或按日用电量题，助手自行计算参考值，用原始输入和另外两组新数据分别测试，再核对报告中的关键指标。未匹配规则时，请自行检查算法和结论。具体范围见[独立验证与自动修复](docs/verification.md)。

自动修复默认关闭。选择 1 或 2 次后，助手会把运行错误、数值偏差或报告矛盾反馈给原模型，再检查修改结果。缺少运行环境或依赖时，请先处理环境提示。修复和重写会产生额外模型请求。在「AI 设置」展开「模型用量与费用」，填写每百万输入、输出 Token 的人民币单价即可查看[费用估算](docs/usage.md)。未知用量和未设置单价的请求单列，实际费用以服务商账单为准。

### 批量与自动生成

- 「批量生成」以筛选后确认勾选的待办为准。作业要求已变化或不可生成时跳过。仅调整截止时间时保留已有成果。
- 每门课可选「跟随默认」「仅手动」「自动生成」。全局「默认同步后自动生成」开启时立即同步。单独设为自动的课程即使全局默认关闭，也会从下次同步起自动生成，可能产生费用。「仅手动」仍可主动勾选批量生成。
- **附有个人材料的任务会跳过自动和批量生成。** 只有单独启动该题时才会把这些材料交给所选模型。导入上限为 32 份，每份 8 MiB，合计 16 MiB。定稿最多 32 份，合计 32 MiB。
- 切换全局引擎、关闭全局自动生成或停止生成会暂停自动生成，并将已单独开启自动的课程改为仅手动。在「AI 设置」展开「课程策略」可查看单独配置的课程，也可点「停止全部自动生成」。已发出的请求可能仍会完成。

### 引擎与模型

| 引擎 | 认证 | 可选模型与强度 | 题图输入 |
| --- | --- | --- | --- |
| [Codex CLI](https://developers.openai.com/codex/cli/) | 安装后用 `codex login` 登录，再点「重新检测」 | 读取本机 CLI 可见模型，如 GPT-6.3-Astra、GPT-6.2-Sol。按型号选择 `medium`、`high` 等 | 筛选后的图片 |
| [Antigravity CLI](docs/antigravity.md) | 安装 `agy` 1.6.4 或更高稳定版。用 `agy login --status` 检查系统密钥环登录 | Gemini Helium、Hydrogen，支持 `low`、`medium`、`high`、`xhigh` | OCR 或手动转录 |
| [Gemini CLI](docs/gemini.md) | 需 0.64.0 或更高稳定版，填写本次密钥、设置 `GEMINI_API_KEY` 或使用有权限的组织账号登录 | 3.8 Flash、3.1 Pro Preview、3.5 Flash Lite、3 Flash Preview。按型号支持 `minimal`、`low`、`medium`、`high` | 可选原图或转录 |
| [DeepSeek API](https://api-docs.deepseek.com/guides/thinking_mode/) | 界面输入密钥，或设置 `DEEPSEEK_API_KEY` / `CHANGKE_DEEPSEEK_KEY` | [V4.1 Flash](https://api-docs.deepseek.com/updates/)（`deepseek-flash`）、V4 Pro，可关闭推理或选 `low`、`high`、`max` | OCR 或手动转录 |
| 兼容 API | 配置下方 Chat Completions 环境变量 | 工作台可指定，也可继承 `CHANGKE_AI_MODEL`。按需发送 `reasoning_effort` | 服务支持时可选原图，或转录 |

设置按畅课账号和引擎保存，影响后续调用。账号权限、配额和模型可用性以实际请求为准。生成会将作业要求、相关材料节选、反馈及选填的署名交给所选引擎。**请先确认课程允许使用 AI，并核对材料中的个人信息。** 助手不会把畅课登录会话作为模型输入。

- **程序和图片**。Codex 可以在隔离工作区查看筛选后的图片和数据、编写并验证多文件项目。CLI 需要联网调用模型，工作区内执行的命令禁止联网。请检查最终运行记录，确认程序能在目标环境运行。Windows 需要支持的 Codex 沙箱，无法隔离时不会降级为无限制运行。
- **多文件与实验**。启用实验环境后，助手可重新运行 Codex 交付的源码。其他四种引擎通过结构化请求提供多文件工程，由助手检查文件、入口和命令并执行。支持在 ZIP 中保留工程子目录，在报告中引用实验生成的图片。
- **题图与扫描件**。可用本机 Tesseract 识别文字，也可手动核对转录。OCR 无法保证读懂图表和公式。详见[图片处理](docs/vision.md)。硬件观测和现场截图需本人提供。
- **格式与模板**。支持生成 DOCX、PDF、文本、源码和 ZIP。实验报告使用内置提示词和报告自检清单，支持可编辑表格、图题和逐图分析检查。文件名含「原稿」「初稿」「草稿」或 `draft` 的 DOCX 仅开放明确首页分页符后的填写位置。请逐页核对原件，程序只能检查部分明确的格式要求和文件名占位符。

<details>
<summary>高级配置与处理上限</summary>

程序读取进程环境变量，不自动加载项目 `.env`。修改后请重新启动助手。

| 环境变量 | 用途 |
| --- | --- |
| `CHANGKE_CODEX_BIN`、`CHANGKE_ANTIGRAVITY_BIN`、`CHANGKE_GEMINI_BIN` | 桌面找不到 CLI 时指定对应可执行文件的绝对路径 |
| `CHANGKE_CODEX_MODEL`、`CHANGKE_CODEX_EFFORT` | 尚未保存 Codex 设置时的默认模型和强度 |
| `CHANGKE_CODEX_TIMEOUT` | Codex 单项超时秒数，默认 1200，可设 1 至 7200 |
| `CHANGKE_CODEX_PYTHON_ENV` | 只读开放独立 Conda 环境的解释器和依赖目录。请使用不含个人文件的可信环境绝对路径 |
| `CHANGKE_AI_MODEL`、`CHANGKE_AI_BASE_URL`、`CHANGKE_AI_KEY` | 兼容 API 的模型名、HTTPS 根地址和服务密钥。本机可用 `http://127.0.0.1:8000/v1`。只配置模型和密钥时使用 `https://api.openai.com/v1` |
| `CHANGKE_STUDENT_NAME`、`CHANGKE_STUDENT_ID` | 可选，提供给所选引擎用于填表和文件命名 |
| `CHANGKE_LAB_IMAGE` | 本地 Linux 容器镜像名，或 Linux 专用的 `local-python`。默认关闭，账号设置优先。运行依赖见[实验说明](docs/lab.md) |

- 课件可提取 DOC、DOCX、PPTX、PDF 和常见文本。作业还支持 ZIP、RAR 中的部分文件。优先读取作业，按文件名匹配至多三份相关课件，默认文字预算 5 万字符。
- Codex 最多接收 32 个筛选后的文件副本，共 16 MiB。交付至多 32 个文件，渲染后合计最多 32 MiB。使用独立配置，不加载个人 `config.toml`，不向模型提供提交工具。
- 文字引擎默认不会执行模型生成的代码。可选实验容器无网络、无宿主目录挂载，非 root、只读根文件系统，限 1 CPU、512 MiB、30 秒，不会自动拉取镜像。

</details>

### 在助手内提交作业（可选）

**助手内提交仅通过离线模拟验证，尚未在真实学校账号上验证。** 常规启动请使用「去畅课提交 ↗」。只有显式使用 `--live-submit` 启动（例如 `python3 gui_app.py --live-submit`），才会为本次运行开放「提交作业」。学生本人点击该按钮，核对账号、课程、作业和本次文件清单，再点「确认提交」，助手才会上传这些文件并提交。取消确认不会上传。同步、生成、修改和恢复版本都不会触发提交。

助手内提交仅支持普通个人附件型作业。小组任务、测验、已截止或关闭、明确免交或纸质交付、已有提交或草稿等情形请查看畅课原页。写入前复核账号、要求、材料及交付文件，写入后核对正式回执和附件 ID。超时或回执不匹配时不会自动重试。

## 命令行

在已安装依赖的 Python 环境中运行。Windows 可用 `.\.venv\Scripts\python.exe` 替换 `python3`。下列各行按需选择，`--test-engine` 会向对应模型发送合成题，可能消耗额度。

```bash
python3 main.py --todos
python3 main.py --course-ids 123,456 --no-homework -d ./course-files
python3 main.py --check-lab --json
python3 main.py --usage --json
python3 main.py --test-engine --engine antigravity --model gemini-helium --effort high
python3 main.py --test-engine --engine gemini --model gemini-3.8-flash --effort high
python3 main.py --test-engine --engine deepseek --model deepseek-flash --effort high
python3 main.py --generate 123-456 --engine codex --model gpt-6.2-sol --effort medium --feedback '补充对照实验'
```

- `--check-lab` 检测环境，`--usage` 读取本地用量，两者均无需登录和模型调用。
- `--todos` 同步待办和资料，不调用模型。单项生成时将 `123-456` 换成同步得到的课程及活动编号。`--prepare --engine codex` 跳过设为仅手动的课程和附有个人材料的作业。`medium` 可简写为 `mid`。单项生成默认沿用本题模型，命令行显式指定的引擎或模型优先，参数不会改写桌面引擎设置，`main.py` 不提供提交操作。
- 文字引擎遇到图片或没有文字层的 PDF 时，请先阅读原件，使用 `--generate` 时同时提供 `--confirm-transcription` 和包含完整转录的 `--feedback`。
- `--course-ids` 可配合 `--no-courseware` 或 `--no-homework` 限定下载内容。`--all` 选择全部课程，命令行批量下载没有桌面的文件勾选步骤，可能下载大文件。`--relogin` 强制重新认证，`--help` 查看完整选项。

## 本机数据与反馈

默认在 `.auth_state.json` 保存可复用的登录 Cookie。侧栏账号菜单可「退出并清除本机登录」或「导出运行环境」。界面输入的模型密钥只供本次运行，CLI 登录由对应工具管理。退出或卸载会保留下载资料、生成文件和任务记录。请勿公开登录文件、真实课件、作业或日历。

`CHANGKE_DATA_DIR` 指定登录状态目录，`CHANGKE_DOWNLOAD_DIR` 指定下载和待办工作区根目录。桌面临时更改下载路径只影响手动下载，命令行 `-d` 可另建工作区。`待办作业/<账号编号>/<课程ID-活动ID>/` 下的 `资料/` 保存平台附件，`个人材料/` 保存导入副本，`交付/` 按版本保存结果。请保留账号目录下的 `.tasks.json`、`.jobs.json`、`.experiments/`、`.usage.json` 和对应锁文件。详见[数据保存与清理](docs/privacy.md)。

## 开发与许可

```bash
python3 -m unittest discover -s tests -v
python3 gui_app.py --check-runtime
python3 scripts/test_release.py -v
python3 scripts/build_source.py --check
```

默认离线测试无需真实账号或密钥。安装 Chromium 后可设置 `CHANGKE_TEST_UI=1` 运行界面测试。可选实测见 [Antigravity CLI](docs/antigravity.md#开发者离线验证)、[Gemini CLI](docs/gemini.md#离线验证) 和 [Linux 隔离 Python](docs/local-python.md#离线实测)。提交改动前请阅读[贡献指南](CONTRIBUTING.md)。[桌面 CI](.github/workflows/desktop.yml) 构建候选文件，发布前按[实机清单](docs/manual-checklist.md)和[发行说明](docs/releasing.md)复核。

项目代码采用 [MIT 许可证](LICENSE)。内置的[报告自检清单与提示词](https://github.com/hanyu0510/SZU-CS-high-score-lab-report-skill/tree/bd0cb7f52b1074853e18bd40bb09e9261368ea07)来自 hanyu0510 的 SZU 高分实验报告 Skill，保留[独立 MIT 许可](assets/high-score-lab-report/LICENSE)及[版本记录](assets/high-score-lab-report/SOURCE.md)。无需全局安装。提交接口参考 [TronClass CLI](https://github.com/YuJun-BO2/tronclass-cli-ts)。第三方依赖及课程材料的权利归各自权利人。
