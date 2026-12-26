# 发布候选版

维护者在本机和持续集成中构建候选文件，审核通过后再决定是否发布。助手是非官方社区项目，不应使用学校邮箱、校方主页或校方身份作为安装包维护者信息。

## 发布前检查

1. 在 `scripts/release.py` 更新 `VERSION`，同步诊断版本、更新记录和安装示例。标签名为小写 v 加三段版本号，例如 `v1.7.0`。
2. 查看 Git 将公开的提交历史、提交人邮箱和文件清单。确认无旧账号、密钥、教学资料、学生作品、日历、历史打包物及个人路径。仅修改忽略规则不能清除既有历史。
3. 检查根目录许可证、第三方报告自检清单与提示词的固定版本及独立许可，复核分发的依赖、图标和截图。建议先启用仓库私密安全报告，再接受反馈。
4. 用脱敏的虚构场景生成界面截图。逐张审核后更新 `scripts/build_source.py` 的 `SCREENSHOTS` 摘要。请勿直接使用实际账号截图。
5. 在干净检出目录复核 `FILES` 和 `DESKTOP`。每个新文件都要单独列名。自动检查只能发现部分常见凭证和本机路径，仍需人工审核所有文件。

## 本机构建

在项目根目录运行。源码压缩包只用 Python 3.10 及以上的标准库，不读取登录配置，也不递归收集项目文件。构建桌面版另需[平台依赖](platforms.md)。

```bash
python scripts/test_release.py -v
python scripts/build_source.py --check --check-tracked
python scripts/build_source.py
```

`--check` 仅核对受审文件。加上 `--check-tracked` 后还比对 Git 跟踪清单。出现差异时检查 `git ls-files` 和本地变更，先排除用户数据，再补全允许公开的文件。未经审核不要把整个工作区压缩分发。

默认在 `build/package-source-随机值/` 生成 ZIP 和 `SHA256SUMS`。相同文件内容和 Python 压缩环境下，源码 ZIP 使用固定文件顺序、时间和权限，可重复比对。桌面版的构建目录和校验和相互独立，反复执行不会覆盖旧包。可用 `CHANGKE_BUILD_DIR` 指定独立的输出目录。

## 持续集成与校验

[桌面工作流](../.github/workflows/desktop.yml) 使用只读仓库权限。普通推送、拉取请求和手动运行会构建并验证候选文件。手动运行可选择无头 Chromium 测试。仅推送与版本一致的 v 标签时，将候选文件附到相应的 Actions 运行记录，保留 14 天。标签构建启用界面测试。不会创建 GitHub Release，也不会使用校园账号和模型密钥。

两端分别在独立虚拟环境中安装构建依赖。CI 把 Codex、Gemini 和 Antigravity 可执行文件位置指向不存在的文件，关闭本机 CLI 协议实测与 Linux 本机隔离 Python 实测。测试使用合成数据和本地替身。需要真实运行时的检查请在受控设备另行执行，参见 [Antigravity](antigravity.md#开发者离线验证)、[Gemini](gemini.md#离线验证)、[本机隔离 Python](local-python.md#离线实测) 和[实验环境](lab.md)。请在版本说明中区分自动检查、实机结果和未验证的范围。

- Linux 作业生成 amd64 deb、源码 ZIP 与 `SHA256SUMS`。
- Windows 作业生成 x64 NSIS 安装程序与 `SHA256SUMS`。
- 两组各自解压到空目录并分别校验。不要合并同名校验文件。Ubuntu 运行器的 glibc 可能高于开发机，请根据实际 deb 的依赖选择验证系统。
- 打包前，脚本核对源码白名单和 Git 跟踪文件。收集候选产物时按名称及摘要再次检查，只上传列出的成品。

Linux 在每组产物目录中执行以下命令。

```bash
sha256sum --check SHA256SUMS
```

Windows 在 PowerShell 中执行以下命令。

```powershell
Get-Content -LiteralPath .\SHA256SUMS | ForEach-Object {
    if ($_ -notmatch '^([a-f0-9]{64})  ([a-z0-9_.-]+)$') { throw '校验文件格式无效' }
    $expected = $Matches[1]
    $file = $Matches[2]
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256 -ErrorAction Stop).Hash -ne $expected) {
        throw "校验失败 $file"
    }
    Write-Host "通过 $file"
}
```

摘要用于发现文件变化，不能单独证明发布者身份。只从预期仓库的对应版本和工作流获取候选文件。分别完成[手测清单](manual-checklist.md)，记录两端实际结果和未测范围，并确认内容与对应提交一致后再人工发布。

## 依赖更新策略

- `requirements.txt` 声明源码运行的兼容下限。CI 使用 `requirements-ci.txt`，同时读取兼容约束，固定直接运行依赖和主要打包工具的版本。间接依赖、系统库和运行器镜像未完全锁定。
- GitHub Actions 按提交摘要固定。升级前核对上游版本与摘要，更新注释。不要为外部拉取请求开放写入权限、个人密钥或受信任的本机运行器。
- 每次发布前和收到依赖安全更新时复查直接与间接依赖。用独立环境更新并在两平台重新验证，保留构建记录。不要把个人开发环境的完整依赖清单直接粘贴进仓库。
