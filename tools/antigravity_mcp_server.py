"""MCP bridge: expose the local Antigravity SDK agent as a Codex tool.

The bridge deliberately runs one task per MCP call. The caller must provide an
explicit workspace, and Antigravity is instructed to report its changes and
tests instead of silently performing deployment or destructive operations.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from google.antigravity import Agent, LocalAgentConfig
from mcp.server.fastmcp import FastMCP


SERVER_NAME = "antigravity-gemini-worker"
mcp = FastMCP(SERVER_NAME)


def _workspace(path: str) -> Path:
    workspace = Path(path).expanduser().resolve()
    if not workspace.is_dir():
        raise ValueError(f"Workspace does not exist or is not a directory: {workspace}")
    return workspace


async def _run_agent(task: str, workspace: Path, model: str | None) -> str:
    instructions = (
        "You are a coding subagent working under an orchestrator. "
        "Work only inside the supplied workspace. Do not deploy, delete broad paths, "
        "change secrets, or rewrite unrelated user changes. Inspect before editing. "
        "Run focused tests when possible. Finish with a concise report containing "
        "changed files, commands run, test results, and remaining risks."
    )
    config = LocalAgentConfig(
        system_instructions=instructions,
        workspaces=[str(workspace)],
        model=model or os.getenv("ANTIGRAVITY_MODEL") or "gemini-flash",
    )
    async with Agent(config) as agent:
        response = await agent.chat(task)
        return await response.text()


@mcp.tool()
async def run_antigravity_task(
    task: str,
    workspace: str,
    model: str = "gemini-flash",
) -> str:
    """Run a focused coding task using the local Antigravity Gemini agent."""
    if not task.strip():
        raise ValueError("task must not be empty")
    selected_workspace = _workspace(workspace)
    return await _run_agent(task, selected_workspace, model.strip() or None)


if __name__ == "__main__":
    mcp.run(transport="stdio")
