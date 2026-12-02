import json

from coreassistant.llm.normalize import normalize_message


def test_plain_text_passthrough():
    assert normalize_message({"content": "Привет"}) == {"content": "Привет", "tool_calls": []}


def test_invoke_markup_becomes_tool_call():
    msg = {"content": 'Сейчас поищу <invoke name="web__search">'
                      '<parameter name="query">погода Казань</parameter></invoke>'}
    out = normalize_message(msg)
    assert out["content"] == "Сейчас поищу"
    assert len(out["tool_calls"]) == 1
    call = out["tool_calls"][0]
    assert call["function"]["name"] == "web__search"
    assert json.loads(call["function"]["arguments"]) == {"query": "погода Казань"}


def test_function_call_parts_in_content():
    msg = {"content": [
        {"type": "text", "text": "Ок"},
        {"type": "function_call", "name": "files__read", "arguments": {"path": "a.txt"}},
    ]}
    out = normalize_message(msg)
    assert out["content"] == "Ок"
    assert out["tool_calls"][0]["function"]["name"] == "files__read"
    assert json.loads(out["tool_calls"][0]["function"]["arguments"]) == {"path": "a.txt"}


def test_stray_tags_are_stripped_when_tool_calls_exist():
    msg = {"content": "текст <invoke name=\"x\">", "tool_calls": [
        {"id": "1", "function": {"name": "x", "arguments": "{}"}}]}
    out = normalize_message(msg)
    assert out["content"] == "текст"
    assert out["tool_calls"][0]["id"] == "1"
