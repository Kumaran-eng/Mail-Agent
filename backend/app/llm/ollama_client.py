from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

import httpx

from ..config import settings


class OllamaUnavailableError(RuntimeError):
    """Ollama is stopped, unreachable, or does not have the selected local model."""


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class ModelReply:
    text: str
    function_calls: list[ToolCall]
    message: dict[str, Any]


class OllamaClient:
    """Local Ollama client using its native chat and tool-calling API."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        self.client = client or httpx.Client(base_url=settings.ollama_base_url, timeout=settings.ollama_timeout_seconds)

    def _chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self.client.post("/api/chat", json=payload)
        except httpx.HTTPError as error:
            raise OllamaUnavailableError(
                f"Ollama is not reachable at {settings.ollama_base_url}. Start Ollama and verify {settings.ollama_model} is installed."
            ) from error
        if response.status_code >= 400:
            detail = response.text[:300]
            raise OllamaUnavailableError(f"Ollama request failed ({response.status_code}): {detail}")
        try:
            return response.json()
        except ValueError as error:
            raise OllamaUnavailableError("Ollama returned an invalid response.") from error

    def generate(self, history: list[dict[str, Any]], system_instruction: str, tools: list[dict[str, Any]]) -> ModelReply:
        response = self._chat({
            "model": settings.ollama_model,
            "messages": self._messages(history, system_instruction),
            "tools": tools,
            "stream": False,
            "think": False,
            "options": {"num_predict": settings.ollama_max_tokens},
        })
        message = response.get("message") or {}
        calls: list[ToolCall] = []
        native_calls: list[dict[str, Any]] = []
        for index, call in enumerate(message.get("tool_calls") or []):
            function = call.get("function") or {}
            name = str(function.get("name") or "")
            args = function.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            if not isinstance(args, dict) or not name:
                continue
            calls.append(ToolCall(f"call_{uuid.uuid4().hex}", name, args))
            native_calls.append({"type": "function", "function": {"index": index, "name": name, "arguments": args}})
        assistant_message: dict[str, Any] = {"role": "assistant", "content": str(message.get("content") or "")}
        if native_calls:
            assistant_message["tool_calls"] = native_calls
        return ModelReply(assistant_message["content"], calls, assistant_message)

    def plan(self, goal: str, system_instruction: str) -> dict[str, Any]:
        prompt = (
            "Plan the safest useful next actions for this goal. Do not execute tools. "
            "Return JSON only with this shape: {\"summary\": string, \"steps\": "
            "[{\"tool\": string, \"purpose\": string, \"risk\": string}]}. Goal: " + goal
        )
        response = self._chat({
            "model": settings.ollama_model,
            "messages": [{"role": "system", "content": system_instruction}, {"role": "user", "content": prompt}],
            "format": "json",
            "stream": False,
            "think": False,
            "options": {"num_predict": settings.ollama_max_tokens},
        })
        try:
            return json.loads((response.get("message") or {}).get("content") or "{}")
        except json.JSONDecodeError:
            return {"summary": "Plan unavailable; execute conservatively.", "steps": []}

    def summarize_emails(self, emails: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not emails:
            return []
        compact = [{"id": item.get("id", ""), "from": item.get("from", ""), "subject": item.get("subject", ""), "snippet": str(item.get("snippet", ""))[:240]} for item in emails]
        prompt = (
            "Summarize and rank these inbox emails by importance for a busy user. Return JSON only with shape: "
            "{\"items\": [{\"id\": string, \"importance\": \"most_important\"|\"important\"|\"normal\"|\"low\", "
            "\"category\": string, \"summary\": string}]}. "
            "Use most_important for urgent deadlines, security, bills, meetings; important for direct work/opportunities; "
            "normal for updates/receipts; low for promos/newsletters. Each summary must be under 150 characters. "
            f"Emails: {json.dumps(compact, ensure_ascii=False)}"
        )
        response = self._chat({
            "model": settings.ollama_model,
            "messages": [{"role": "system", "content": "You triage inbox emails accurately and concisely."}, {"role": "user", "content": prompt}],
            "format": "json",
            "stream": False,
            "think": False,
            "options": {"num_predict": settings.ollama_max_tokens},
        })
        try:
            items = json.loads((response.get("message") or {}).get("content") or "{}").get("items", [])
            return items if isinstance(items, list) else []
        except json.JSONDecodeError:
            return []

    @staticmethod
    def web_search(_query: str) -> dict[str, Any]:
        return {"error": "Web search is not configured for the local Ollama model."}

    @staticmethod
    def _messages(history: list[dict[str, Any]], system_instruction: str) -> list[dict[str, Any]]:
        """Convert old OpenAI-style persisted turns to Ollama's native tool format."""
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_instruction}]
        tool_names: dict[str, str] = {}
        for source in history:
            role = source.get("role")
            if role == "assistant":
                message: dict[str, Any] = {"role": "assistant", "content": str(source.get("content") or "")}
                calls = []
                for index, call in enumerate(source.get("tool_calls") or []):
                    function = call.get("function") or {}
                    name = str(function.get("name") or "")
                    args = function.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {}
                    if name and isinstance(args, dict):
                        calls.append({"type": "function", "function": {"index": index, "name": name, "arguments": args}})
                        if call.get("id"):
                            tool_names[str(call["id"])] = name
                if calls:
                    message["tool_calls"] = calls
                messages.append(message)
            elif role == "tool":
                name = source.get("tool_name") or tool_names.get(str(source.get("tool_call_id", "")))
                if name:
                    messages.append({"role": "tool", "tool_name": name, "content": str(source.get("content") or "")})
            elif role == "user":
                messages.append({"role": "user", "content": str(source.get("content") or "")})
        return messages
