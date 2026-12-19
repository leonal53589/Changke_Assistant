# 荔园畅课助手

**1.4.1 公开测试版** · Windows 10/11 x64 · Ubuntu / Debian 桌面 · [MIT](LICENSE)

面向深圳大学学生的非官方荔园畅课桌面助手。查看近期截止的作业、跟踪要求变化、按文件下载资料，也可以用 AI 生成和修改实验报告，查询本人的提交记录。助手仅提供学生个人学习功能，无教师管理功能。

**查待办和下载资料无需配置 AI。新账号默认关闭自动生成。「已生成」表示文件保存在本机。默认启动时，助手不会向畅课上传文件或提交作业。**

[安装与打包](docs/platforms.md) · [数据与隐私](docs/privacy.md) · [更新记录](CHANGELOG.md) · [参与开发](CONTRIBUTING.md) · [安全反馈](SECURITY.md)

![学业总览示例，显示近期截止、日历和课程更新](docs/images/overview.png)

[登录界面](docs/images/login.png) · [课程选择](docs/images/download.png) · [文件清单](docs/images/files.png) · [我的作业](docs/images/board.png) · [AI 设置](docs/images/deepseek.png)

## 安装与启动

如已取得对应版本的安装包，请先[核对 SHA256SUMS](docs/releasing.md#持续集成与校验)。打包版无需另装 Python。使用源码时先完整解压，在项目根目录操作，推荐 Python 3.12。

| 系统 | 桌面环境与登录浏览器 | 启动方式 |
| --- | --- | --- |
| Windows 10/11 x64 | .NET Framework 4.8、[WebView2](https://developer.microsoft.com/microsoft-edge/webview2/)、Edge 或 Chrome | 运行 `ChangkeFetch_Setup_v1.4.1.exe` 或便携目录中的 `ChangkeFetch.exe`。源码用户安装 64 位 Python 3.12 和 Python Launcher 后双击 `scripts\start_windows.bat`，首次启动会联网安装依赖 |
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

1. 在「AI 设置」选择引擎、模型和推理强度，保存后可点「测试连接」。它会实际调用所选模型，用合成数据 2、5、8 生成 Word 文档并检查平均值和极差，可能消耗额度，不读取真实作业。
2. 在「我的作业」选一份作业生成。需要多份时，筛选列表后点「批量生成」，列表会预选当前筛选范围内可生成的待办。确认前取消勾选不需要的任务。要求已变化或不再可生成的项目会跳过。仅调整截止时间时保留已有成果。
3. 生成后可在「已生成」筛选中找到作业。点「文件清单」中的「定位」，在打开的目录里查看原件，检查署名、排版、图表、数据和运行结果。点「继续修改」，补充实验记录或修改要求后重新生成。生成失败时保留上一版。通过「历史版本」可恢复至多 5 个要求和材料仍相符的版本。
4. 点「去畅课提交 ↗」，在畅课页面选择文件并完成提交。返回助手，点「查询提交记录」查看本人的提交情况。**请以畅课正式回执为准。** 平台草稿、移出待办或本机已有文件都不能证明已交。如显示「待核实」，请在畅课原页检查提交记录和附件。

![学生工作台中的作业要求和本机生成文件](docs/images/board.png)

**「同步后自动生成」会处理所有课程。** 开启时立即同步并生成，此后每次同步都可能向模型发送新作业并产生费用。已有账号请核对保存的开关。切换引擎或点「停止生成」会关闭自动生成，已发出的请求可能仍会完成。仅需下载可在「AI 设置」选择「仅同步资料」。

### 引擎与模型

| 引擎 | 认证 | 可选模型与强度 |
| --- | --- | --- |
| [Codex CLI](https://developers.openai.com/codex/cli/) | 安装后用 `codex login` 登录，再点「重新检测」 | 读取本机 CLI 可见模型，如 GPT-6.3-Astra、GPT-6.2-Sol。按型号选择 `medium`、`high` 等 |
| [Gemini CLI](docs/gemini.md) | 需 0.64.0 或更高稳定版，填写本次密钥、设置 `GEMINI_API_KEY` 或使用有权限的组织账号登录 | 3.8 Flash、3.1 Pro Preview、3.5 Flash Lite、3 Flash Preview。按型号支持 `minimal`、`low`、`medium`、`high` |
| [DeepSeek API](https://api-docs.deepseek.com/guides/thinking_mode/) | 界面输入密钥，或设置 `DEEPSEEK_API_KEY` / `CHANGKE_DEEPSEEK_KEY` | Flash、V4 Pro，可关闭推理或选 `low`、`high`、`max` |
| 兼容 API | 配置下方 Chat Completions 环境变量 | 由 `CHANGKE_AI_MODEL` 指定 |

设置按畅课账号和引擎保存，影响后续调用。账号权限、配额和模型可用性以实际请求为准。生成会将作业要求、相关材料节选、反馈及选填的署名交给所选引擎。**请先确认课程允许使用 AI，并核对材料中的个人信息。** 助手不会把畅课登录会话作为模型输入。

- **程序和图片**。Codex 可以在隔离工作区查看筛选后的图片和数据、编写并验证多文件项目。CLI 需要联网调用模型，工作区内执行的命令禁止联网。请检查最终运行记录，确认程序能在目标环境运行。Windows 需要支持的 Codex 沙箱，无法隔离时不会降级为无限制运行。
- **文字和报告**。Gemini、DeepSeek 和兼容 API 处理提取的文字。检测到图片要求时，请先核对原图、勾选已核对并补全转录，或使用支持看图的 Codex。扫描件无自动 OCR，硬件实验、网站操作及现场观测需要本人提供真实证据。
- **格式与模板**。支持生成 DOCX、PDF、文本、源码和 ZIP。实验报告使用内置提示词和报告自检清单，支持可编辑表格、图题和逐图分析检查。文件名含「原稿」「初稿」「草稿」或 `draft` 的 DOCX 仅开放明确首页分页符后的填写位置。请逐页核对原件，程序只能检查部分明确的格式要求和文件名占位符。

<details>
<summary>高级配置与处理上限</summary>

程序读取进程环境变量，不自动加载项目 `.env`。修改后请重新启动助手。

| 环境变量 | 用途 |
| --- | --- |
| `CHANGKE_CODEX_BIN`、`CHANGKE_GEMINI_BIN` | 桌面找不到 CLI 时指定可执行文件绝对路径 |
| `CHANGKE_CODEX_MODEL`、`CHANGKE_CODEX_EFFORT` | 尚未保存 Codex 设置时的默认模型和强度 |
| `CHANGKE_CODEX_TIMEOUT` | Codex 单项超时秒数，默认 1200，可设 1 至 7200 |
| `CHANGKE_CODEX_PYTHON_ENV` | 只读开放独立 Conda 环境的解释器和依赖目录。请使用不含个人文件的可信环境绝对路径 |
| `CHANGKE_AI_MODEL`、`CHANGKE_AI_BASE_URL`、`CHANGKE_AI_KEY` | 兼容 API 的模型名、HTTPS 根地址和服务密钥。本机可用 `http://127.0.0.1:8000/v1`。只配置模型和密钥时使用 `https://api.openai.com/v1` |
| `CHANGKE_STUDENT_NAME`、`CHANGKE_STUDENT_ID` | 可选，提供给所选引擎用于填表和文件命名 |
| `CHANGKE_LAB_IMAGE` | 仅 Linux。指定本机 Docker 或 Podman 已有的可信 Python 镜像，让文字引擎运行一次隔离实验。源码与输出将传给模型，默认关闭 |

- 课件可提取 DOC、DOCX、PPTX、PDF 和常见文本。作业还支持 ZIP、RAR 中的部分文件。优先读取作业，按文件名匹配至多三份相关课件，默认文字预算 5 万字符。
- Codex 最多接收 32 个筛选后的文件副本，共 16 MiB。交付至多 32 个文件，渲染后合计最多 32 MiB。使用独立配置，不加载个人 `config.toml`，不向模型提供提交工具。
- 文字引擎默认不会执行模型生成的代码。可选实验容器无网络、无宿主目录挂载，非 root、只读根文件系统，限 1 CPU、512 MiB、30 秒，不会自动拉取镜像。

</details>

### 在助手内提交作业（可选）

**助手内提交仅通过离线模拟验证，尚未在真实学校账号上验证。** 常规启动请使用「去畅课提交 ↗」。只有显式使用 `--live-submit` 启动（例如 `python3 gui_app.py --live-submit`），才会为本次运行开放「提交作业」。学生本人点击该按钮，核对账号、课程、作业和本次文件清单，再点「确认提交」，助手才会上传这些文件并提交。取消确认不会上传。同步、生成、修改和恢复版本都不会触发提交。

助手内提交仅支持普通个人附件型作业。小组任务、测验、已截止或关闭、明确免交或纸质交付、已有提交或草稿等情形请查看畅课原页。写入前复核账号、要求、材料及交付文件，写入后核对正式回执和附件 ID。超时或回执不匹配时不会自动重试。

## 命令行

在已安装依赖的 Python 环境中运行。Windows 可用 `.\.venv\Scripts\python.exe` 替换 `python3`。

```bash
python3 main.py --todos
python3 main.py --course-ids 123,456 --no-homework -d ./course-files
python3 main.py --test-engine --engine gemini --model gemini-3.8-flash --effort high
python3 main.py --test-engine --engine deepseek --model deepseek-flash --effort high
python3 main.py --generate 123-456 --engine codex --model gpt-6.2-sol --effort medium --feedback '补充对照实验'
```

- `--todos` 同步待办和资料，不调用模型。单项生成时将 `123-456` 换成同步得到的课程及活动编号。`--prepare --engine codex` 处理全部待生成作业。`medium` 可简写为 `mid`。命令行参数不会改写桌面引擎设置，`main.py` 不提供提交操作。
- 文字引擎遇到图片或没有文字层的 PDF 时，请先阅读原件，使用 `--generate` 时同时提供 `--confirm-transcription` 和包含完整转录的 `--feedback`。
- `--course-ids` 可配合 `--no-courseware` 或 `--no-homework` 限定下载内容。`--all` 选择全部课程，命令行批量下载没有桌面的文件勾选步骤，可能下载大文件。`--relogin` 强制重新认证，`--help` 查看完整选项。

## 本机数据与反馈

默认在 `.auth_state.json` 保存可复用的登录 Cookie。侧栏账号菜单可「退出并清除本机登录」或「导出运行环境」。界面输入的模型密钥只供本次运行，CLI 登录由对应工具管理。退出或卸载会保留下载资料、生成文件和任务记录。请勿公开登录文件、真实课件、作业或日历。

`CHANGKE_DATA_DIR` 指定登录状态目录，`CHANGKE_DOWNLOAD_DIR` 指定下载和待办工作区根目录。桌面临时更改下载路径只影响手动下载，命令行 `-d` 可另建工作区。`待办作业/<账号编号>/<课程ID-活动ID>/` 下的 `资料/` 保存输入，`交付/` 按版本保存结果。请保留账号目录下的 `.tasks.json` 与 `.workflow.lock`。详见[数据保存与清理](docs/privacy.md)。

## 开发与许可

```bash
python3 -m unittest discover -s tests -v
python3 gui_app.py --check-runtime
python3 scripts/test_release.py -v
python3 scripts/build_source.py --check
```

默认离线测试无需真实账号或密钥。安装 Chromium 后可设置 `CHANGKE_TEST_UI=1` 运行界面测试，Gemini CLI 另有[离线参数验证](docs/gemini.md#离线验证)。提交改动前请阅读[贡献指南](CONTRIBUTING.md)。[桌面 CI](.github/workflows/desktop.yml) 构建候选文件，发布前按[实机清单](docs/manual-checklist.md)和[发行说明](docs/releasing.md)复核。

项目代码采用 [MIT 许可证](LICENSE)。内置的[报告自检清单与提示词](https://github.com/hanyu0510/SZU-CS-high-score-lab-report-skill/tree/bd0cb7f52b1074853e18bd40bb09e9261368ea07)来自 hanyu0510 的 SZU 高分实验报告 Skill，保留[独立 MIT 许可](assets/high-score-lab-report/LICENSE)及[版本记录](assets/high-score-lab-report/SOURCE.md)。无需全局安装。提交接口参考 [TronClass CLI](https://github.com/YuJun-BO2/tronclass-cli-ts)。第三方依赖及课程材料的权利归各自权利人。
