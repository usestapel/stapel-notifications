"""Words for what a request may leave empty: ``{sender_label}``, ``{message_label}``.

A type's text may use either in place of a variable that can be missing
("New message from {sender_name}" with no name reads as a mistake):

``{sender_label}``
    ``sender_name``, else ``caller_name``, else "Someone".
``{message_label}``
    ``message_preview``, else ``preview``, else what is attached
    (``attachment_kind``, ``attachment_count``): "Photo", "Photos: 3",
    "Attachment", "Attachments: 2"; else "New message".

Worked out only for a text that names one, and never over a variable of the
same name in the request. The words are ``notification.label.*`` keys: ``TEXT``
and the translate service change them like any other copy.
"""
from __future__ import annotations

SENDER_LABEL = "sender_label"
MESSAGE_LABEL = "message_label"
PREFIX = "notification.label."


def _first(variables: dict, *names) -> str:
    return next((text for text in (
        str(variables.get(name) or "").strip() for name in names) if text), "")


def _attached(variables: dict) -> tuple[str, int] | None:
    """``(label name, count)``, or None when nothing is attached."""
    kind = _first(variables, "attachment_kind")
    count = variables.get("attachment_count")
    try:
        count = int(count) if count not in (None, "") else int(bool(kind))
    except (TypeError, ValueError):
        count = 1
    if count < 1:
        return None
    name = "photo" if kind in ("photo", "image") else "attachment"
    return (f"{name}s" if count > 1 else name), count


def labels_for(texts, variables: dict, resolve) -> dict[str, str]:
    """The labels ``texts`` use and ``variables`` do not set.

    ``resolve(keys)`` answers translation keys in the recipient's language; it
    is asked only for a word that is needed."""
    out = {}

    def word(name, count=1):
        key = PREFIX + name
        return resolve([key])[key].replace("{count}", str(count))

    def used(label):
        return label not in variables and any("{" + label + "}" in text for text in texts)

    if used(SENDER_LABEL):
        out[SENDER_LABEL] = _first(variables, "sender_name", "caller_name") or word("someone")
    if used(MESSAGE_LABEL):
        out[MESSAGE_LABEL] = _first(variables, "message_preview", "preview") or word(
            *(_attached(variables) or ("message",)))
    return out


__all__ = ["MESSAGE_LABEL", "PREFIX", "SENDER_LABEL", "labels_for"]
