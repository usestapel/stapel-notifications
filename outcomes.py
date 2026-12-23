"""What one request did, per channel — a typed answer instead of a log line.

``process_notification`` returns a :class:`DispatchResult`. Every channel it
was routed to has exactly one :class:`ChannelOutcome`: a ``status`` (the
same word the journal row carries: ``sent | skipped | failed | deferred``)
and, for anything but a plain delivery, a machine ``reason`` from the
vocabulary below — the same value stored in ``NotificationLog.reason``.

``provider_unconfigured`` is its own reason on purpose: "this deployment has
no SMS provider" is a fact about the deployment an operator can act on, and
it must never read as a send (``unconfigured`` providers raise; nothing here
turns that into success).
"""
from __future__ import annotations

from dataclasses import dataclass, field

SENT = "sent"
SKIPPED = "skipped"
FAILED = "failed"
DEFERRED = "deferred"

#: The recipient switched the group (``<channel>_<group>``) off.
PREFERENCE_OFF = "preference_off"
#: The recipient switched the category off on this channel.
CATEGORY_MUTED = "category_muted"
#: Held back by the recipient's quiet hours; released later (deferred.py).
QUIET_HOURS = "quiet_hours"
#: No address on this channel for this recipient.
NO_ADDRESS = "no_address"
#: The destination's send budget for this type is spent (rate_limits.py).
RATE_LIMITED = "rate_limited"
#: The channel's provider is ``unconfigured`` — nothing can be sent.
PROVIDER_UNCONFIGURED = "provider_unconfigured"
#: The provider was reached and failed.
PROVIDER_FAILED = "provider_failed"
#: Another delivery of the same event to the same address holds the claim.
DUPLICATE = "duplicate"
#: A push row (in the feed) whose every device reported permission denied:
#: nothing was handed to a handset, by the person's own setting.
DEVICES_DENIED = "devices_denied"
#: A push held by quiet hours that went out as part of one digest push
#: instead of on its own (``QUIET_HOURS_RELEASE = "summary"``, deferred.py).
DIGESTED = "digested"

REASONS = (
    PREFERENCE_OFF,
    CATEGORY_MUTED,
    QUIET_HOURS,
    NO_ADDRESS,
    RATE_LIMITED,
    PROVIDER_UNCONFIGURED,
    PROVIDER_FAILED,
    DUPLICATE,
    DEVICES_DENIED,
    DIGESTED,
)


@dataclass(frozen=True)
class ChannelOutcome:
    status: str
    reason: str = ""
    #: The exception a failed provider raised, for a caller that must tell a
    #: timeout from a refusal (``code_delivery``). Not part of equality.
    error: BaseException | None = field(default=None, compare=False, repr=False)


@dataclass
class DispatchResult:
    """The answer to one ``process_notification`` call."""

    notification_type: str
    channels: dict[str, ChannelOutcome] = field(default_factory=dict)
    inbox_item_id: str | None = None
    inbox_created: bool = False
    priority: str = "normal"
    category: str = ""

    @property
    def delivered(self) -> bool:
        return any(o.status == SENT for o in self.channels.values())

    def reason(self, channel: str) -> str:
        outcome = self.channels.get(channel)
        return outcome.reason if outcome else ""


__all__ = [
    "CATEGORY_MUTED",
    "ChannelOutcome",
    "DEFERRED",
    "DEVICES_DENIED",
    "DIGESTED",
    "DUPLICATE",
    "DispatchResult",
    "FAILED",
    "NO_ADDRESS",
    "PREFERENCE_OFF",
    "PROVIDER_FAILED",
    "PROVIDER_UNCONFIGURED",
    "QUIET_HOURS",
    "RATE_LIMITED",
    "REASONS",
    "SENT",
    "SKIPPED",
]
