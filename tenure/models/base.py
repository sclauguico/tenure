from dataclasses import dataclass, field


class ModelError(Exception):
    pass


class Transient(ModelError):
    """5xx, timeouts, connection drops. Worth another try or another model."""


class Permanent(ModelError):
    """Bad request, bad key, model gone. Retrying the same model won't help."""


class RateLimited(ModelError):
    def __init__(self, retry_after: float, msg: str = "429"):
        super().__init__(f"{msg} (retry after {retry_after:.0f}s)")
        self.retry_after = retry_after


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class Reply:
    model: str
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
