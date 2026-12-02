"""First-party native tools: files, web, python sandbox (registered into the Tool Hub)."""

from coreassistant.tools.builtin import files, python_sandbox, web
from coreassistant.tools.hub import ToolHub


def register_all(hub: ToolHub, *, sandbox_image: str = "coreassistant-sandbox:1") -> None:
    for module in (files, web):
        for tool in module.tools():
            hub.register(tool)
    hub.register(python_sandbox.make_tool(sandbox_image))
