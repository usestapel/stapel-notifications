"""Ready-made declarations of three call notifications.

stapel-video requests two of them, ``call.incoming`` and ``call.missed``.
``call.cancelled`` is requested by the host, or by a later stapel-video: until
somebody does, a ring that was answered or declined elsewhere is not taken off
the other devices. It is replaced when ``call.missed`` supersedes it, or expires.

Not built in: a deployment that declares no call types keeps dropping them.
Turn them on in settings, whole or piece by piece::

    from stapel_notifications.call_types import CALL_TYPES

    STAPEL_NOTIFICATIONS = {
        "TYPES": {
            **CALL_TYPES,
            # A TYPES entry replaces, it does not merge: spread to change one key.
            "call.incoming": {
                **CALL_TYPES["call.incoming"],
                "push_data": [*CALL_TYPES["call.incoming"]["push_data"], "caller_name"],
            },
        },
    }

``push_data`` goes to the device AND to the push provider, so the default is
what a client needs to act on the call and nothing about the caller. The
caller's name is in the visible text only; a client that draws its own ring
screen reads the call by ``call_id``, or the host adds the name as above.

All three are in the ``calls`` group: switching message pushes off does not
silence calls, nor the reverse. The Android app must create the notification
channels ``calls`` and ``calls_silent``: in the recipient's quiet hours a ring
arrives without sound, unless they chose "notify" or "off". A missed call is
held like any message, and is in the inbox or the feed at once.
"""
from .delivery_profile import CANCELS, COLLAPSE, EXPIRES, PUSH_DATA, SUPERSEDES

CALL_INCOMING = "call.incoming"
CALL_MISSED = "call.missed"
CALL_CANCELLED = "call.cancelled"

_TAG = "call:{call_id}"

CALL_TYPES = {
    # A ring: urgent, worthless after its deadline, one banner per call.
    CALL_INCOMING: {
        "channels": ["push"],
        "group": "calls",
        "priority": "important",
        "inbox": True,
        "summarize": False,
        # Held, it would expire before the window ends.
        "quiet_hours": "silent",
        "quiet_hours_choice": True,
        EXPIRES: "expires_at",
        COLLAPSE: _TAG,
        PUSH_DATA: ["call_id", "thread_key", "media", "expires_at"],
        "telemetry": ["call_id", "media"],
    },
    # Its `expires_at` is the ring's, long past: no deadline of its own.
    CALL_MISSED: {
        "channels": ["push"],
        "group": "calls",
        "inbox": True,
        COLLAPSE: _TAG,
        SUPERSEDES: CALL_INCOMING,
        PUSH_DATA: ["call_id", "thread_key", "media"],
        "telemetry": ["call_id", "media"],
    },
    # Answered elsewhere, declined or given up: take the ring off the devices.
    CALL_CANCELLED: {
        "channels": ["push"],
        "group": "calls",
        "inbox": False,
        COLLAPSE: _TAG,
        CANCELS: CALL_INCOMING,
        PUSH_DATA: ["call_id"],
    },
}

__all__ = ["CALL_CANCELLED", "CALL_INCOMING", "CALL_MISSED", "CALL_TYPES"]
