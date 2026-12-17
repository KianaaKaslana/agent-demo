# 最小 LLM Agent

这是一个按 OpenAI 兼容协议接入中转站的最小 Python Agent。

## 目录

```text
agent-demo/
├── agent/
│   ├── core.py       # Agent 对话状态和运行逻辑
│   ├── llm.py        # OpenAI 兼容接口客户端
│   ├── mcp_client.py # MCP stdio 客户端与工具桥接
│   └── settings.py   # 环境变量配置
├── app.py            # 命令行入口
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
