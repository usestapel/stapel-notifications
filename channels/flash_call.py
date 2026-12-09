"""Flash-call channel: a one-time code carried by the number that calls.

Dispatches to the provider configured via ``FLASH_CALL_PROVIDER``:

  mock         — log only, mode ``caller``; must be asked for explicitly.
  unconfigured — the shipped default: refuses (see ``sms.py`` for why the
                 default is a refusal and not a mock).
  dotted path  — a class implementing ``code_delivery.CodeProvider``; real
                 adapters live in their own packages.

The code facade (``code_delivery.deliver_code``) is the way a caller reaches
this channel. The :data:`flash_call_channel` below also lets a notification
type route to it, which only makes sense for a ``caller``-mode provider: the
code is the type's ``code`` variable.

The channel joins the built-in registry only once ``FLASH_CALL_PROVIDER`` is
set to something other than ``unconfigured``. Unconditionally it would add a
switch to every recipient's preference vocabulary on deployments that never
call anybody.
"""
from __future__ import annotations

import logging

from django.core.exceptions import ImproperlyConfigured

from stapel_notifications.channels.sms import (
    UNCONFIGURED,
    UNCONFIGURED_MESSAGE,
    _mask,
    _resolve_provider_class,
    canonical_phone,
)

logger = logging.getLogger(__name__)

SETTING = "FLASH_CALL_PROVIDER"


class _MockFlashCallProvider:
    """Log-only, ``caller`` mode: the code the caller chose is "delivered".

    A mocked phone identity is always ``caller`` mode, so a prototype stand
    accepts the code it was told to expect.
    """

    mode = "caller"
    code_length = None

    def deliver(self, request):
        from stapel_notifications.code_delivery import ACCEPTED, CodeDelivery

        logger.info("[mock flash call] to=%s digits=%d", _mask(request.phone), len(request.code or ""))
        return CodeDelivery(
            status=ACCEPTED,
            code_length=len(request.code or "") or None,
            provider_ref=f"mock:{request.idempotency_key}",
        )

    def report_outcome(self, provider_ref, verified):
        logger.info("[mock flash call] outcome ref=%s verified=%s", provider_ref, verified)


class _UnconfiguredFlashCallProvider:
    """The shipped default: nobody chose a provider, so nothing is called."""

    mode = "caller"
    code_length = None

    def deliver(self, request):
        raise ImproperlyConfigured(UNCONFIGURED_MESSAGE.format(setting=SETTING))


_PROVIDERS: dict[str, type] = {
    "mock": _MockFlashCallProvider,
    UNCONFIGURED: _UnconfiguredFlashCallProvider,
}


def configured() -> bool:
    """Has this deployment chosen a flash-call provider at all?"""
    from stapel_notifications.conf import notifications_settings

    value = (notifications_settings.FLASH_CALL_PROVIDER or "").strip().lower()
    return bool(value) and value != UNCONFIGURED


def get_provider():
    from stapel_notifications.conf import notifications_settings

    cls = _resolve_provider_class(
        notifications_settings.FLASH_CALL_PROVIDER, _PROVIDERS, "flash call", SETTING
    )
    return cls()


def _deliver_flash_call(msg) -> bool:
    """Route a notification type to a call: the type's ``code`` is the code."""
    from stapel_notifications.code_delivery import (
        ACCEPTED,
        MODE_CALLER,
        CodeDeliveryError,
        CodeRequest,
        code_delivery_timeout,
    )

    if not msg.phone:
        return False
    provider = get_provider()
    if getattr(provider, "mode", None) != MODE_CALLER:
        raise ImproperlyConfigured(
            f"{SETTING} is a {getattr(provider, 'mode', None)!r}-mode provider: it picks "
            "the code itself, so a notification type cannot hand it one. Use "
            "the notifications.deliver_code function."
        )
    code = str(msg.all_vars.get("code") or "")
    answer = provider.deliver(CodeRequest(
        channel="flash_call",
        phone=msg.phone,
        code=code,
        code_length=len(code),
        ttl_seconds=int(msg.all_vars.get("expiry_minutes") or 10) * 60,
        language=msg.lang,
        idempotency_key=str(msg.log_id),
        timeout_seconds=code_delivery_timeout(),
    ))
    if answer.status != ACCEPTED:
        raise CodeDeliveryError(answer.status, answer.reason)
    if answer.provider_ref:
        msg.facts["provider_ref"] = answer.provider_ref
    return True


def _address(msg) -> str:
    return canonical_phone(msg.phone) or "unknown"


from .registry import Channel  # noqa: E402  (kept beside its use)

#: The registry entry for this channel.
flash_call_channel = Channel(name="flash_call", deliver=_deliver_flash_call, address=_address)
