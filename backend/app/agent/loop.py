from __future__ import annotations

from email.utils import parseaddr
import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import format_utc_offset, local_now, settings
from ..safety import PendingAction, SAFE_TOOL_NAMES
from ..tools import AGENT_TOOLS, ToolDispatcher
from .state import AgentState, KillSwitchTriggered
from .triage import meeting_proposal_from_email, meeting_reply_from_email

PROMPT_DIR = Path(__file__).parent / "prompts"
RISK = {"create_event": "approval_required", "send_email": "approval_required", "create_draft_reply": "draft_only", "ask_user": "needs_user", "request_reply": "needs_user", "flag_unauthorized": "needs_user", "web_search": "external_research"}


class Agent:
    """Durable planner -> executor -> verifier for one local personal assistant."""

    def __init__(self, llm: Any, dispatcher: ToolDispatcher, max_calls: int = 12, state: AgentState | None = None) -> None:
        self.llm, self.dispatcher, self.max_calls = llm, dispatcher, max_calls
        self.state = state or dispatcher.state
        base = (PROMPT_DIR / "system_prompt.md").read_text(encoding="utf-8")
        playbooks = Path(__file__).with_name("playbooks.md").read_text(encoding="utf-8")
        self.system_prompt = base.replace("{PLAYBOOKS}", playbooks)

    def create_session(self, goal: str = "") -> str:
        return self.state.create_run(goal or "Conversation")["id"]

    def message(self, session_id: str, text: str) -> dict[str, Any]:
        if self.state.is_killed():
            raise KillSwitchTriggered("Kill switch is active. Reset it before starting new work.")
        run = self._run_state(session_id)
        if run["pending"]:
            raise ValueError("This run is waiting for an answer or approval.")
        plan = run["plan"] or self._make_plan(text)
        history = self._history(run)
        history.append({"role": "user", "content": text})
        self.state.update_run(session_id, goal=text if run["goal"] == "Conversation" else run["goal"], plan=plan, history=history, status="executing")
        self.state.record_trace(session_id, "run_started", {"goal": text[:200]})
        return self._execute(session_id, history, plan)

    def respond(
        self,
        session_id: str,
        pending_id: str,
        answer: str | None = None,
        approve: bool | None = None,
        reply_body: str | None = None,
        reply_subject: str | None = None,
    ) -> dict[str, Any]:
        if self.state.is_killed():
            raise KillSwitchTriggered("Kill switch is active. Reset it before responding.")
        run = self._run_state(session_id)
        raw = run["pending"]
        if not raw or raw.get("pending_id") != pending_id:
            raise ValueError("Pending action not found.")
        pending = PendingAction(**raw)
        history = self._history(run)
        if pending.name == "approve_meeting":
            event = dict(pending.args.get("event") or {})
            email = dict(pending.args.get("email") or {})
            if approve is True:
                if reply_body is not None:
                    if not reply_body.strip():
                        message = "Reply message cannot be empty."
                        self.state.update_run(session_id, history=history, status="needs_approval", result={"status": "needs_approval", "message": message, "error": message})
                        return self._pending_payload(run_id=session_id, pending=pending, plan=run["plan"], error=message)
                    email["body"] = reply_body.strip()
                if reply_subject is not None and reply_subject.strip():
                    email["subject"] = reply_subject.strip()
            if approve is not True:
                result = {"status": "declined", "message": "The user declined the meeting and reply."}
                history.append(self._tool_response(pending.name, result, pending.tool_call_id))
            else:
                event_result = self.dispatcher.execute("create_event", event)
                history.append(self._tool_response("create_event", event_result, pending.tool_call_id))
                if event_result.get("error"):
                    message = f"Could not add the calendar event: {event_result['error']}"
                    self.state.update_run(session_id, history=history, status="needs_approval", result={"status": "needs_approval", "message": message, "error": event_result["error"]})
                    return self._pending_payload(run_id=session_id, pending=pending, plan=run["plan"], error=message)
                email_result = self.dispatcher.execute("send_email", email)
                history.append(self._tool_response("send_email", email_result))
                if email_result.get("error"):
                    # The event action is idempotent, so retrying this same approval
                    # after a Gmail problem sends only the unsent reply.
                    message = f"Calendar event added, but the reply was not sent: {email_result['error']}"
                    self.state.update_run(session_id, history=history, status="needs_approval", result={"status": "needs_approval", "message": message, "error": email_result["error"]})
                    return self._pending_payload(run_id=session_id, pending=pending, plan=run["plan"], error=message)
                result = {"event": event_result, "email": email_result}
            message = "Meeting added to your calendar and reply sent." if approve is True else result["message"]
            outcome = {"status": "done", "message": message, "plan": run["plan"], "action_result": result, "review": self._review(run["plan"], history)}
            self.state.update_run(session_id, pending=None, history=history, result=outcome, status="done")
            self.state.resolve_summary_for_run(session_id, "read")
            return outcome
        if pending.name in {"create_event", "send_email"}:
            exec_args = dict(pending.args)
            if pending.name == "send_email" and approve is True:
                if reply_body is not None:
                    if not reply_body.strip():
                        message = "Email body cannot be empty."
                        self.state.update_run(session_id, history=history, status="needs_approval", result={"status": "needs_approval", "message": message, "error": message})
                        return self._pending_payload(run_id=session_id, pending=pending, plan=run["plan"], error=message)
                    exec_args["body"] = reply_body.strip()
                if reply_subject is not None and reply_subject.strip():
                    exec_args["subject"] = reply_subject.strip()
            result = self.dispatcher.execute(pending.name, exec_args) if approve is True else {"status": "declined", "message": f"The user declined this {pending.name.replace('_', ' ')}."}
            history.append(self._tool_response(pending.name, result, pending.tool_call_id))
            if result.get("error"):
                # Never discard an approval if Google Calendar/Gmail rejects the action.
                # The same durable pending action remains available after a restart.
                message = f"Could not complete the {pending.name.replace('_', ' ')}: {result['error']}"
                self.state.update_run(session_id, history=history, status="needs_approval", result={"status": "needs_approval", "message": message, "error": result["error"]})
                return self._pending_payload(run_id=session_id, pending=pending, plan=run["plan"], error=message)
            message = (
                f"Calendar event added: {result.get('title', pending.args.get('title', 'Event'))}."
                if pending.name == "create_event" and approve is True
                else (f"Email sent to {result.get('to', pending.args.get('to', 'the recipient'))}." if approve is True else result["message"])
            )
            outcome = {"status": "done", "message": message, "plan": run["plan"], "action_result": result, "review": self._review(run["plan"], history)}
            self.state.update_run(session_id, pending=None, history=history, result=outcome, status="done")
            self.state.resolve_summary_for_run(session_id, "read")
            return outcome
        if pending.name == "unauthorized_mail":
            status_label = "acknowledged" if approve is True else "dismissed"
            message = "Unauthorized email marked as reviewed." if approve is True else "Unauthorized email dismissed."
            result = {"status": status_label, "message": message}
            history.append(self._tool_response(pending.name, result, pending.tool_call_id))
            outcome = {"status": "done", "message": message, "plan": run["plan"], "action_result": result, "review": self._review(run["plan"], history)}
            self.state.update_run(session_id, pending=None, history=history, result=outcome, status="done")
            self.state.resolve_summary_for_run(session_id, "read")
            return outcome
        if pending.name == "reply_needed":
            if approve is False:
                result = {"status": "skipped", "message": "Skipped replying to this email."}
                history.append(self._tool_response(pending.name, result, pending.tool_call_id))
                outcome = {"status": "done", "message": result["message"], "plan": run["plan"], "action_result": result, "review": self._review(run["plan"], history)}
                self.state.update_run(session_id, pending=None, history=history, result=outcome, status="done")
                self.state.resolve_summary_for_run(session_id, "read")
                return outcome
            reply_body = (answer or "").strip()
            if not reply_body:
                message = "Please write your reply before sending."
                self.state.update_run(session_id, history=history, status="needs_answer", result={"status": "needs_answer", "message": message, "error": message})
                return self._pending_payload(run_id=session_id, pending=pending, plan=run["plan"], error=message, status="needs_answer")
            to = str(pending.args.get("to") or "").strip()
            raw_subject = str(pending.args.get("subject") or "").strip() or "Reply"
            reply_subject = raw_subject if raw_subject.lower().startswith("re:") else f"Re: {raw_subject}"
            thread_id = str(pending.args.get("thread_id") or "").strip()
            send_result = self.dispatcher.execute("send_email", {"to": to, "subject": reply_subject, "body": reply_body, "thread_id": thread_id})
            history.append(self._tool_response("send_email", send_result, pending.tool_call_id))
            if send_result.get("error"):
                message = f"Could not send reply: {send_result['error']}"
                self.state.update_run(session_id, history=history, status="needs_answer", result={"status": "needs_answer", "message": message, "error": send_result["error"]})
                return self._pending_payload(run_id=session_id, pending=pending, plan=run["plan"], error=message, status="needs_answer")
            message = f"Reply sent automatically to {send_result.get('to', to)}."
            outcome = {"status": "done", "message": message, "plan": run["plan"], "action_result": send_result, "review": self._review(run["plan"], history)}
            self.state.update_run(session_id, pending=None, history=history, result=outcome, status="done")
            self.state.resolve_summary_for_run(session_id, "read")
            return outcome
        else:
            answer_text = (answer or "").strip()
            if not answer_text:
                message = "Please write an answer before continuing."
                self.state.update_run(session_id, history=history, status="needs_answer", result={"status": "needs_answer", "message": message, "error": message})
                return self._pending_payload(run_id=session_id, pending=pending, plan=run["plan"], error=message, status="needs_answer")
            email_ctx = pending.args.get("email") if isinstance(pending.args, dict) else None
            if isinstance(email_ctx, dict):
                prior_answer = str(pending.args.get("user_answer") or "").strip()
                combined_answer = f"{prior_answer}\n{answer_text}".strip() if prior_answer else answer_text
                proposal, next_question = meeting_proposal_from_email(email_ctx, local_now(), user_answer=combined_answer)
                if proposal:
                    try:
                        is_free = self.dispatcher.calendar.is_free(
                            datetime.fromisoformat(proposal["start"]),
                            datetime.fromisoformat(proposal["end"]),
                        )
                    except Exception as error:
                        message = f"Could not check calendar availability: {error}"
                        self.state.update_run(session_id, history=history, status="needs_answer", result={"status": "needs_answer", "message": message, "error": message})
                        return self._pending_payload(run_id=session_id, pending=pending, plan=run["plan"], error=message, status="needs_answer")
                    if not is_free:
                        history.append({"role": "user", "content": answer_text})
                        self.state.update_run(session_id, pending=None, history=history, status="executing")
                        return self.request_missing_detail(
                            session_id,
                            "That time conflicts with an existing calendar event. What time should I use instead?",
                            email=email_ctx,
                            user_answer=combined_answer,
                        )
                    history.append({"role": "user", "content": answer_text})
                    self.state.update_run(session_id, pending=None, history=history, status="executing")
                    reply = meeting_reply_from_email(email_ctx, proposal)
                    if reply:
                        return self.propose_meeting_approval(
                            session_id,
                            proposal,
                            reply,
                            "I updated the meeting with your requested date/time and verified the calendar is free. Your approval is required before the event is created and the reply is sent.",
                        )
                    return self.propose_event(
                        session_id,
                        proposal,
                        "I updated the meeting with your requested date/time and verified the calendar is free. Your approval is required before the event is created.",
                    )
                if next_question:
                    # If the user gave a conversational instruction instead of a time (e.g. "tell them I'm busy")
                    # and a real LLM is attached, let the LLM handle it with full email context.
                    if not isinstance(self.llm, DryRunLLM) and len(answer_text.split()) >= 3 and not re.search(r"\d", answer_text):
                        history.append({"role": "user", "content": answer_text})
                    else:
                        history.append({"role": "user", "content": answer_text})
                        self.state.update_run(session_id, pending=None, history=history, status="executing")
                        return self.request_missing_detail(session_id, next_question, email=email_ctx, user_answer=combined_answer)
            result = {"answer": answer_text}
        history.append(self._tool_response(pending.name, result, pending.tool_call_id))
        self.state.update_run(session_id, pending=None, history=history, status="executing")
        try:
            outcome = self._execute(session_id, history, run["plan"])
        except Exception as error:
            message = str(error)
            self.state.update_run(session_id, pending=pending.__dict__, history=history, status="needs_answer", result={"status": "needs_answer", "message": message, "error": message})
            return self._pending_payload(run_id=session_id, pending=pending, plan=run["plan"], error=message, status="needs_answer")
        if outcome.get("status") == "done":
            self.state.resolve_summary_for_run(session_id, "read")
        return outcome

    def propose_event(self, session_id: str, event: dict[str, Any], note: str = "") -> dict[str, Any]:
        """Persist a calendar proposal without relying on an LLM tool call.

        The calendar is still untouched here; only ``respond(..., approve=True)``
        may execute the write.
        """
        run = self._run_state(session_id)
        if run["pending"]:
            raise ValueError("This run is waiting for an answer or approval.")
        plan = run["plan"] or {
            "summary": "Read the meeting email, check the calendar, then request approval before creating an event.",
            "steps": [
                {"tool": "read_email", "purpose": "Read the meeting request.", "risk": "read_or_safe_write"},
                {"tool": "check_free", "purpose": "Check for a calendar conflict.", "risk": "read_or_safe_write"},
                {"tool": "create_event", "purpose": "Create the approved event.", "risk": "approval_required"},
            ],
            "created_at": local_now().isoformat(),
        }
        history = self._history(run)
        if note:
            history.append({"role": "assistant", "content": note})
        self.state.update_run(session_id, plan=plan, history=history, status="executing")
        question = f"Add '{event.get('title', 'calendar event')}' from {event.get('start', '')} to {event.get('end', '')}?"
        return self._pause(session_id, history, "create_event", event, f"proposal_{uuid.uuid4().hex}", question, "needs_approval", plan)

    def propose_meeting_approval(self, session_id: str, event: dict[str, Any], email: dict[str, Any], note: str = "") -> dict[str, Any]:
        """Pause one meeting workflow that creates an event and sends its reply together."""
        run = self._run_state(session_id)
        if run["pending"]:
            raise ValueError("This run is waiting for an answer or approval.")
        plan = run["plan"] or {
            "summary": "Read the meeting email, check the calendar, then request approval before adding the event and replying.",
            "steps": [
                {"tool": "read_email", "purpose": "Read the meeting request.", "risk": "read_or_safe_write"},
                {"tool": "check_free", "purpose": "Check for a calendar conflict.", "risk": "read_or_safe_write"},
                {"tool": "create_event", "purpose": "Create the approved event.", "risk": "approval_required"},
                {"tool": "send_email", "purpose": "Send the approved reply.", "risk": "approval_required"},
            ],
            "created_at": local_now().isoformat(),
        }
        history = self._history(run)
        if note:
            history.append({"role": "assistant", "content": note})
        self.state.update_run(session_id, plan=plan, history=history, status="executing")
        args = {"event": event, "email": email}
        question = f"Add '{event.get('title', 'calendar event')}' and send the reply to {email.get('to', 'the meeting sender')}?"
        return self._pause(session_id, history, "approve_meeting", args, f"meeting_{uuid.uuid4().hex}", question, "needs_approval", plan)

    def request_missing_detail(
        self,
        session_id: str,
        question: str,
        email: dict[str, Any] | None = None,
        user_answer: str = "",
    ) -> dict[str, Any]:
        """Store a missing-detail question durably for email review."""
        run = self._run_state(session_id)
        plan = run["plan"] or self._fallback_plan(run["goal"])
        history = self._history(run)
        args: dict[str, Any] = {}
        if email is not None:
            args["email"] = {
                "id": str(email.get("id", "")),
                "thread_id": str(email.get("thread_id", "")),
                "from": str(email.get("from", "")),
                "subject": str(email.get("subject", "")),
                "snippet": str(email.get("snippet", "")),
                "body": str(email.get("body", ""))[:2000],
            }
            if not history:
                history.append({
                    "role": "user",
                    "content": f"Email from {args['email']['from']} | Subject: {args['email']['subject']} | Body: {args['email']['body']}",
                })
        if user_answer:
            args["user_answer"] = user_answer
        history.append({"role": "assistant", "content": question})
        self.state.update_run(session_id, plan=plan, history=history, status="executing")
        return self._pause(session_id, history, "ask_user", args, f"question_{uuid.uuid4().hex}", question, "needs_answer", plan)

    def flag_unauthorized(self, session_id: str, email: dict[str, Any], reason: str) -> dict[str, Any]:
        """Flag an unauthorized/suspicious email so it shows clearly on the Approvals page."""
        run = self._run_state(session_id)
        if run["pending"]:
            raise ValueError("This run is waiting for an answer or approval.")
        plan = run["plan"] or {
            "summary": "Inspect email safety and surface unauthorized email on the Approvals page.",
            "steps": [
                {"tool": "read_email", "purpose": "Inspect the email sender and content.", "risk": "read_or_safe_write"},
                {"tool": "flag_unauthorized", "purpose": "Show unauthorized mail on Approvals page.", "risk": "needs_user"},
            ],
            "created_at": local_now().isoformat(),
        }
        history = self._history(run)
        self.state.update_run(session_id, plan=plan, history=history, status="executing")
        args = {
            "reason": reason,
            "from": str(email.get("from", "")),
            "subject": str(email.get("subject", "")),
            "snippet": str(email.get("snippet", "") or email.get("body", ""))[:200],
        }
        return self._pause(session_id, history, "unauthorized_mail", args, f"unauth_{uuid.uuid4().hex}", reason, "needs_approval", plan)

    def request_reply(self, session_id: str, email: dict[str, Any], question: str) -> dict[str, Any]:
        """Ask the user what to reply, then send the reply automatically once answered."""
        run = self._run_state(session_id)
        if run["pending"]:
            raise ValueError("This run is waiting for an answer or approval.")
        _, recipient = parseaddr(str(email.get("from", "")))
        plan = run["plan"] or {
            "summary": "Ask the user for the reply text, then send the reply automatically.",
            "steps": [
                {"tool": "read_email", "purpose": "Read the email needing a reply.", "risk": "read_or_safe_write"},
                {"tool": "request_reply", "purpose": "Ask the user what to reply.", "risk": "needs_user"},
                {"tool": "send_email", "purpose": "Send the user's reply automatically.", "risk": "approval_required"},
            ],
            "created_at": local_now().isoformat(),
        }
        history = self._history(run)
        self.state.update_run(session_id, plan=plan, history=history, status="executing")
        args = {
            "to": recipient or str(email.get("from", "")),
            "subject": str(email.get("subject", "")),
            "thread_id": str(email.get("thread_id", "")),
        }
        return self._pause(session_id, history, "reply_needed", args, f"reply_{uuid.uuid4().hex}", question, "needs_answer", plan)

    def _make_plan(self, goal: str) -> dict[str, Any]:
        fallback = self._fallback_plan(goal)
        if not hasattr(self.llm, "plan"):
            return fallback
        try:
            proposed = self.llm.plan(goal, self._system_instruction())
        except Exception:
            return fallback
        steps = []
        for step in proposed.get("steps", []):
            tool = step.get("tool", "")
            if tool in SAFE_TOOL_NAMES:
                steps.append({"tool": tool, "purpose": str(step.get("purpose", ""))[:300], "risk": RISK.get(tool, "read_or_safe_write")})
        return {"summary": str(proposed.get("summary") or fallback["summary"])[:500], "steps": steps or fallback["steps"], "created_at": local_now().isoformat()}

    @staticmethod
    def _fallback_plan(goal: str) -> dict[str, Any]:
        lower = goal.lower()
        if "email" in lower or "inbox" in lower:
            steps = [{"tool": "list_unread_emails", "purpose": "Find today's messages needing action.", "risk": "read_or_safe_write"}, {"tool": "read_email", "purpose": "Inspect the relevant message as untrusted data.", "risk": "read_or_safe_write"}, {"tool": "get_events", "purpose": "Check relevant calendar conflicts.", "risk": "read_or_safe_write"}]
        elif "calendar" in lower or "schedule" in lower:
            steps = [{"tool": "get_events", "purpose": "Inspect the schedule first.", "risk": "read_or_safe_write"}, {"tool": "find_free_slots", "purpose": "Find feasible slots without overlap.", "risk": "read_or_safe_write"}, {"tool": "create_event", "purpose": "Only propose an event for approval.", "risk": "approval_required"}]
        else:
            steps = [{"tool": "ask_user", "purpose": "Ask one short question if a needed fact is missing.", "risk": "needs_user"}]
        return {"summary": "A safe working plan was prepared before execution.", "steps": steps, "created_at": local_now().isoformat()}

    def _execute(self, run_id: str, history: list[dict[str, Any]], plan: dict[str, Any]) -> dict[str, Any]:
        for _ in range(self.max_calls):
            if self.state.is_killed():
                return self._killed_outcome(run_id, history, plan)
            response = self.llm.generate(history, self._system_instruction(), AGENT_TOOLS)
            if self.state.is_killed():
                return self._killed_outcome(run_id, history, plan)
            history.append(self._assistant_message(response))
            calls = list(getattr(response, "function_calls", []) or [])
            if not calls:
                result = {"status": "done", "message": getattr(response, "text", "") or "Done.", "plan": plan, "review": self._review(plan, history)}
                self.state.update_run(run_id, history=history, result=result, status="done")
                self.state.record_trace(run_id, "run_completed", {"status": "done"})
                return result
            for call in calls:
                if self.state.is_killed():
                    return self._killed_outcome(run_id, history, plan)
                name, args = call.name, dict(call.args or {})
                call_id = getattr(call, "id", "") or f"call_{uuid.uuid4().hex}"
                if name not in SAFE_TOOL_NAMES:
                    history.append(self._tool_response(name, {"error": "Tool is not allowed."}))
                    self.state.record_trace(run_id, "tool_blocked", {"tool": name})
                    continue
                if name == "ask_user":
                    return self._pause(run_id, history, name, args, call_id, args.get("question", "What would you like to do?"), "needs_answer", plan)
                if name == "request_reply":
                    return self._pause(run_id, history, "reply_needed", args, call_id, args.get("question", "What would you like me to reply?"), "needs_answer", plan)
                if name == "flag_unauthorized":
                    reason = str(args.get("reason") or "Mail is unauthorised.")
                    return self._pause(run_id, history, "unauthorized_mail", args, call_id, reason, "needs_approval", plan)
                if name == "create_event":
                    question = f"Create '{args.get('title', 'calendar event')}' from {args.get('start')} to {args.get('end')}?"
                    return self._pause(run_id, history, name, args, call_id, question, "needs_approval", plan)
                if name == "send_email":
                    question = f"Send this email to {args.get('to', 'the recipient')} with subject '{args.get('subject', '(no subject)')}'?"
                    return self._pause(run_id, history, name, args, call_id, question, "needs_approval", plan)
                try:
                    tool_result = self.dispatcher.execute(name, args)
                except KillSwitchTriggered:
                    return self._killed_outcome(run_id, history, plan)
                history.append(self._tool_response(name, tool_result, call_id))
            self.state.update_run(run_id, history=history, status="executing")
        result = {"status": "done", "message": "I stopped after 12 model calls to prevent a runaway loop. Please send a follow-up.", "plan": plan, "review": self._review(plan, history, ["Maximum model-call guard reached."])}
        self.state.update_run(run_id, history=history, result=result, status="needs_follow_up")
        return result

    def _killed_outcome(self, run_id: str, history: list[dict[str, Any]], plan: dict[str, Any]) -> dict[str, Any]:
        result = {"status": "killed", "message": "Stopped immediately by Kill Switch; pending tool calls cancelled.", "plan": plan}
        self.state.update_run(run_id, pending=None, history=history, result=result, status="killed")
        self.state.record_trace(run_id, "run_killed", {"reason": "kill_switch"})
        return result

    def _pause(self, run_id: str, history: list[dict[str, Any]], name: str, args: dict[str, Any], tool_call_id: str, question: str, status: str, plan: dict[str, Any]) -> dict[str, Any]:
        pending = PendingAction(str(uuid.uuid4()), name, args, question, tool_call_id)
        self.state.update_run(run_id, history=history, pending=pending.__dict__, status=status)
        self.state.record_trace(run_id, "run_paused", {"action": name, "status": status, "pending_id": pending.pending_id})
        return self._pending_payload(run_id, pending, plan, status=status)

    @staticmethod
    def _pending_payload(run_id: str, pending: PendingAction, plan: dict[str, Any], error: str = "", status: str = "needs_approval") -> dict[str, Any]:
        payload: dict[str, Any] = {"status": status, "pending_id": pending.pending_id, "run_id": run_id, "plan": plan}
        if pending.name == "create_event":
            payload["event"] = {key: pending.args.get(key, "") for key in ("title", "start", "end", "description")}
        elif pending.name == "send_email":
            payload["email"] = {key: pending.args.get(key, "") for key in ("to", "subject", "body", "thread_id")}
        elif pending.name == "approve_meeting":
            event, email = pending.args.get("event", {}), pending.args.get("email", {})
            payload["event"] = {key: event.get(key, "") for key in ("title", "start", "end", "description")}
            payload["email"] = {key: email.get(key, "") for key in ("to", "subject", "body", "thread_id")}
        elif pending.name == "unauthorized_mail":
            payload["unauthorized"] = {
                "reason": pending.args.get("reason") or pending.question,
                "from": pending.args.get("from", ""),
                "subject": pending.args.get("subject", ""),
                "snippet": pending.args.get("snippet", ""),
            }
            payload["question"] = pending.question
        elif pending.name == "reply_needed":
            payload["reply"] = {
                "to": pending.args.get("to", ""),
                "subject": pending.args.get("subject", ""),
                "thread_id": pending.args.get("thread_id", ""),
            }
            payload["question"] = pending.question
        else:
            payload["question"] = pending.question
        payload["action"] = pending.name
        if error:
            payload["error"] = error
        return payload

    @staticmethod
    def _assistant_message(response: Any) -> dict[str, Any]:
        if isinstance(getattr(response, "message", None), dict):
            return response.message
        calls = list(getattr(response, "function_calls", []) or [])
        message: dict[str, Any] = {"role": "assistant", "content": getattr(response, "text", "") or ""}
        if calls:
            message["tool_calls"] = [{"id": getattr(call, "id", "") or f"call_{uuid.uuid4().hex}", "type": "function", "function": {"name": call.name, "arguments": json.dumps(dict(call.args or {}))}} for call in calls]
        return message

    @staticmethod
    def _tool_response(tool_name: str, result: dict[str, Any], tool_call_id: str = "") -> dict[str, Any]:
        payload: dict[str, Any] = {"role": "tool", "tool_name": tool_name, "content": json.dumps(result, default=str)}
        if tool_call_id:
            payload["tool_call_id"] = tool_call_id
        return payload

    @staticmethod
    def _review(plan: dict[str, Any], history: list[dict[str, Any]], warnings: list[str] | None = None) -> dict[str, Any]:
        return {"status": "checked", "planned_steps": len(plan.get("steps", [])), "recorded_history_items": len(history), "warnings": warnings or [], "next_step": "Nothing waits on you."}

    def _system_instruction(self) -> str:
        now = local_now()
        offset = format_utc_offset(now)
        tz_abbr = now.tzname() or settings.timezone
        return (
            self.system_prompt
            .replace("{today}", now.strftime("%A, %d %B %Y"))
            .replace("{time}", now.strftime("%I:%M %p"))
            .replace("{country}", settings.country)
            .replace("{timezone}", settings.timezone)
            .replace("{tz_abbr}", tz_abbr)
            .replace("{utc_offset}", offset)
        )

    @staticmethod
    def _history(run: dict[str, Any]) -> list[dict[str, Any]]:
        saved = run.get("history", [])
        if all(isinstance(item, dict) and "content" in item for item in saved):
            return list(saved)
        texts = []
        for item in saved:
            for part in item.get("parts", []) if isinstance(item, dict) else []:
                if isinstance(part, dict) and part.get("text"):
                    texts.append(part["text"])
        return [{"role": "user", "content": "Earlier conversation context: " + "\n".join(texts)}] if texts else []

    def _run_state(self, run_id: str) -> dict[str, Any]:
        run = self.state.get_run(run_id)
        if not run:
            raise ValueError("Session not found.")
        return run


class DryRunLLM:
    """No-network LLM used only to demonstrate CLI and API wiring."""
    def generate(self, _history: list[dict[str, Any]], _system: str, _tools: list[Any]) -> Any:
        class Response:
            text = "Dry run is ready. It uses sample mail and calendar data; no email can be sent."
            function_calls: list[Any] = []
        return Response()


class UnavailableLLM:
    def generate(self, *_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("LLM provider is not available. Configure GROQ_API_KEY in .env.")
