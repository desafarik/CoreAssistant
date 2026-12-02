"""Normalization of LLM responses into standard OpenAI tool calls.

Ported as-is from CrewAI Hub ``services/llm_client.py`` (docs/donor-inventory.md).

Some OpenRouter models (esp. free tiers) do not return tool calls in the
structured ``message.tool_calls`` field. Instead they either:

1. put function_call blocks inside ``message.content`` as a list of typed parts, or
2. write literal ``<invoke name="...">`` XML markup into the content text.

Both forms would otherwise flow through as the model's "final answer" (raw
junk in chat). We normalize them back into standard OpenAI tool_calls here.
"""

import json
import re

_INVOKE_CALL_RE = re.compile(r"<invoke\s+name=\"([^\"]+)\"[^>]*>(.*?)</invoke>", re.DOTALL)
_INVOKE_PARAM_RE = re.compile(r"<parameter\s+name=\"([^\"]*)\"[^>]*>(.*?)</parameter>", re.DOTALL)
_INVOKE_TAG_RE = re.compile(r"</?(?:dots_function_call|invoke|parameter)\b[^>]*>")


def content_to_text(content) -> str:
    """Collapse a string or a list of typed content parts into plain text.
    tool/function-call parts are dropped (they are converted separately)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict):
                ptype = part.get("type")
                if ptype in (None, "text"):
                    out.append(str(part.get("text", "")))
            elif isinstance(part, str):
                out.append(part)
        return "\n".join(p for p in out if p)
    return str(content or "")


def _part_to_tool_call(part: dict, index: int):
    if not isinstance(part, dict):
        return None
    if part.get("type") not in ("function_call", "tool_call"):
        return None
    fn = part.get("function") or {}
    name = part.get("name") or fn.get("name") or ""
    if not name:
        return None
    args = part.get("arguments", fn.get("arguments", {}))
    if isinstance(args, (dict, list)):
        args = json.dumps(args, ensure_ascii=False)
    elif args is None:
        args = "{}"
    else:
        args = str(args)
    return {
        "id": part.get("id") or f"call_part_{index}",
        "type": "function",
        "function": {"name": name, "arguments": args},
    }


def parse_invoke_markup(text: str):
    """Parse literal <invoke name="..."> blocks into standard tool calls.
    Returns (tool_calls, cleaned_text)."""
    calls = []
    cleaned = text
    for i, m in enumerate(_INVOKE_CALL_RE.finditer(text)):
        name = m.group(1).strip()
        body = m.group(2)
        if not name:
            continue
        args = {}
        for pm in _INVOKE_PARAM_RE.finditer(body):
            args[pm.group(1).strip()] = pm.group(2).strip()
        if not args:
            positional = _INVOKE_PARAM_RE.findall(body)
            if positional:
                args = {"arg": positional[0][1].strip()}
        calls.append({
            "id": f"call_invoke_{i}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
        })
        cleaned = cleaned.replace(m.group(0), "")
    return calls, _INVOKE_TAG_RE.sub("", cleaned).strip()


def normalize_tool_calls(tool_calls) -> list[dict]:
    out = []
    for i, tc in enumerate(tool_calls or []):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        name = tc.get("name") or fn.get("name") or ""
        if not name:
            continue
        args = tc.get("arguments")
        if args is None and "arguments" in fn:
            args = fn["arguments"]
        if isinstance(args, (dict, list)):
            args = json.dumps(args, ensure_ascii=False)
        elif args is None:
            args = "{}"
        else:
            args = str(args)
        out.append({
            "id": tc.get("id") or f"call_gen_{i}",
            "type": "function",
            "function": {"name": name, "arguments": args},
        })
    return out


def normalize_message(msg: dict) -> dict:
    """Turn any message shape (string content / parts list / textual <invoke>
    markup) into {'content': str, 'tool_calls': [normalized]}."""
    content = msg.get("content")
    tool_calls = list(msg.get("tool_calls") or [])

    if isinstance(content, list):
        text_parts = []
        for i, part in enumerate(content):
            if isinstance(part, dict) and part.get("type") in ("function_call", "tool_call"):
                tc = _part_to_tool_call(part, i)
                if tc:
                    tool_calls.append(tc)
            else:
                text_parts.append(part)
        content = content_to_text(text_parts)

    if content and not tool_calls and _INVOKE_CALL_RE.search(str(content)):
        markup_calls, cleaned = parse_invoke_markup(str(content))
        if markup_calls:
            tool_calls = markup_calls
            content = cleaned
    elif content and ("<invoke" in str(content) or "dots_function_call" in str(content)):
        content = _INVOKE_TAG_RE.sub("", str(content)).strip()

    return {"content": content_to_text(content) or "",
            "tool_calls": normalize_tool_calls(tool_calls)}
