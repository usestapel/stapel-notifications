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
#: ``deferred``: held back by the recipient's quiet hours, released later
#: (deferred.py). ``skipped``: dropped by the quiet-hours mode ``drop``.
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

#: Past the deadline its type declares (``"expires"``, delivery_profile.py).
EXPIRED = "expired"
#: The type declares a deadline and the request carried no readable one.
EXPIRES_INVALID = "expires_invalid"
#: The type declares a tag (``"collapse"``) and the request does not fill it: not pushed.
COLLAPSE_INVALID = "collapse_invalid"
#: Cancelled or superseded before it could be sent (cancellation.py).
CANCELLED = "cancelled"
#: The declared ``push_data`` is over the size limit: refused, not truncated.
PUSH_DATA_TOO_LARGE = "push_data_too_large"
#: A cancel of something that was sent to no device: nothing to take back.
NOT_SHOWN = "not_shown"
#: The push provider has no ``cancel()``.
CANCEL_UNSUPPORTED = "cancel_unsupported"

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
    EXPIRED,
    EXPIRES_INVALID,
    COLLAPSE_INVALID,
    CANCELLED,
    PUSH_DATA_TOO_LARGE,
    NOT_SHOWN,
    CANCEL_UNSUPPORTED,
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
    "CANCELLED",
    "CANCEL_UNSUPPORTED",
    "CATEGORY_MUTED",
    "COLLAPSE_INVALID",
    "ChannelOutcome",
    "DEFERRED",
    "DEVICES_DENIED",
    "DIGESTED",
    "DUPLICATE",
    "DispatchResult",
    "EXPIRED",
    "EXPIRES_INVALID",
    "FAILED",
    "NOT_SHOWN",
    "NO_ADDRESS",
    "PREFERENCE_OFF",
    "PROVIDER_FAILED",
    "PROVIDER_UNCONFIGURED",
    "PUSH_DATA_TOO_LARGE",
    "QUIET_HOURS",
    "RATE_LIMITED",
    "REASONS",
    "SENT",
    "SKIPPED",
]
