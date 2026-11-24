"""Wire protocol between the orchestrator and the A2UI client.

This module is the single definition of the JSON-RPC 2.0 notification frames
streamed over Server-Sent Events. Previously frames were built as ad-hoc
dicts inline in the orchestrator, so nothing kept the backend and
``frontend/static/js/app.js`` in agreement on the schema. The ``METHOD``
names below are the contract the client switches on.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import AsyncIterator, Generator, Mapping, Sequence
from typing import Any, ClassVar, Final, TypeVar

JSONRPC_VERSION: Final = "2.0"
UI_SPEC_VERSION: Final = "0.9"

_T = TypeVar("_T")


@dataclasses.dataclass(frozen=True)
class Frame:
    """Base class: a JSON-RPC notification with a fixed method name."""

    METHOD: ClassVar[str] = ""

    def params(self) -> dict[str, Any]:
        """The ``params`` object, built from dataclass fields."""
        return dataclasses.asdict(self)

    def to_json(self) -> str:
        """Encodes the frame as a compact JSON-RPC 2.0 notification."""
        return json.dumps(
            {"jsonrpc": JSONRPC_VERSION, "method": self.METHOD, "params": self.params()},
            ensure_ascii=False,
            separators=(",", ":"),
        )


@dataclasses.dataclass(frozen=True)
class AgentThought(Frame):
    """An agent's reasoning step, shown in the execution trace."""

    METHOD: ClassVar[str] = "onAgentThought"
    author: str
    message: str


@dataclasses.dataclass(frozen=True)
class AgentDelegation(Frame):
    """A hand-off between agents, drawn in the topology tracker."""

    METHOD: ClassVar[str] = "onAgentDelegation"
    author: str
    target: str
    message: str


@dataclasses.dataclass(frozen=True)
class ToolCall(Frame):
    """A tool invocation and its arguments."""

    METHOD: ClassVar[str] = "onToolCall"
    author: str
    tool: str
    arguments: Mapping[str, Any]

    def params(self) -> dict[str, Any]:
        return {"author": self.author, "tool": self.tool, "arguments": dict(self.arguments)}


@dataclasses.dataclass(frozen=True)
class UiComponentDelivery(Frame):
    """A declarative UI component tree for the dynamic component factory."""

    METHOD: ClassVar[str] = "onUiComponentDelivery"
    author: str
    payload: Mapping[str, Any]
    ui_specification: str = UI_SPEC_VERSION

    def params(self) -> dict[str, Any]:
        return {
            "author": self.author,
            "ui_specification": self.ui_specification,
            "payload": dict(self.payload),
        }


@dataclasses.dataclass(frozen=True)
class PipelineError(Frame):
    """A structured failure. The message is safe to display to users."""

    METHOD: ClassVar[str] = "onError"
    author: str
    phase: str
    message: str


@dataclasses.dataclass(frozen=True)
class RunComplete(Frame):
    """Terminal frame. Lets the client close the stream deliberately instead
    of waiting for EventSource's reconnect-on-close behaviour."""

    METHOD: ClassVar[str] = "onRunComplete"
    session_id: str
    status: str


def table(title: str, headers: Sequence[str], rows: Sequence[Sequence[str]]) -> dict[str, Any]:
    """Builds an A2UI ``Table`` component."""
    return {"type": "Table", "title": title, "headers": list(headers),
            "rows": [list(r) for r in rows]}


def card(title: str, content: str) -> dict[str, Any]:
    """Builds an A2UI ``Card`` component (content is rendered as plain text)."""
    return {"type": "Card", "title": title, "content": content}


def tabs(component_id: str, components: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Builds an A2UI ``Tabs`` container."""
    return {"type": "Tabs", "id": component_id, "components": [dict(c) for c in components]}


def to_sse(frame: Frame) -> str:
    """Formats one frame as an SSE ``data:`` event.

    ``json.dumps`` escapes newlines inside strings, so the payload is always
    a single line and can't be split into multiple SSE fields.
    """
    return f"data: {frame.to_json()}\n\n"


def iterate_async(source: AsyncIterator[_T]) -> Generator[_T, None, None]:
    """Drives an async iterator from synchronous (WSGI) code, item by item.

    Each item is yielded as soon as it's produced, so the client sees
    progress in real time. If the consumer stops early (client disconnect
    raises ``GeneratorExit``), the async iterator is closed so the pipeline
    can clean up, and the private event loop is always closed.
    """
    loop = asyncio.new_event_loop()
    try:
        while True:
            try:
                item = loop.run_until_complete(anext(source))
            except StopAsyncIteration:
                return
            yield item
    finally:
        aclose = getattr(source, "aclose", None)
        if aclose is not None:
            loop.run_until_complete(aclose())
        loop.close()
