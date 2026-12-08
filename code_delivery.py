"""Code delivery: one facade for every channel that carries a one-time code.

An SMS passcode has a text the recipient reads; a flash call has no text at
all, and on most providers its code is not even ours to choose — it is the
last digits of the number that calls. Both answer the same question for the
caller (usually an auth service): "did a code leave, which code, and how will
it be checked?". This module is that answer, exposed as three comm functions
(``functions.py``):

* ``notifications.deliver_code`` — send a code, or ask the provider for one;
* ``notifications.check_code`` — ask the provider to compare (only for a
  provider that keeps the code itself);
* ``notifications.report_code_outcome`` — tell the provider how the attempt
  ended (optional, best effort).

A provider declares one of three modes:

``caller``
    The caller generates the code and sends it with the request; the caller
    checks it. Every ``SMS_PROVIDER`` class is this mode.
``provider_code``
    The caller sends no code; the provider picks one and returns it in the
    answer. The caller stores and checks it.
``provider_verify``
    The caller sends no code; the provider keeps it and compares it on
    ``check_code``. The caller keeps only ``provider_ref``.

Attempt counting, blocks and single use stay with the caller in every mode.

Nothing here changes what an ``otp_code`` sent over the bus does. The SMS
channel of this facade runs the very pipeline the bus intake runs
(``process_notification`` restricted to ``sms``), so the provider receives
the same ``send(phone, body)`` call; the facade only adds an answer the bus
cannot give.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Optional, Protocol, runtime_checkable

from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger(__name__)

# ── Vocabulary ───────────────────────────────────────────────────────────────

CHANNEL_SMS = "sms"
CHANNEL_FLASH_CALL = "flash_call"
CHANNELS = (CHANNEL_SMS, CHANNEL_FLASH_CALL)

MODE_CALLER = "caller"
MODE_PROVIDER_CODE = "provider_code"
MODE_PROVIDER_VERIFY = "provider_verify"
MODES = (MODE_CALLER, MODE_PROVIDER_CODE, MODE_PROVIDER_VERIFY)

#: ``deliver_code`` status. ``unknown``: the provider may or may not have
#: acted (a timeout). ``unavailable``: this deployment cannot deliver on the
#: channel at all (nothing configured, or configured inconsistently).
ACCEPTED = "accepted"
REJECTED = "rejected"
UNAVAILABLE = "unavailable"
UNKNOWN = "unknown"
STATUSES = (ACCEPTED, REJECTED, UNAVAILABLE, UNKNOWN)

INVALID_NUMBER = "invalid_number"
INSUFFICIENT_FUNDS = "insufficient_funds"
PROVIDER_ERROR = "provider_error"
TIMEOUT = "timeout"
UNCONFIGURED = "unconfigured"
RATE_LIMITED = "rate_limited"
CODE_LENGTH_MISMATCH = "code_length_mismatch"
REASONS = (
    INVALID_NUMBER, INSUFFICIENT_FUNDS, PROVIDER_ERROR, TIMEOUT,
    UNCONFIGURED, RATE_LIMITED, CODE_LENGTH_MISMATCH,
)

#: ``check_code`` result.
CHECK_OK = "ok"
CHECK_MISMATCH = "mismatch"
CHECK_EXPIRED = "expired"
CHECK_UNAVAILABLE = "unavailable"
CHECK_RESULTS = (CHECK_OK, CHECK_MISMATCH, CHECK_EXPIRED, CHECK_UNAVAILABLE)


# ── DTOs ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CodeRequest:
    """What a provider is asked to do. Built here from a validated payload."""

    channel: str
    phone: str
    code: Optional[str]
    code_length: int
    ttl_seconds: int
    language: str
    idempotency_key: str
    #: Seconds the provider may spend on the wire (``CODE_DELIVERY_TIMEOUT``).
    timeout_seconds: float = 10.0


@dataclass(frozen=True)
class CodeDelivery:
    """A provider's normalized answer. Raw provider payloads never leave the
    adapter; only these fields do."""

    status: str
    code: Optional[str] = None
    code_length: Optional[int] = None
    provider_ref: Optional[str] = None
    reason: Optional[str] = None


class CodeDeliveryError(Exception):
    """Raised by a provider (or an ``SMS_PROVIDER`` class) that knows WHY it
    failed. Anything else a provider raises is ``rejected/provider_error``,
    or ``unknown/timeout`` when it is a timeout."""

    def __init__(self, status: str, reason: Optional[str] = None, message: str = ""):
        super().__init__(message or f"{status}: {reason}")
        self.status = status
        self.reason = reason


@runtime_checkable
class CodeProvider(Protocol):
    """A code-delivery provider.

    ``mode`` is one of :data:`MODES`. ``code_length`` is the length of the
    codes the provider issues in the provider modes (``None``: whatever the
    caller asks for). ``check`` is required in ``provider_verify`` mode;
    ``report_outcome`` is optional in every mode.
    """

    mode: str
    code_length: Optional[int]

    def deliver(self, request: CodeRequest) -> CodeDelivery: ...


def secret_from_env(name: str) -> str:
    """A provider secret, read from the environment and nowhere else.

    Adapters call this instead of reading a setting: a credential that lives
    in a settings module ends up in a repository, a settings dump or a
    capabilities export. Raises ``ImproperlyConfigured`` when it is missing,
    which the facade reports as ``unavailable/unconfigured``.
    """
    value = os.environ.get(name, "")  # noqa: CFG001 — provider secret, env only by design
    if not value:
        raise ImproperlyConfigured(f"environment variable {name} is not set")
    return value


def mask_phone(phone: str) -> str:
    from .channels.sms import _mask

    return _mask(phone or "")


# ── Providers ────────────────────────────────────────────────────────────────


class PipelineSMSCodeProvider:
    """The SMS channel of the facade: the ``otp_code`` SMS, sent by the same
    pipeline the bus intake runs.

    ``process_notification`` restricted to ``sms`` renders the same text,
    resolves the same ``SMS_PROVIDER`` class, calls the same
    ``send(phone, body)``, writes the same journal row and honours the same
    delivery claim — ``idempotency_key`` is the event id, so a repeated call
    cannot send twice. The provider classes are untouched; this only reads
    the outcome back.
    """

    mode = MODE_CALLER
    code_length = None
    notification_type = "otp_code"

    def deliver(self, request: CodeRequest) -> CodeDelivery:
        from .outcomes import (
            DUPLICATE,
            FAILED,
            NO_ADDRESS,
            PROVIDER_UNCONFIGURED,
            RATE_LIMITED as JOURNAL_RATE_LIMITED,
            SENT,
        )
        from .services import process_notification

        result = process_notification(
            notification_type=self.notification_type,
            user_id=None,
            variables={"code": request.code, "expiry_minutes": request.ttl_seconds // 60},
            phone=request.phone,
            language=request.language or None,
            event_id=request.idempotency_key,
            only_channels=[CHANNEL_SMS],
        )
        outcome = result.channels.get(CHANNEL_SMS)
        if outcome is None:
            return CodeDelivery(status=UNAVAILABLE, reason=UNCONFIGURED)
        if outcome.status == SENT or outcome.reason == DUPLICATE:
            return CodeDelivery(status=ACCEPTED, code_length=len(request.code))
        if outcome.reason == NO_ADDRESS:
            return CodeDelivery(status=REJECTED, reason=INVALID_NUMBER)
        if outcome.reason == JOURNAL_RATE_LIMITED:
            return CodeDelivery(status=REJECTED, reason=RATE_LIMITED)
        if outcome.status == FAILED and outcome.reason == PROVIDER_UNCONFIGURED:
            return CodeDelivery(status=UNAVAILABLE, reason=UNCONFIGURED)
        if outcome.status == FAILED:
            status, reason = classify_failure(outcome.error)
            return CodeDelivery(status=status, reason=reason)
        return CodeDelivery(status=UNAVAILABLE, reason=PROVIDER_ERROR)


def classify_failure(exc: Optional[BaseException]) -> tuple[str, str]:
    """(status, reason) for an exception a provider raised."""
    if isinstance(exc, CodeDeliveryError):
        status = exc.status if exc.status in STATUSES else REJECTED
        reason = exc.reason if exc.reason in REASONS else PROVIDER_ERROR
        return status, reason
    if isinstance(exc, ImproperlyConfigured):
        return UNAVAILABLE, UNCONFIGURED
    if exc is not None and _is_timeout(exc):
        return UNKNOWN, TIMEOUT
    return REJECTED, PROVIDER_ERROR


def _is_timeout(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    return any(
        cls.__name__ in {"Timeout", "ReadTimeout", "ConnectTimeout", "TimeoutException"}
        for cls in type(exc).__mro__
    )


def code_provider(channel: str):
    """The provider behind *channel*; raises ``ImproperlyConfigured``."""
    if channel == CHANNEL_SMS:
        return PipelineSMSCodeProvider()
    if channel == CHANNEL_FLASH_CALL:
        from .channels.flash_call import get_provider

        return get_provider()
    raise ImproperlyConfigured(f"no code-delivery channel {channel!r}")


# ── The three operations ─────────────────────────────────────────────────────


def _checkpoint_key(channel: str, idempotency_key: str) -> str:
    return f"stapel_notifications:code_delivery:{channel}:{idempotency_key}"


def _answer(request: CodeRequest, mode: str, delivery: CodeDelivery) -> dict:
    code = delivery.code if (mode == MODE_PROVIDER_CODE and delivery.status == ACCEPTED) else None
    code_length = delivery.code_length
    if code_length is None:
        code_length = len(code) if code else request.code_length
    return {
        "status": delivery.status,
        "mode": mode,
        "code": code,
        "code_length": code_length,
        "provider_ref": delivery.provider_ref,
        "reason": None if delivery.status == ACCEPTED else (delivery.reason or PROVIDER_ERROR),
    }


def _validate(provider, request: CodeRequest) -> Optional[CodeDelivery]:
    """Refuse a call the provider cannot honour before it is made."""
    mode = getattr(provider, "mode", None)
    if mode not in MODES:
        return CodeDelivery(status=UNAVAILABLE, reason=UNCONFIGURED)
    if mode == MODE_CALLER and not request.code:
        return CodeDelivery(status=UNAVAILABLE, reason=CODE_LENGTH_MISMATCH)
    if mode == MODE_CALLER and len(request.code) != request.code_length:
        return CodeDelivery(status=UNAVAILABLE, reason=CODE_LENGTH_MISMATCH)
    declared = getattr(provider, "code_length", None)
    if mode != MODE_CALLER and declared is not None and declared != request.code_length:
        return CodeDelivery(status=UNAVAILABLE, reason=CODE_LENGTH_MISMATCH)
    return None


def _sanitize(mode: str, request: CodeRequest, delivery) -> CodeDelivery:
    """A provider's answer, held to the contract of its mode."""
    if not isinstance(delivery, CodeDelivery) or delivery.status not in STATUSES:
        return CodeDelivery(status=REJECTED, reason=PROVIDER_ERROR)
    if delivery.status != ACCEPTED:
        return delivery
    if mode == MODE_PROVIDER_CODE:
        code = delivery.code
        if not (isinstance(code, str) and code.isdigit() and len(code) == request.code_length):
            return CodeDelivery(status=REJECTED, reason=CODE_LENGTH_MISMATCH,
                                provider_ref=delivery.provider_ref)
    if mode == MODE_PROVIDER_VERIFY and not delivery.provider_ref:
        return CodeDelivery(status=REJECTED, reason=PROVIDER_ERROR)
    return delivery


def _journal(request: CodeRequest, mode: str, answer: dict) -> None:
    """One delivery-journal row per flash call, like every other channel.

    The SMS channel journals itself through the pipeline. Never the code.
    """
    from .models import NotificationLog
    from .channels.sms import canonical_phone

    sent = answer["status"] == ACCEPTED
    NotificationLog.objects.create(
        user_id=None,
        notification_type="otp_code",
        channel=request.channel,
        status="sent" if sent else "failed",
        reason="" if sent else (
            "provider_unconfigured" if answer["reason"] == UNCONFIGURED else "provider_failed"
        ),
        language=(request.language or "en")[:5],
        recipient=canonical_phone(request.phone) or "unknown",
        error_message="" if sent else f"{answer['status']}: {answer['reason']}",
        data={
            "notification_type": "otp_code",
            "event_id": request.idempotency_key,
            "mode": mode,
            "provider_ref": answer["provider_ref"],
        },
    )


def deliver_code(request: CodeRequest) -> dict:
    """Deliver one code; the answer of ``notifications.deliver_code``.

    The answer is checkpointed under ``(channel, idempotency_key)`` for the
    code's lifetime: a repeated call — the caller's retry after a lost reply —
    returns the first answer and makes no second call or SMS. A repeat that
    arrives while the first is still running answers ``unknown``.
    """
    from django.core.cache import cache

    key = _checkpoint_key(request.channel, request.idempotency_key)
    ttl = max(int(request.ttl_seconds), 60)
    if not cache.add(key, {"state": "pending"}, ttl):
        stored = cache.get(key) or {}
        if stored.get("state") == "done":
            return dict(stored["answer"])
        return {"status": UNKNOWN, "mode": None, "code": None,
                "code_length": request.code_length, "provider_ref": None, "reason": TIMEOUT}

    try:
        provider = code_provider(request.channel)
    except ImproperlyConfigured as exc:
        logger.error("code delivery on %s is not configured: %s", request.channel, exc)
        answer = _answer(request, MODE_CALLER, CodeDelivery(status=UNAVAILABLE, reason=UNCONFIGURED))
        cache.set(key, {"state": "done", "answer": answer}, ttl)
        return answer

    mode = getattr(provider, "mode", MODE_CALLER)
    delivery = _validate(provider, request)
    if delivery is None:
        try:
            delivery = _sanitize(mode, request, provider.deliver(request))
        except Exception as exc:
            status, reason = classify_failure(exc)
            delivery = CodeDelivery(status=status, reason=reason)
            log = logger.warning if status == UNKNOWN else logger.error
            log("code delivery on %s to %s failed: %s/%s (%s)",
                request.channel, mask_phone(request.phone), status, reason, type(exc).__name__)
    answer = _answer(request, mode, delivery)
    if request.channel != CHANNEL_SMS:
        _journal(request, mode, answer)
    if answer["status"] == ACCEPTED:
        logger.info("code delivery on %s to %s accepted (mode=%s)",
                    request.channel, mask_phone(request.phone), mode)
    elif answer["reason"] == INSUFFICIENT_FUNDS:
        logger.error("code delivery on %s refused: the provider account is out of funds",
                     request.channel)
    cache.set(key, {"state": "done", "answer": answer}, ttl)
    return answer


def check_code(channel: str, provider_ref: str, code: str, timeout_seconds: float = 10.0) -> dict:
    """``notifications.check_code``: the provider's verdict, or ``unavailable``.

    ``unavailable`` is an infrastructure answer, never a verdict on the code:
    the caller must not count it as a wrong guess.
    """
    try:
        provider = code_provider(channel)
    except ImproperlyConfigured as exc:
        logger.error("check_code on %s: not configured: %s", channel, exc)
        return {"result": CHECK_UNAVAILABLE}
    if getattr(provider, "mode", None) != MODE_PROVIDER_VERIFY or not hasattr(provider, "check"):
        logger.error("check_code on %s: the provider does not verify codes (mode=%s)",
                     channel, getattr(provider, "mode", None))
        return {"result": CHECK_UNAVAILABLE}
    try:
        result = provider.check(provider_ref, code, timeout_seconds=timeout_seconds)
    except Exception as exc:
        logger.warning("check_code on %s failed: %s", channel, type(exc).__name__)
        return {"result": CHECK_UNAVAILABLE}
    if result not in CHECK_RESULTS:
        logger.error("check_code on %s: provider answered %r", channel, result)
        return {"result": CHECK_UNAVAILABLE}
    return {"result": result}


def report_code_outcome(channel: str, provider_ref: str, verified: bool) -> None:
    """``notifications.report_code_outcome``: best effort, never raises."""
    try:
        provider = code_provider(channel)
    except ImproperlyConfigured:
        return None
    report = getattr(provider, "report_outcome", None)
    if report is None:
        return None
    try:
        report(provider_ref, bool(verified))
    except Exception as exc:
        logger.warning("report_code_outcome on %s failed: %s", channel, type(exc).__name__)
    return None


def request_from_payload(payload: dict) -> CodeRequest:
    from .conf import notifications_settings

    return CodeRequest(
        channel=payload["channel"],
        phone=payload["phone"],
        code=payload.get("code"),
        code_length=int(payload["code_length"]),
        ttl_seconds=int(payload["ttl_seconds"]),
        language=payload.get("language") or "",
        idempotency_key=payload["idempotency_key"],
        timeout_seconds=float(notifications_settings.CODE_DELIVERY_TIMEOUT),
    )


__all__ = [
    "ACCEPTED", "REJECTED", "UNAVAILABLE", "UNKNOWN", "STATUSES",
    "MODE_CALLER", "MODE_PROVIDER_CODE", "MODE_PROVIDER_VERIFY", "MODES",
    "CHANNEL_SMS", "CHANNEL_FLASH_CALL", "CHANNELS", "REASONS", "CHECK_RESULTS",
    "CodeRequest", "CodeDelivery", "CodeDeliveryError", "CodeProvider",
    "PipelineSMSCodeProvider", "classify_failure", "code_provider",
    "deliver_code", "check_code", "report_code_outcome", "request_from_payload",
    "secret_from_env", "mask_phone",
]
