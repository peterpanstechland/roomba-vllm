"""Agent — single-step patrol decision loop.

Pulls a frame from a ``FrameBus`` (or any source you hand it), runs one
tool-calling VLM inference, validates the model's tool calls against the
patrol pydantic schemas, and emits structured ``AgentEvent``s through an
``EventSink`` (in-memory ring buffer + WS fan-out today, MQTT later).

The package is deliberately backend-agnostic: hand it any ``FrameProvider``
and any ``EventSink`` and it works. Gateway wires it to the live ``FrameBus``
and the WS broadcaster; the CLI wires it to a single fixture file.
"""

from agent.events import AgentStepResult
from agent.providers import FrameProvider, FrameBusProvider, StaticFrameProvider
from agent.service import AgentService
from agent.settings import AgentSettings
from agent.sinks import EventSink, RingBufferEventSink

__all__ = [
    "AgentService",
    "AgentSettings",
    "AgentStepResult",
    "EventSink",
    "FrameBusProvider",
    "FrameProvider",
    "RingBufferEventSink",
    "StaticFrameProvider",
]
