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

## MCP 工具

程序支持通过 stdio 连接 MCP 服务。编辑 `mcp_servers.json` 配置服务命令、参数和环境变量，示例配置连接本机的文件系统 MCP 服务：

```json
{
  "filesystem": {
    "command": "cmd",
    "args": ["/c", "npx", "-y", "@modelcontextprotocol/server-filesystem", "./workspace"],
    "env": {}
  }
}
```

运行该示例需要安装 Node.js。也可以把 `command` 和 `args` 改成其他 stdio MCP 服务的启动方式。程序会将已连接服务提供的工具交给 LLM，并在模型请求时调用相应工具。没有 `mcp_servers.json` 时，程序仍可作为普通聊天 Agent 运行。
