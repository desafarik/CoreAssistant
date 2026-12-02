"""Helpers to fake an OpenAI-compatible streaming endpoint with httpx.MockTransport."""

import json

import httpx


def sse(chunks: list[dict], *, done: bool = True) -> bytes:
    lines = [": OPENROUTER PROCESSING", ""]
    for c in chunks:
        lines += [f"data: {json.dumps(c, ensure_ascii=False)}", ""]
    if done:
        lines += ["data: [DONE]", ""]
    return "\n".join(lines).encode()


def text_chunks(text: str, *, model: str = "m", cost: float = 0.001) -> list[dict]:
    out = [{"model": model, "choices": [{"delta": {"content": ch}}]} for ch in text]
    out.append({"model": model, "choices": [{"delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": len(text), "cost": cost}})
    return out


def tool_chunks(name: str, args: dict, *, call_id: str = "c1", model: str = "m") -> list[dict]:
    raw = json.dumps(args, ensure_ascii=False)
    half = len(raw) // 2
    return [
        {"model": model, "choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": call_id, "function": {"name": name, "arguments": raw[:half]}}]}}]},
        {"model": model, "choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": raw[half:]}}]}}]},
        {"model": model, "choices": [{"delta": {}, "finish_reason": "tool_calls"}],
         "usage": {"prompt_tokens": 20, "completion_tokens": 5, "cost": 0.002}},
    ]


def transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)
