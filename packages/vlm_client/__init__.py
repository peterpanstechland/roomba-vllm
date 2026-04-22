"""OpenAI-compatible client for any VLM backend (Ollama / vLLM / NIM / cloud).

Mirror of the abstraction NVIDIA-AI-IOT/live-vlm-webui uses, but slimmer and
configured via pydantic-settings (see ``packages/vlm_client/settings.py``).
"""

from vlm_client.service import (
    TokenCallback,
    TokenEvent,
    ToolCall,
    VLMResult,
    VLMService,
    VLMStreamResult,
    VLMToolResult,
)
from vlm_client.session import ResultCallback, SessionStats, VLMSession
from vlm_client.settings import VLMSettings
from vlm_client.tools import (
    PATROL_SYSTEM_PROMPT,
    PATROL_TOOL_MODELS,
    ReportHazard,
    ReportObservation,
    RequestHelp,
    build_openai_tools,
    model_for_tool,
)

__all__ = [
    "PATROL_SYSTEM_PROMPT",
    "PATROL_TOOL_MODELS",
    "ReportHazard",
    "ReportObservation",
    "RequestHelp",
    "ResultCallback",
    "SessionStats",
    "TokenCallback",
    "TokenEvent",
    "ToolCall",
    "VLMResult",
    "VLMService",
    "VLMSession",
    "VLMSettings",
    "VLMStreamResult",
    "VLMToolResult",
    "build_openai_tools",
    "model_for_tool",
]
