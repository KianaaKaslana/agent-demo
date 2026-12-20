# 最小 LLM Agent

这是一个按 OpenAI 兼容协议接入中转站的最小 Python Agent。

## 目录

```text
agent-demo/
├── agent/
│   ├── core.py       # Agent 对话状态和运行逻辑
│   ├── llm.py        # OpenAI 兼容接口客户端
│   ├── mcp_client.py # MCP stdio 客户端与工具桥接
│   ├── settings.py   # 环境变量配置
│   ├── web_app.py    # FastAPI Web 入口
│   └── web_session.py # Web 会话和流式事件管理
├── app.py            # 命令行入口
├── static/            # Web 聊天页面
├── .env.example      # 配置示例
├── mcp_servers.example.json # MCP 服务配置示例
└── requirements.txt  # Python 依赖
```

## 运行

在仓库目录执行以下命令：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
Copy-Item mcp_servers.example.json mcp_servers.json
```

然后编辑 `.env`，填写中转站的 API Key、Base URL 和模型名，再运行：

```powershell
python app.py
```

系统提示词通过 `.env` 中的 `SYSTEM_PROMPT` 配置，修改后重新启动程序即可生效：

```env
SYSTEM_PROMPT=你是一个专注于 Python 编程的助手，请给出简洁、可运行的示例。
```

中转站需要提供 OpenAI 风格的 `chat.completions` 接口和工具调用能力。`LLM_BASE_URL` 一般填写到接口的 `/v1` 根路径。
Agent 会逐段输出模型回复，因此中转站需要支持流式响应。

## Web 界面

Web 聊天界面使用 Vue 3 和 FastAPI。前端依赖随静态文件加载，启动 Web 服务即可使用。
助手回复支持常见 Markdown，包括表格、列表、标题和代码块。
对话历史和用量保存在本地 SQLite，图片保存在 `.data/chat-images/`。重启后可从左侧列表打开对话、查看图片和下载原图。

### 运行 Web 服务器

在仓库目录执行：

```powershell
# mcp_servers.json 启用了 GitHub MCP 时需要这一行
$env:GITHUB_PERSONAL_ACCESS_TOKEN = gh auth token
python -m pip install -r requirements.txt
python -m uvicorn agent.web_app:app --reload --host 127.0.0.1 --port 8000
```

然后在浏览器中打开 http://127.0.0.1:8000 即可使用聊天界面。

如果暂时不使用 GitHub MCP，可以在本地 `mcp_servers.json` 中移除 `github` 配置后再启动。不要把访问令牌写进仓库文件。

### 参考图和生成图片

点击输入区「图片」可在一条消息里附上最多 4 张静态 PNG、JPEG、WebP，单张最大 10 MB。附图后提问「这是什么」等问题时，图片会随该轮消息发送给聊天模型。`LLM_MODEL` 和聊天中转站需要支持 OpenAI 兼容的图片输入。

生成和编辑图片通过 `mcp-image` 完成。在本地 `mcp_servers.json` 配置图片 MCP，并在 `.env` 填写 `IMAGE_API_KEY`。图片 MCP 的 `OPENAI_BASE_URL` 填生图中转站的 OpenAI 兼容地址，通常以 `/v1` 结尾。连接后，可点击输入区「生图」或「改图」，也可直接输入「生成一张日落插画」等明确请求。生成的图片可打开预览、下载，或通过「用作参考」加到下一条消息。

Node.js 22 或以上版本可用以下命令安装图片和 Playwright MCP：

```powershell
npm install --prefix .tools/mcp-image --save-exact mcp-image@0.20.1
npm install --prefix .tools/playwright-mcp --save-exact @playwright/mcp@0.0.88
```

Playwright MCP 使用本机 Chrome 或 Edge。若没有可用浏览器，执行 `.\.tools\playwright-mcp\node_modules\.bin\playwright.cmd install chrome`。将以下配置加入本地 `mcp_servers.json` 的顶层对象：

```json
{
  "mcp-image": {
    "enabled_if_env": "IMAGE_API_KEY",
    "command": "node",
    "args": [".tools/mcp-image/node_modules/mcp-image/dist/index.js"],
    "env": {
      "OPENAI_API_KEY": "${IMAGE_API_KEY}",
      "OPENAI_BASE_URL": "https://your-image-relay.example.com/v1",
      "IMAGE_PROVIDER": "openai",
      "SKIP_PROMPT_ENHANCEMENT": "true",
      "IMAGE_OUTPUT_DIR": "./.data/generated-images"
    }
  },
  "playwright": {
    "enabled_if_env": "IMAGE_API_KEY",
    "command": "node",
    "args": [
      ".tools/playwright-mcp/node_modules/@playwright/mcp/cli.js",
      "--headless",
      "--browser",
      "chrome",
      "--snapshot-mode",
      "none",
      "--output-dir",
      ".data/playwright-mcp"
    ],
    "env": {},
    "disabled_tools": ["browser_run_code_unsafe"]
  }
}
```

`mcp-image@0.20.1` 的 OpenAI provider 默认使用 `gpt-image-2.6-flare` 或 `gpt-image-2.6-sunburst`。如果中转站使用不同的模型 ID，可在图片 MCP 的 Node 参数中加入 `--import` 和 `./integrations/mcp-image/relay-models.mjs`，放在 MCP 入口文件前。然后在该 MCP 的 `env` 中配置 `IMAGE_MODEL_FLARE` 和 `IMAGE_MODEL_SUNBURST` 为中转站列出的 ID。这个配置同时适用于生成和编辑图片。

没有附图的生图请求会先由聊天模型判断是否涉及指定人物。人物请求会在同一轮通过 Playwright MCP 打开 Bing 图片搜索，让聊天模型核对最多 6 张候选缩略图，并将匹配的缩略图作为外貌参考交给图片 MCP。成功后，页面会展示参考缩略图、图片标题和来源链接。找不到可靠匹配的图片时会在本轮说明原因。人物识别和图片匹配需要支持视觉输入的聊天模型。Playwright MCP 可通过 `--proxy-server` 配置代理。

### 上下文和 Token

- 「上下文」显示消息和工具定义的 UTF-8 序列化大小。「最近请求输入」显示最近一次模型响应报告的输入 Token。
- 「本轮」累加一轮内各次聊天模型请求的输入和输出 Token，包含生图前的人物识别和参考图核验。「会话累计」累加该会话已保存的用量。图片 API 的计费由生图中转站记录。
- 流式响应由 SSE 推送。等待模型或调用工具时会显示动画。中转站少报或未返回 Token 时，界面会显示已知部分或「中转站未返回」。

## MCP 工具

程序支持通过 stdio 连接 MCP 服务。`mcp_servers.example.json` 包含文件系统和 GitHub MCP Server 示例。复制为 `mcp_servers.json` 后可按需编辑服务命令、参数和环境变量：

```json
{
  "filesystem": {
    "command": "cmd",
    "args": ["/c", "npx", "-y", "@modelcontextprotocol/server-filesystem", "./workspace"],
    "env": {}
  },
  "github": {
    "command": ".tools/github-mcp-server.exe",
    "args": ["stdio"],
    "env": {
      "GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_PERSONAL_ACCESS_TOKEN}",
      "GITHUB_READ_ONLY": "1",
      "GITHUB_TOOLSETS": "repos,issues,pull_requests"
    }
  }
}
```

文件系统示例需要 Node.js。GitHub 示例需要下载官方 Windows x64 发布包，按同一版本的 checksums 文件校验后，将其中的 `github-mcp-server.exe` 放入 `.tools` 目录。[官方发布页](https://github.com/github/github-mcp-server/releases)

启动前设置 `GITHUB_PERSONAL_ACCESS_TOKEN`。PowerShell 可从已登录的 GitHub CLI 临时读取令牌：

```powershell
$env:GITHUB_PERSONAL_ACCESS_TOKEN = gh auth token
python app.py
```

GitHub 服务示例启用了只读模式，并仅启用仓库、Issue 和 Pull Request 工具集。令牌通过环境变量传递，不写入 MCP 配置文件。也可以把 `command` 和 `args` 改为其他 stdio MCP 服务的启动方式。没有 `mcp_servers.json` 时，程序仍可作为普通聊天 Agent 运行。
