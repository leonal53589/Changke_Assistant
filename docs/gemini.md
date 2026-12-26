# Gemini CLI

工作台支持 Gemini CLI 0.64.0 及以上稳定版。已在 Linux 上用 0.64.0 验证请求格式。Windows 的 npm 启动路径有模拟测试。若桌面应用找不到命令，可将 `CHANGKE_GEMINI_BIN` 设为 `gemini`、`gemini.cmd` 或 `gemini.exe` 的绝对路径。Windows 下会通过 Node.js 直接运行 npm 入口，避开批处理命令解析。

## 登录和测试

本版工作台调用 `gemini`。[Antigravity CLI](https://antigravity.google/docs/install/?tab=cli) 的命令为 `agy`，参数和登录方式不同。登录 Antigravity 桌面端后，仍需单独确认 Gemini CLI 的账号权限。请勿将 `CHANGKE_GEMINI_BIN` 指向 `agy` 或复制登录凭据。

Google 于 2026 年 6 月 18 日[停止向个人账号、Google AI Pro 和 Ultra 提供原有的 CLI 登录服务](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals?hl=en)。个人账号可在工作台填写本次使用的 Gemini API Key，或在启动前配置环境变量 `GEMINI_API_KEY`。密钥仅传入执行推理的子进程环境，工作台不会写入任务记录或配置文件。使用有权限的组织账号时，CLI 可读取已有的 OAuth 登录缓存，工作台本身只检查缓存文件是否存在。

本地检测只检查安装和凭据来源。实际权限、模型可用性和配额需要通过一次请求验证。工作台的连接测试会发送合成统计题并检查生成的 Word 文档，可能消耗模型额度。认证、账号资格和配额异常会中止本批生成。

## 请求范围

每次推理使用独立的临时目录。工作台在 [Gemini 非交互模式](https://geminicli.com/docs/cli/headless/)中通过标准输入发送 JSON，固定模型，限制为一轮，禁用工具、扩展、技能、钩子和 MCP。系统指令、配置和会话文件随临时目录清理。检测到可能覆盖这些设置的系统级 Gemini 配置时会暂停调用。默认只发送文字。可按账号开启[图片输入或本机 OCR](vision.md)。启用图片输入后，助手用固定名称预加载重编码的 PNG，材料中的 @ 引用会先转义。CLI 不会收到畅课 Cookie 或原始作业文件。

模型按 CLI 支持的直接调用名称列出。通过 [CLI 配置](https://geminicli.com/docs/reference/configuration/) 将选择映射到原生 [thinkingLevel](https://ai.google.dev/gemini-api/docs/thinking)，留空按当前工作台默认的 high 处理。Gemini 3.8 Flash 和 3.1 Pro Preview 提供 low、medium、high。3.5 Flash Lite 和 3 Flash Preview 另提供 minimal。CLI 会对部分旧名称自动切换模型，工作台已排除这些名称及[已自动转发的 2.5 Pro](https://ai.google.dev/gemini-api/docs/deprecations)。

## 离线验证

需要本机通过 npm 安装的 Gemini CLI 和 Node.js。在项目根目录执行以下命令。

```bash
CHANGKE_TEST_GEMINI_CLI=1 python3 -m unittest discover -s tests -p test_gemini_contract.py -v
```

该测试默认跳过。显式开启后会为 CLI 预加载本地模拟服务，禁止 Node 网络连接并使用假密钥。它逐项检查 14 种模型与强度组合的实际请求路径、JSON 格式、工具声明和请求次数，并用模拟响应生成 Word，核对平均值 5 和极差 6。它还会核对两张合成图片的实际请求顺序、像素文件摘要和零工具声明。该测试不能验证线上 Google 账号权限或模型的作答质量。
