# Antigravity MCP bridge

This exposes the local Antigravity SDK agent to an MCP client such as Codex.

## Local check

```bash
.venv-antigravity/bin/python tools/antigravity_mcp_server.py
```

The process speaks MCP over stdio and is intended to be launched by the MCP
client, not opened as a normal HTTP server.

## Client configuration

Use the absolute path to this repository and the Python 3.11 virtualenv:

```json
{
  "mcpServers": {
    "antigravity-gemini-worker": {
      "command": "/Users/affa/Desktop/accounts create/affaX_helper/.venv-antigravity/bin/python",
      "args": [
        "/Users/affa/Desktop/accounts create/affaX_helper/tools/antigravity_mcp_server.py"
      ]
    }
  }
}
```

The first real task may require signing in to Antigravity or configuring the
Google credentials expected by the local SDK. Never put those credentials in
this file or in Git.
