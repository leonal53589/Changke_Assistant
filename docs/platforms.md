# Windows 与 Linux 桌面版

本项目是面向学生的非官方社区工具。生成的作业文件保存在本机。通过安装器、桌面快捷方式或以下命令启动时，助手不会向畅课上传或提交作业。可用「去畅课提交 ↗」打开平台原页，自行提交。升级前请先退出旧版，保留原课程目录和清单。旧记录缺少账号、版本或核对信息时，首次同步可能重新下载部分文件。

## Windows 版

Windows 的安装和桌面交互仍待目标设备验证。构建脚本及自动检查的覆盖范围见下方说明。

在 Windows 10 或 11 的 64 位桌面上准备 .NET Framework 4.8 和 [Microsoft Edge WebView2 运行时](https://developer.microsoft.com/microsoft-edge/webview2/)。工作台窗口使用 WebView2，校园认证另开本机 Edge 或 Chrome。运行打包版无需另装 Python。便携版要保留整个 `ChangkeFetch` 文件夹，双击其中的 `ChangkeFetch.exe`。

使用源码压缩包时，请先解压到可写目录。如已安装 64 位 Python 3.12 和 Python Launcher，可双击 `scripts\start_windows.bat`。首次启动会创建项目内的 `.venv`，联网安装 `requirements.txt` 中的依赖并检查运行环境。后续启动仅在依赖清单变化时重新安装。

源码运行及打包推荐使用 64 位 Python 3.12。在项目根目录的 PowerShell 运行以下命令。第一条安装命令需联网，离线运行依赖检查不会登录或请求模型。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-ci.txt
.\.venv\Scripts\python.exe gui_app.py --check-runtime
.\.venv\Scripts\pythonw.exe gui_app.py
```

Windows 依赖中包含用于离线 PDF 预览的 `pypdfium2`，安装包会一并携带渲染库。

使用同一解释器运行 `.\.venv\Scripts\python.exe scripts\build_windows.py`。已激活虚拟环境时，也可以执行 `.\scripts\build_windows.bat`。构建目录为 `build\package-win-随机值\`。其中 `dist\ChangkeFetch\` 是可直接使用的便携版。若本机安装了 NSIS 3，脚本还会在构建目录中生成 SHA256SUMS 和 `ChangkeFetch_Setup_v1.7.0.exe`。安装器只写入当前用户的程序目录，卸载保留资料和会话文件。如需另用 Inno Setup，请在运行上述构建脚本后编译 scripts/installer.iss 并传入 `/DStage=构建目录绝对路径`。

Windows PDF 读取优先使用 PATH 中的 `pdftotext.exe`。找不到时使用独立进程中的 pypdf，限制为 15 秒、1000 页和 4 MiB 文字输出。扫描件仍需自行核对图片。RAR 文字提取另需 `unrar.exe`。

## Ubuntu 与 Debian 版

已构建的 deb 包可用 `sudo apt install ./具体文件名.deb` 安装，命令 `changke-fetch` 启动。请安装 Chrome、Edge 或 Chromium 用于校园登录。桌面依赖由安装包声明，缺少 Codex CLI 时仍可登录和同步资料。

以下为 Ubuntu 24.04 的源码运行和打包环境。使用系统 Python 和 `--system-site-packages` 让虚拟环境可以加载系统的 GTK 3 绑定。较旧发行版若只有 WebKitGTK 4.0，可将 `gir1.2-webkit2-4.1` 换成 `gir1.2-webkit2-4.0`。

```bash
sudo apt install python3-venv python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1 poppler-utils xdg-utils libnotify-bin dpkg-dev
/usr/bin/python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python3 -m pip install -r requirements-ci.txt
python3 gui_app.py --check-runtime
python3 gui_app.py
```

执行 `bash scripts/build_deb.sh`，得到独立的 `build/package-linux-随机值/` 目录，内含 `dist/changke-fetch/`、准备打包的文件树、SHA256SUMS 和 `changke-fetch_1.7.0_架构.deb`。请在目标发行版和目标架构上构建，软件包要求系统 glibc 至少达到构建机的版本。PDF 文字提取和逐页预览分别使用 poppler-utils 的 `pdftotext`、`pdftoppm`，RAR 提取另需 `unrar`。

## 两个平台共用的设置

- 构建目录可用环境变量 `CHANGKE_BUILD_DIR` 指定。每次都会创建独立子目录，不会覆盖之前的构建和发布文件。
- 源码启动时如项目目录可写，助手可能在项目目录保存登录状态。公共设备可选临时登录。请参考[数据与隐私](privacy.md)清理本机记录。
- `CHANGKE_DATA_DIR` 可单独指定本机登录状态保存目录。设置后只使用指定位置的会话。打包版默认使用 Windows 的 `%APPDATA%\ChangkeFetch` 或 Linux 的 `$XDG_CONFIG_HOME/changke-fetch`（通常为 `~/.config/changke-fetch`），兼容旧版可写目录中的登录状态。
- `CHANGKE_DOWNLOAD_DIR` 同时指定课程文件和待办工作区根目录。未设置时继续使用已有的项目下载目录或用户下载目录。更换位置不会自动迁移原始文件。请勿把用户数据目录设在构建目录下。
- 使用 Codex 前先在当前系统用户下安装并登录 [Codex CLI](https://developers.openai.com/codex/cli/)。桌面未继承终端的 PATH 时，可将 `CHANGKE_CODEX_BIN` 设为绝对路径。Windows 支持原生 `codex.exe` 和 npm 的标准 `codex.cmd`，后者优先定位 npm 自带的原生程序，其次通过 `node.exe` 执行对应的 `codex.js`，不会运行批处理文件。不要在路径里附加命令行参数。
- Windows 使用受限的 [Codex Windows 沙箱](https://developers.openai.com/codex/windows/)，优先使用 MXC，兼容配置为 elevated。若系统策略、CLI 版本或设备不支持所需的隔离条件，请检查本机沙箱配置。工作台不会自动改为不受限运行。启用独立实验后还可重新运行 Codex 交付的源码。
- 如需为 Codex 任务提供额外的 Python 依赖，可用 `CHANGKE_CODEX_PYTHON_ENV` 指向已安装依赖的独立 Conda 环境绝对路径。默认关闭，只应选择不含个人资料的可信环境。Linux 只读开放解释器和 lib 目录。Windows 只读开放 python.exe、对应的 Python 与 VC 运行库、Lib 及已有的 DLLs 和 Library/bin 目录。
- [题图与扫描件](vision.md)介绍可选的原图输入及 Tesseract 安装检查。
- [Antigravity CLI](antigravity.md) 使用独立的 `agy` 命令。请在当前用户会话运行 `agy login --status` 和 `agy models`，核对系统密钥环的登录状态和可用模型。桌面找不到 CLI 时，把 `CHANGKE_ANTIGRAVITY_BIN` 设为 `agy.exe` 或 `agy` 的绝对路径。使用 [Gemini CLI](gemini.md) 时另行安装并设置 `gemini`。
- [模型用量与费用](usage.md)按账号保存在本机。切换下载目录时，请确认使用了正确的账号工作区。
- Linux 桌面提醒依赖系统通知服务和 `notify-send`，可安装 `libnotify-bin`。Windows 使用系统通知。请在系统设置中允许通知。

## 实验运行环境

运行桌面版、同步和下载都无需安装容器工具。需要在助手内运行或[独立复验程序](verification.md)时，五种引擎都可使用[隔离实验环境](lab.md)。

| 设备 | 运行时 | 源码版检测命令 |
| --- | --- | --- |
| Windows x64 | Docker Desktop，启用 Linux 容器 | `.\.venv\Scripts\python.exe main.py --check-lab --json` |
| Linux | 本机 Docker 或 Podman | `python3 main.py --check-lab --json` |
| Linux，仅 Python 标准库 | [Bubblewrap 和 systemd 用户服务](local-python.md) | `python3 main.py --check-lab --lab-image local-python --json` |

打包版在「AI 设置」展开「隔离实验与自动修复」，点「检测环境」。缺少标准镜像时可点「准备容器环境」，首次构建需要联网。Linux 上只需要标准库时可点「启用隔离 Python」。环境检测不会使用学校账号，也不会自动安装系统软件。普通实验运行期间网络关闭，隔离失败时不会自动切换到宿主机直接运行。

## 离线验证范围

安装依赖后，`python -m unittest discover -s tests -v` 使用合成数据和本地模拟服务。带 npm 参数测试时需要 Node.js。桌面版的 `--check-runtime` 检查资源、渲染依赖、PDF 文字提取、页面渲染和 Word 文档生成，不会打开工作台或启动认证。Windows 图形程序可在 PowerShell 使用 `Start-Process -Wait -PassThru -FilePath .\ChangkeFetch.exe -ArgumentList '--check-runtime'` 查看退出状态。

[桌面 CI](../.github/workflows/desktop.yml) 在 Ubuntu 和 Windows 分别安装构建依赖、执行离线测试、构建并检查独立程序。安装依赖需要联网，验证阶段无需个人会话、API 密钥或真实模型。可在手动运行时选择无头 Chromium 测试。对应版本标签的构建运行会附带候选文件和校验和，不自动创建 GitHub Release。详见[发行说明](releasing.md)及[实机检查清单](manual-checklist.md)。
