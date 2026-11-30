from .base import CalendarProvider, MailProvider


class OutlookProvider(MailProvider, CalendarProvider):
    """Microsoft Graph placeholder. Implement OAuth and methods when enabling Outlook."""
    def _todo(self, *_args, **_kwargs):
        raise NotImplementedError("Outlook provider is a TODO: add Microsoft Graph OAuth and mappings.")
    list_unread = read_email = create_draft = send_email = apply_label = mark_as_read = events_between = is_free = create_event = delete_event = find_free_slots = _todo

