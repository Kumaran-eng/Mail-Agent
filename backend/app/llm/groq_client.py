from __future__ import annotations

import json
import re
import uuid
from typing import Any

import httpx

from ..config import settings
from .ollama_client import ModelReply, ToolCall


class GroqUnavailableError(RuntimeError):
    """Groq API is unconfigured, unreachable, rate-limited, or returned an error."""


class GroqClient:
    """Groq OpenAI-compatible chat and tool-calling client (default: openai/gpt-oss-120b)."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        api_key: str | None = None,
        model: str | None = None,
    ) -> None:
        self.api_key = (settings.groq_api_key if api_key is None else api_key).strip()
        self.model = (model or settings.groq_model).strip() or "openai/gpt-oss-120b"
        self.client = client or httpx.Client(
            base_url=settings.groq_base_url,
            timeout=settings.groq_timeout_seconds,
        )

    def _chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.api_key:
            raise GroqUnavailableError("GROQ_API_KEY is missing. Add GROQ_API_KEY to .env and restart the server.")
        try:
            response = self.client.post(
                "/chat/completions",
                json=payload,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
            )
        except httpx.HTTPError as error:
            raise GroqUnavailableError(f"Groq API is unreachable: {error}") from error

        if response.status_code >= 400:
            detail = self._error_detail(response)
            if response.status_code == 429:
                retry_after = response.headers.get("retry-after", "").strip()
                suffix = f" Retry in {retry_after} seconds." if retry_after.isdigit() else ""
                raise GroqUnavailableError(f"Groq rate limit (429): {detail}{suffix}")
            raise GroqUnavailableError(f"Groq request failed ({response.status_code}): {detail}")

        try:
            return response.json()
        except ValueError as error:
            raise GroqUnavailableError("Groq returned an invalid JSON response.") from error

    @staticmethod
    def _error_detail(response: httpx.Response) -> str:
        try:
            body = response.json()
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])[:300]
        except ValueError:
            pass
        return response.text[:300]

    def generate(self, history: list[dict[str, Any]], system_instruction: str, tools: list[dict[str, Any]]) -> ModelReply:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(history, system_instruction),
            "max_completion_tokens": settings.groq_max_tokens,
            "reasoning_effort": settings.groq_reasoning_effort,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        response = self._chat(payload)
        choices = response.get("choices") or []
        message = (choices[0].get("message") if choices else None) or {}
        calls: list[ToolCall] = []
        native_calls: list[dict[str, Any]] = []

        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            name = str(function.get("name") or "")
            raw_args = function.get("arguments")
            if isinstance(raw_args, dict):
                args = raw_args
            elif isinstance(raw_args, str) and raw_args.strip():
                try:
                    args = json.loads(raw_args)
                except json.JSONDecodeError:
                    args = {}
            else:
                args = {}
            if not name or not isinstance(args, dict):
                continue
            call_id = str(call.get("id") or f"call_{uuid.uuid4().hex}")
            calls.append(ToolCall(call_id, name, args))
            native_calls.append({
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            })

        content = self._strip_think(str(message.get("content") or ""))
        assistant_message: dict[str, Any] = {"role": "assistant", "content": content}
        if native_calls:
            assistant_message["tool_calls"] = native_calls
        return ModelReply(content, calls, assistant_message)

    def plan(self, goal: str, system_instruction: str) -> dict[str, Any]:
        prompt = (
            "Plan the safest useful next actions for this goal. Do not execute tools. "
            "Return JSON only with this shape: {\"summary\": string, \"steps\": "
            "[{\"tool\": string, \"purpose\": string, \"risk\": string}]}. Goal: " + goal
        )
        response = self._chat({
            "model": self.model,
            "messages": [{"role": "system", "content": system_instruction}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
            "max_completion_tokens": settings.groq_max_tokens,
            "reasoning_effort": settings.groq_reasoning_effort,
        })
        content = self._extract_content(response)
        try:
            parsed = json.loads(content or "{}")
            return parsed if isinstance(parsed, dict) else {"summary": "Plan unavailable; execute conservatively.", "steps": []}
        except json.JSONDecodeError:
            return {"summary": "Plan unavailable; execute conservatively.", "steps": []}

    def summarize_emails(self, emails: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not emails:
            return []
        compact = [
            {
                "id": item.get("id", ""),
                "from": item.get("from", ""),
                "subject": item.get("subject", ""),
                "snippet": str(item.get("snippet", ""))[:240],
            }
            for item in emails
        ]
        prompt = (
            "Summarize and rank these inbox emails by importance for a busy user. Return JSON only with shape: "
            "{\"items\": [{\"id\": string, \"importance\": \"most_important\"|\"important\"|\"normal\"|\"low\", "
            "\"category\": string, \"summary\": string}]}. "
            "Use most_important for urgent deadlines, security, bills, meetings; important for direct work/opportunities; "
            "normal for updates/receipts; low for promos/newsletters. Each summary must be under 150 characters. "
            f"Emails: {json.dumps(compact, ensure_ascii=False)}"
        )
        response = self._chat({
            "model": self.model,
            "messages": [
                {"role": "system", "content": "You triage inbox emails accurately and concisely. Output valid JSON only."},
                {"role": "user", "content": prompt},
            ],
            "response_format": {"type": "json_object"},
            "max_completion_tokens": settings.groq_max_tokens,
            "reasoning_effort": settings.groq_reasoning_effort,
        })
        content = self._extract_content(response)
        try:
            items = json.loads(content or "{}").get("items", [])
            return items if isinstance(items, list) else []
        except json.JSONDecodeError:
            return []

    def web_search(self, query: str) -> dict[str, Any]:
        if not self.api_key:
            return {"error": "Web search requires GROQ_API_KEY."}
        try:
            response = self._chat({
                "model": self.model,
                "messages": [
                    {"role": "system", "content": "Search for public facts concisely and cite sources."},
                    {"role": "user", "content": query},
                ],
                "tools": [{"type": "browser_search"}],
                "max_completion_tokens": settings.groq_max_tokens,
                "reasoning_effort": settings.groq_reasoning_effort,
            })
            return {"query": query, "summary": self._extract_content(response)}
        except GroqUnavailableError as error:
            return {"error": str(error)}

    @classmethod
    def _extract_content(cls, response: dict[str, Any]) -> str:
        choices = response.get("choices") or []
        message = (choices[0].get("message") if choices else None) or {}
        return cls._strip_think(str(message.get("content") or ""))

    @staticmethod
    def _strip_think(text: str) -> str:
        return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()

    @staticmethod
    def _messages(history: list[dict[str, Any]], system_instruction: str) -> list[dict[str, Any]]:
        """Normalize persisted chat/tool history to OpenAI/Groq chat-completions format."""
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_instruction}]
        unmatched_call_ids: list[str] = []

        for source in history:
            role = source.get("role")
            if role == "assistant":
                message: dict[str, Any] = {"role": "assistant", "content": str(source.get("content") or "")}
                calls: list[dict[str, Any]] = []
                unmatched_call_ids = []
                for call in source.get("tool_calls") or []:
                    function = call.get("function") or {}
                    name = str(function.get("name") or "")
                    if not name:
                        continue
                    call_id = str(call.get("id") or f"call_{uuid.uuid4().hex}")
                    raw_args = function.get("arguments")
                    if isinstance(raw_args, str):
                        args_str = raw_args
                    else:
                        args_str = json.dumps(raw_args or {}, ensure_ascii=False)
                    calls.append({"id": call_id, "type": "function", "function": {"name": name, "arguments": args_str}})
                    unmatched_call_ids.append(call_id)
                if calls:
                    message["tool_calls"] = calls
                messages.append(message)
            elif role == "tool":
                call_id = str(source.get("tool_call_id") or "")
                if not call_id and unmatched_call_ids:
                    call_id = unmatched_call_ids.pop(0)
                elif call_id in unmatched_call_ids:
                    unmatched_call_ids.remove(call_id)
                content = str(source.get("content") or "")
                if call_id:
                    tool_msg: dict[str, Any] = {"role": "tool", "tool_call_id": call_id, "content": content}
                    if source.get("tool_name"):
                        tool_msg["name"] = str(source["tool_name"])
                    messages.append(tool_msg)
                else:
                    label = source.get("tool_name") or "tool"
                    messages.append({"role": "user", "content": f"Tool result ({label}): {content}"})
            elif role == "user":
                unmatched_call_ids = []
                messages.append({"role": "user", "content": str(source.get("content") or "")})

        return messages
