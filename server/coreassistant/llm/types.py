"""Types shared by the LLM Gateway and its callers.

Messages and tool schemas use the OpenAI chat-completions wire format (plain dicts):
every provider adapter speaks it, and it is what the agent runtime persists.
"""

from dataclasses import dataclass, field
from typing import Literal


@dataclass(slots=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float | None = None  # None: provider did not report cost


@dataclass(slots=True)
class ContentDelta:
    text: str
    type: Literal["content"] = "content"


@dataclass(slots=True)
class ReasoningDelta:
    text: str
    type: Literal["reasoning"] = "reasoning"


@dataclass(slots=True)
class ToolCallPart:
    """A fragment of a streamed tool call; arguments arrive in pieces per ``index``."""

    index: int
    id: str = ""
    name: str = ""
    arguments: str = ""
    type: Literal["tool_call_part"] = "tool_call_part"


@dataclass(slots=True)
class StreamDone:
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    provider: str = ""
    finish_reason: str | None = None
    type: Literal["done"] = "done"


StreamEvent = ContentDelta | ReasoningDelta | ToolCallPart | StreamDone


@dataclass(slots=True)
class CallContext:
    """Who is calling: used for accounting and budgets."""

    run_id: str | None = None
    principal: str = "system"


@dataclass(slots=True)
class CallRecord:
    """One finished (or failed) provider call, handed to a UsageRecorder."""

    role: str
    model: str
    provider: str
    ctx: CallContext
    usage: Usage
    latency_ms: int
    ttft_ms: int | None
    status: Literal["ok", "error"]
    error: str | None = None


@dataclass(slots=True)
class ChatResult:
    content: str
    tool_calls: list[dict]
    usage: Usage
    model: str


class LLMError(Exception):
    """Base error of the gateway."""


class ProviderError(LLMError):
    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class LLMTimeout(ProviderError):
    def __init__(self, message: str):
        super().__init__(message, retryable=True)


class BudgetExceeded(LLMError):
    """A spend limit would be exceeded; the call is not made."""


class RoleNotConfigured(LLMError):
    pass
