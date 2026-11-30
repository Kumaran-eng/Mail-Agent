from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any


class MailProvider(ABC):
    @abstractmethod
    def list_unread(self, max_results: int | None = None) -> list[dict[str, Any]]: ...

    def list_unread_ids(self) -> list[str]:
        return [str(email["id"]) for email in self.list_unread()]

    @abstractmethod
    def read_email(self, email_id: str) -> dict[str, Any]: ...

    @abstractmethod
    def create_draft(self, thread_id: str, to: str, subject: str, body: str) -> dict[str, Any]: ...

    @abstractmethod
    def send_email(self, to: str, subject: str, body: str, thread_id: str = "") -> dict[str, Any]: ...

    @abstractmethod
    def apply_label(self, email_id: str, label: str) -> dict[str, Any]: ...

    @abstractmethod
    def mark_as_read(self, email_id: str) -> dict[str, Any]: ...


class CalendarProvider(ABC):
    @abstractmethod
    def events_between(self, start: datetime, end: datetime) -> list[dict[str, Any]]: ...

    @abstractmethod
    def is_free(self, start: datetime, end: datetime) -> bool: ...

    @abstractmethod
    def create_event(self, title: str, start: datetime, end: datetime, description: str = "") -> dict[str, Any]: ...

    @abstractmethod
    def find_free_slots(self, start: datetime, end: datetime, minutes: int) -> list[dict[str, str]]: ...

    def delete_event(self, event_id: str) -> dict[str, Any]:
        raise NotImplementedError("Calendar provider does not support deleting events.")

