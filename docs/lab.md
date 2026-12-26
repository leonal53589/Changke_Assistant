# 在本机隔离运行实验

在「AI 设置」的「隔离实验与自动修复」中选择运行环境。Antigravity CLI、Gemini CLI、DeepSeek 和兼容 API 可通过助手运行实验。Codex CLI 也有自己的隔离工作区。未启用运行环境时仍能生成文本和源码，不能凭模型描述认定实验通过。

## 选择环境

| 任务 | 选择与操作 |
| --- | --- |
| Linux 上只需要 Python 标准库 | 点「启用隔离 Python」。[`local-python`](local-python.md) 使用系统现有的 Bubblewrap 和 systemd 用户服务，不下载镜像。 |
| Python 数据分析、绘图、Node.js、C 或 C++ | 先启动容器运行时。点「准备容器环境」，首次缺少标准镜像时需要联网。 |
| 课程指定了库版本或特殊依赖 | 先在本机准备可信的自定义镜像，填写完整镜像名，点「检测环境」。确认项目所需命令和库可用后点「保存实验设置」。 |

Windows 请先启动 Docker Desktop 的 Linux 容器模式，确认能从 PATH 找到 `docker.exe`。Linux 优先使用 Docker 的本机套接字 `/var/run/docker.sock`，找不到 Docker 命令时才使用本机 Podman。助手不会安装系统软件，也不会在容器启动失败时改在宿主机执行。

「检测环境」只检查本地环境，不联网、不拉镜像、不调用模型。容器自检在隔离环境中运行固定测试，验证 Python、Node.js 与编译器，检查常用包能否导入。自定义镜像至少需要 `python3`。只做 Python 作业时可忽略缺少编译器等可选工具的提示。请勿使用来源不明、包含密钥或依赖宿主机挂载的镜像。

「准备容器环境」只会构建缺失的默认镜像 `changke-student-lab:1.7`。已有镜像会被检查并保留。内置[构建模板](../homework_environment.py)使用 [Debian trixie-slim](https://hub.docker.com/_/debian)，在镜像中安装 Python、Node.js、GCC、G++、中文字体、NumPy、pandas、Matplotlib、SciPy、scikit-learn、Pillow 和 openpyxl。构建可能需要数分钟和较多磁盘空间，20 分钟后超时。构建时只发送固定模板，课程文件和模型提供的安装命令不会加入构建上下文。软件版本取决于构建时的 Debian 仓库。

## 命令行

下列命令无需登录，不会改写工作台账号设置。`--check-lab` 返回检测结果，`--prepare-lab` 会在需要时联网构建标准镜像。指定自定义镜像时两者都只做本机检查。

```bash
python3 main.py --check-lab --json
python3 main.py --check-lab --lab-image local-python
python3 main.py --prepare-lab --lab-image changke-student-lab:1.7
python3 main.py --check-lab --lab-image student-lab:1 --json
```

JSON 中的 `lab` 给出运行时、镜像、已验证的命令及版本、可用模块、缺失项和本次是否构建。环境可用时退出码为 0，准备失败或不可用为 1，参数错误为 2。省略 `--lab-image` 时先读取环境变量 `CHANGKE_LAB_IMAGE`，为空时检查标准镜像。

实际生成时默认关闭实验。可在工作台中启用，或在启动前设定环境变量 `CHANGKE_LAB_IMAGE`。已保存的账号配置优先，包括明确关闭实验。Linux 用户可在同一终端中设置名为 `student-lab:1` 的自定义镜像。

```bash
docker image inspect student-lab:1
export CHANGKE_LAB_IMAGE=student-lab:1
```

使用 Podman 时把检查命令换成 `podman image inspect student-lab:1`。Windows PowerShell 可使用以下命令。

```powershell
docker image inspect student-lab:1
$env:CHANGKE_LAB_IMAGE = 'student-lab:1'
```

## 运行前发现缺少依赖时

运行器在隔离环境中检查 Python 入口和已引用的本地模块中的顶层导入，以及部分 Node.js 的静态引用。若缺少模块，先核对导入名，再准备含所需依赖的镜像。依赖未就绪时不会把这次检查当作代码运行失败来消耗自动修复次数。可选导入、动态加载、系统共享库和个别编译依赖仍可能在实际运行时才报错。

## 哪些材料能用于计算

- 隔离实验从本次任务材料中选取 CSV、TSV、JSON、JSONL、TXT、LOG、DAT、NPY、NPZ、XLSX、PNG 和 JPEG。独立的说明、要求、模板、README 等文本主要供阅读。作业、课件的正文摘录与可供运行的完整文件是两份不同的输入。
- XLSX 每张含可见值的工作表转为一个 UTF-8 CSV，例如 `测量-sheet-1.csv`。仅保留非空常量，跳过空行、完全空白列、隐藏工作表和隐藏行列、公式及缓存。原件不会交给程序。需要公式结果、日期显示格式、空白行位置或单位时，请自行核对并另存为 CSV。每份工作簿最多 8 MiB、32 张工作表、5 万个单元格。
- ZIP 仅读取安全的普通数据成员，保留来源说明，运行目录中使用平铺文件名。同名数据会分别改名为 `input-01.csv`、`input-02.csv` 等。遇到加密、嵌套压缩包、链接、受保护项目、损坏或超限数据时，请先在可信环境中整理后导入。RAR、7z、旧版 XLS 等需先转换。图片只保留重新编码的像素，限制单帧、1200 万像素。
- 容器输入总计最多 16 份、8 MiB，按实际转换结果计算。已识别的数据无法完整装入时，助手会暂停并提示排查。请检查任务中实际提供的输入名称、来源和大小，确认所需资料均已选中。程序运行前校验副本摘要，无法据此判断程序是否正确使用每一列数据。
- Codex 使用同样的表格筛选与数据检查，临时工作区还可容纳源码和处理后的笔记本，合计最多 32 份、16 MiB。可选文字材料超出副本预算时可能只提供正文摘录。

## 运行与交付

模型可以请求单文件 Python 或提交结构化项目。下面的示例展示请求格式，学生无需编写这段 JSON。

```json
{
  "project": {
    "command": "python",
    "entry": "src/main.py",
    "files": {
      "src/main.py": "from helper import total\\nprint(total([1, 2]))",
      "src/helper.py": "def total(values):\\n    return sum(values)"
    },
    "outputs": []
  }
}
```

- 命令限定为 `python`、`node`、`gcc`、`g++`。程序在项目根目录运行。C17 与 C++17 分别编译工程中的全部相应源文件并运行，项目需只有一个主函数。最多 32 个源码文件、合计 256 KiB、相对路径最多 8 层。没有自由命令行参数或交互输入。
- 每次运行限 30 秒、1 个 CPU、512 MiB 内存和 32 个进程。容器断网、只读根文件系统、非特权用户，项目和数据经标准输入发送。临时目录上限 64 MiB，编译型项目另有 16 MiB 的二进制运行目录。不会挂载课程目录或用户主目录。
- 关键指标应打印到标准输出。单次日志上限 16 KiB。需回收的文件必须在 `outputs` 声明，并写入工作区根目录。例如 `daily.csv` 和 `./daily.csv` 指向同一文件，不能重复声明。允许 PNG、JPEG、CSV、TSV、TXT、JSON，最多 8 份、合计 4 MiB。图片重新编码，文本使用 UTF-8。仅声明产物可供后续排版和交付引用。
- 非零退出码、超限、缺失产物和无有效输出均不算通过。请对照实际运行记录、提交源码和图表复核结果。程序运行成功只表示程序正常结束，数据选择和结论仍需本人确认。

实验程序在本机的隔离环境中计算。提供给模型的任务材料、源码、日志和结果摘要仍会经所选 AI 服务处理。请先移除无关个人信息和敏感数据。
