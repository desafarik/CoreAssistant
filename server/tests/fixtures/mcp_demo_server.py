"""Tiny MCP server (stdio) used by the integration tests."""

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

server = MCPServer("demo-notes")
NOTES: list[str] = []


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def list_notes() -> str:
    """Список заметок."""
    return "\n".join(NOTES) or "(пусто)"


@server.tool(annotations=ToolAnnotations(destructive_hint=True))
def clear_notes() -> str:
    """Удалить все заметки."""
    NOTES.clear()
    return "очищено"


@server.tool()
def add_note(text: str) -> str:
    """Добавить заметку."""
    NOTES.append(text)
    return f"добавлено: {text}"


if __name__ == "__main__":
    server.run("stdio")
