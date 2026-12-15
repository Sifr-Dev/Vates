"""Vates: a replayable, guarded, evaluable LLM agent runtime."""

from .async_api import AsyncRuntime, acomplete, areplay
from .guardrails import Redactor, scan_injection
from .models import ModelResponse, ScriptedModel
from .plan import Plan, PlanError, Step
from .runtime import Budgets, RunResult, Runtime
from .store import Store
from .tools import Tool, ToolPolicy, ToolRegistry
from .trace import read_trace

__version__ = "0.1.0"

__all__ = [
    "AsyncRuntime",
    "Budgets",
    "ModelResponse",
    "Plan",
    "PlanError",
    "Redactor",
    "RunResult",
    "Runtime",
    "ScriptedModel",
    "Step",
    "Store",
    "Tool",
    "ToolPolicy",
    "ToolRegistry",
    "__version__",
    "acomplete",
    "areplay",
    "read_trace",
    "scan_injection",
]
