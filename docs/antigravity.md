# Antigravity CLI

「AI 设置」里的 **Antigravity CLI** 使用 Google 的 `agy` 命令。Antigravity 桌面应用和 `agy` 可以通过系统密钥环共享 Google 登录。已有桌面登录时，也需要在机器上安装 CLI。[Gemini CLI](gemini.md) 是另一个选项，使用 `gemini` 命令，有单独的账号要求。

## 连接

1. 通过 [Google 官方安装说明](https://antigravity.google/docs/install/?tab=cli) 安装 Antigravity CLI。本版适配 `agy` 1.6.4 或更新的稳定版。
2. 在 Windows PowerShell 或 Linux 终端依次执行以下命令。若第二条提示未登录，请先用 `agy login` 完成官方授权。

```sh
agy --version
agy login --status
agy models
```

3. 在「AI 设置」中选择「Antigravity CLI」，点「重新检测」。找不到程序时，可将 `CHANGKE_ANTIGRAVITY_BIN` 设为 `agy` 或 `agy.exe` 的绝对路径后重启。请勿指向桌面应用或批处理脚本。
4. 核对 `agy models` 列出的可用型号，选择模型和强度，保存后点「测试连接」。这会发送一道合成统计题，核对返回的 Word 报告，可能消耗模型额度。可直接在设置窗口停止测试。

工作台只使用由系统密钥环提供的登录。若命令行已登录、工作台仍未检测到，请检查是否在同一个桌面用户会话中，确认系统密钥环已解锁并可用。只保存在个人配置目录中的凭据不能在隔离目录中复用。无需复制令牌，也无需给该引擎输入 API Key。

## 选择模型

| 工作台型号 | 助手命令行 `--model` | 支持的 `--effort` |
| --- | --- | --- |
| Gemini Helium | `gemini-helium` | `low`、`medium`、`high`、`xhigh` |
| Gemini Hydrogen | `gemini-4-hydrogen` | `low`、`medium`、`high`、`xhigh` |

默认强度是 `high`。例如下列命令固定使用 `gemini-helium-high`，只发送合成题，不登录教学平台。Windows 使用对应的 Python 命令。

```sh
python3 main.py --test-engine --engine antigravity --model gemini-helium --effort high
```

账号权限与可选模型可能变化。助手只列出上表适配的组合。若模型不可用、超时或账户额度不足，请检查 `agy models` 和账号状态。助手不会自动将材料交给其他模型。开启智能路由时，只考虑勾选的引擎，本题单独指定的模型优先。

## 实验与数据范围

- 助手采用 [单轮标准输入输出协议](https://antigravity.google/docs/cli/headless/)，每个生成阶段用独立的临时配置和工作目录。题目、经提取的材料与实验反馈由标准输入传送，不放在命令行参数里。助手不会将畅课会话、其他模型的密钥或私人 CLI 配置复制到该目录。
- 使用严格工具权限与[禁止规则](https://antigravity.google/docs/permissions/?tab=cli)，限制文件、命令、网页和 MCP 操作。若 CLI 返回工具调用、模型不符或异常轮次，本次结果会被丢弃。程序由助手在[实验环境](lab.md)运行，执行结果和修复反馈交给同一模型。
- 本版只传文字。有截图时可启用本机 OCR，也可自行核对并补充转录，详见[图片与扫描件](vision.md)。
- 用量来自最终结果的累计输入和输出 Token，按用户在「模型用量与费用」中设置的单价估算。订阅或赠送额度可能影响实际费用。

## 开发者离线验证

```sh
CHANGKE_TEST_AGY_CLI=1 CHANGKE_TEST_AGY_BIN="$(command -v agy)" \
  python3 -m unittest discover -s tests -p test_antigravity.py -v
```

该测试用临时目录和虚构密钥，将真实 CLI 指向本机回环模拟服务，不使用你的 Google 登录。另设 `CHANGKE_TEST_UI=1` 可运行 Chromium 离线工作台测试。
