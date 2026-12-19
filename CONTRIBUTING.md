# 参与开发

本项目是非官方的学生工具，无教师管理功能。请遵守项目[许可证](LICENSE)，仅提交有权公开的代码、图标和测试资料。

## 提交前

- 使用虚构账号、课程和文件构造测试，在本机用替身模拟畅课与模型服务。默认测试不应登录、计费、上传、保存草稿或提交。
- 只下载平台已开放的文件，只查询本人的提交记录。生成、修改、恢复仅更新本机作业，不触发上传。
- 直接提交须同时满足三项条件。启动时显式传入 `--live-submit`，本人点击「提交作业」，核对所列文件后点击「确认提交」。写入结果不明时保留待核实状态，不要自动重试。
- 清除截图、提示词、日志、报错与提交元数据中的个人资料。检查 Git 提交邮箱是否适合公开。涉及安全或隐私的问题请走[私密渠道](SECURITY.md)。
- 新文件需同步更新 `scripts/build_source.py` 的 `FILES`。运行时非 Python 文件加入 `scripts/release.py` 的 `DESKTOP` 即可，两者共享清单。截图必须重新审核并更新摘要。
- 修改依赖时，同时更新 `requirements.txt` 的支持范围和 `requirements-ci.txt` 的确切版本，检查两平台的受影响功能。

## 本机检查

按[平台说明](docs/platforms.md)安装依赖。下面的命令在仓库根目录执行，Linux 也可使用 `python3`。

```bash
python -m unittest discover -s tests -v
python gui_app.py --check-runtime
python scripts/test_release.py -v
python scripts/build_source.py --check
```

需要界面测试时，安装 Chromium 后设置 `CHANGKE_TEST_UI=1`。另有[本机 Gemini CLI 离线契约测试](docs/gemini.md#离线验证)。提交前请确认版本库文件与白名单一致，可执行 `python scripts/build_source.py --check --check-tracked`。测试和构建期间无需提供校园账号或 AI 密钥。

请在拉取请求中说明用户可见的变化、实际运行的测试、未覆盖的平台，以及是否会改变上传、存储或模型计费行为。发布前按[跨平台手测清单](docs/manual-checklist.md)逐项记录。
