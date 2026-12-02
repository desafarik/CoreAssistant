from pathlib import Path

import pytest

from coreassistant.tools.hub import ToolHub
from coreassistant.tools.policy import Decision, Grant, Policy
from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec


def spec(tool_id, risk=Risk.READ, trust="trusted", timeout=5.0):
    return ToolSpec(id=tool_id, title=tool_id, description="d", risk=risk, result_trust=trust,
                    timeout_s=timeout,
                    input_schema={"type": "object", "required": ["x"],
                                  "properties": {"x": {"type": "integer"}}})


CTX = ToolContext(run_id="r", principal="secretary", workspace=Path("."))


@pytest.fixture
def hub():
    h = ToolHub()
    h.register(FunctionTool(spec("demo.echo"), lambda a, c: f"x={a['x']}"))
    h.register(FunctionTool(spec("demo.web", trust="untrusted"), lambda a, c: "page"))

    def boom(a, c):
        raise RuntimeError("kaboom")

    h.register(FunctionTool(spec("demo.boom"), boom))
    return h


async def test_invoke_ok_and_function_name_mapping(hub):
    res = await hub.invoke("demo__echo", '{"x": 5}', CTX)
    assert res == ToolResult("x=5")


async def test_invalid_args_are_reported_not_raised(hub):
    assert (await hub.invoke("demo__echo", '{"x": "five"}', CTX)).is_error
    assert (await hub.invoke("demo__echo", "{not json", CTX)).is_error
    assert (await hub.invoke("nope__nope", "{}", CTX)).is_error


async def test_tool_exception_becomes_error_result(hub):
    res = await hub.invoke("demo__boom", '{"x": 1}', CTX)
    assert res.is_error and "kaboom" in res.content


async def test_untrusted_flag_comes_from_spec(hub):
    assert (await hub.invoke("demo__web", '{"x": 1}', CTX)).untrusted


def test_duplicate_registration_rejected(hub):
    with pytest.raises(ValueError):
        hub.register(FunctionTool(spec("demo.echo"), lambda a, c: ""))


def test_tool_id_format_enforced():
    with pytest.raises(ValueError):
        spec("NoNamespace")


def test_policy_default_deny_and_toolset():
    policy = Policy({"secretary": [Grant("files.*", Risk.REVERSIBLE)]})
    specs = [spec("files.read"), spec("web.search"), spec("files.delete", Risk.CONFIRM)]
    assert policy.toolset_for("secretary", specs) == ["files.read", "files.delete"]
    assert policy.toolset_for("automation:x", specs) == []
    assert policy.evaluate("secretary", specs[1], tainted=False).decision == Decision.DENY


def test_policy_risk_and_taint():
    policy = Policy({"secretary": [Grant("files.*", Risk.REVERSIBLE)]})
    read, write = spec("files.read"), spec("files.write", Risk.REVERSIBLE)
    delete = spec("files.delete", Risk.CONFIRM)
    assert policy.evaluate("secretary", write, tainted=False).decision == Decision.ALLOW
    assert policy.evaluate("secretary", delete, tainted=False).decision == Decision.NEEDS_APPROVAL
    # after untrusted content entered the run, L2+ needs approval; reading stays allowed
    assert policy.evaluate("secretary", write, tainted=True).decision == Decision.NEEDS_APPROVAL
    assert policy.evaluate("secretary", read, tainted=True).decision == Decision.ALLOW
