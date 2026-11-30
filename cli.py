from __future__ import annotations

import argparse

from backend.app.agent.loop import Agent, DryRunLLM
from backend.app.agent.worker import ProactiveWorker
from backend.app.config import local_now, settings
from backend.app.llm.groq_client import GroqClient
from backend.app.llm.ollama_client import OllamaClient
from backend.app.providers.fake_provider import FakeProvider
from backend.app.providers.google_provider import GoogleProvider
from backend.app.tools import ToolDispatcher


def build_agent(dry_run: bool) -> Agent:
    provider = FakeProvider() if dry_run else GoogleProvider()
    llm = DryRunLLM() if dry_run else (OllamaClient() if settings.llm_provider == "ollama" else GroqClient())
    return Agent(llm, ToolDispatcher(provider, provider, getattr(llm, "web_search", lambda query: {"error": "Search unavailable in dry run"})))


def resolve(agent: Agent, session_id: str, result: dict) -> dict:
    while result["status"] in {"needs_answer", "needs_approval"}:
        if result["status"] == "needs_answer":
            answer = input(f"\nAssistant: {result['question']}\nYou: ")
            result = agent.respond(session_id, result["pending_id"], answer=answer)
        else:
            event = result["event"]
            choice = input(f"\nApprove event '{event['title']}' ({event['start']}–{event['end']})? [y/N] ")
            result = agent.respond(session_id, result["pending_id"], approve=choice.strip().lower() in {"y", "yes"})
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--digest", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--triage", action="store_true", help="Queue unread mail for safe review; does not send or schedule anything.")
    parser.add_argument("--work-once", action="store_true", help="Process one queued item, stopping at user questions or approvals.")
    args = parser.parse_args()
    agent = build_agent(args.dry_run)
    worker = ProactiveWorker(agent, agent.state)
    if args.triage:
        queued = worker.triage_inbox()
        print(f"Queued {len(queued)} unread email review item(s).")
        if not args.work_once: return
    if args.work_once:
        result = worker.run_once()
        print("Worker result:", result or "No queued work.")
        return
    if args.digest:
        now = local_now()
        provider = agent.dispatcher.calendar
        print("Today's events:", provider.events_between(now, now.replace(hour=23, minute=59)))
        print("Open tasks:", agent.dispatcher.execute("list_tasks", {}))
        print("Unread email:", agent.dispatcher.execute("list_unread_emails", {}))
        return
    session_id = agent.create_session()
    print("Chief of Staff — drafts only; calendar changes always need approval. Ctrl+C to exit.")
    prompt = "Check my unread emails and handle anything that needs action."
    while True:
        try:
            result = resolve(agent, session_id, agent.message(session_id, prompt))
            print("\nAssistant:", result["message"])
            prompt = input("\nYou: ").strip()
            if not prompt: break
        except KeyboardInterrupt:
            break


if __name__ == "__main__": main()

