"""Presenters for the inbox and the preference screen — the DTO-building layer.

Views never fill in a ``dto.py`` dataclass themselves; they resolve a
presenter through ``get_presenter`` so a host can swap the presentation via
``STAPEL_SWAP`` without forking (add a field to an inbox row, hide a
category from the settings screen).
"""
from __future__ import annotations

from stapel_core.django.swappable import declare_swap, get_presenter

from .dto import (
    CategoryPreferenceItem,
    ChannelSwitch,
    FeedReadResponse,
    InboxItemResponse,
    InboxUnreadCountResponse,
    PreferencesResponse,
    QuietHoursModeItem,
    QuietHoursSetting,
)
from .telemetry import client_data

INBOX_PRESENTER_KEY = "STAPEL_NOTIFICATIONS_INBOX_PRESENTER"
PREFERENCES_PRESENTER_KEY = "STAPEL_NOTIFICATIONS_PREFERENCES_PRESENTER"
DEFAULT_INBOX_PRESENTER = "stapel_notifications.presenters.InboxPresenter"
DEFAULT_PREFERENCES_PRESENTER = "stapel_notifications.presenters.PreferencesPresenter"

declare_swap(INBOX_PRESENTER_KEY, DEFAULT_INBOX_PRESENTER)
declare_swap(PREFERENCES_PRESENTER_KEY, DEFAULT_PREFERENCES_PRESENTER)


class InboxPresenter:
    """Inbox rows, the unread badge and a read-write's answer."""

    def present(self, item) -> InboxItemResponse:
        return InboxItemResponse(
            id=item.id,
            notification_type=item.notification_type,
            category=item.category,
            priority=item.priority,
            title=item.title,
            body=item.body,
            created_at=item.created_at.isoformat(),
            url=item.url or None,
            scope_key=item.scope_key or None,
            object_type=item.object_type or None,
            object_id=item.object_id or None,
            data=client_data(item.data),
            read_at=item.read_at.isoformat() if item.read_at else None,
        )

    def present_many(self, items) -> list[InboxItemResponse]:
        return [self.present(item) for item in items]

    def present_unread(self, total: int, by_category: dict) -> InboxUnreadCountResponse:
        return InboxUnreadCountResponse(unread_count=total, categories=dict(by_category))

    def present_read(self, marked: int, remaining: int) -> FeedReadResponse:
        return FeedReadResponse(marked=marked, unread_count=remaining)


class PreferencesPresenter:
    """Every declared category with its switches, and the quiet-hours window."""

    def present(self, user_id, scope_key) -> PreferencesResponse:
        from . import categories as cats
        from . import quiet_hours as qh
        from .models import QuietHours
        from .routing import get_routing

        items = []
        for key, entry in cats.categories().items():
            entry = entry or {}
            mandatory = bool(entry.get("mandatory"))
            switches = cats.channel_switches(user_id, key, scope_key or "")
            items.append(CategoryPreferenceItem(
                category=key,
                title_key=str(entry.get("title_key") or key),
                description_key=entry.get("description_key"),
                mandatory=mandatory,
                channels=[
                    ChannelSwitch(
                        channel=channel,
                        enabled=enabled,
                        default=mandatory or cats.default_enabled(key, channel),
                    )
                    for channel, enabled in switches.items()
                ],
            ))
        row = QuietHours.objects.filter(user_id=user_id).first()
        quiet = QuietHoursSetting(
            enabled=bool(row and row.enabled),
            start=(row.start if row else qh.DEFAULT_START).strftime("%H:%M"),
            end=(row.end if row else qh.DEFAULT_END).strftime("%H:%M"),
            timezone=(row.timezone or None) if row else None,
        )
        modes = []
        for name in qh.choice_types():
            routing = get_routing(name)
            default = qh.mode_of(routing)
            chosen = qh.chosen_mode(row.modes if row else None, name, routing)
            modes.append(QuietHoursModeItem(
                notification_type=name, mode=qh.user_word(chosen or default),
                default=qh.user_word(default),
            ))
        return PreferencesResponse(
            categories=items, quiet_hours=quiet, scope_key=scope_key,
            quiet_hours_modes=modes or None,
        )


def get_inbox_presenter() -> type:
    return get_presenter(INBOX_PRESENTER_KEY, default=DEFAULT_INBOX_PRESENTER)


def get_preferences_presenter() -> type:
    return get_presenter(PREFERENCES_PRESENTER_KEY, default=DEFAULT_PREFERENCES_PRESENTER)


__all__ = [
    "INBOX_PRESENTER_KEY",
    "PREFERENCES_PRESENTER_KEY",
    "InboxPresenter",
    "PreferencesPresenter",
    "get_inbox_presenter",
    "get_preferences_presenter",
]
