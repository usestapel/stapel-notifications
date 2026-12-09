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

import base64
import logging
import math
import os
import re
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
#: ``unknown``: the first call under this idempotency key is still running.
IN_PROGRESS = "in_progress"
#: ``rejected``: this idempotency key was used with another channel, number
#: or code. Nothing was sent for this call.
IDEMPOTENCY_CONFLICT = "idempotency_conflict"
#: ``unknown``: this key's checkpoint cannot be read (written under a secret
#: no longer known, or tampered with). Something may have been sent.
CHECKPOINT_UNREADABLE = "checkpoint_unreadable"
REASONS = (
    INVALID_NUMBER, INSUFFICIENT_FUNDS, PROVIDER_ERROR, TIMEOUT,
    UNCONFIGURED, RATE_LIMITED, CODE_LENGTH_MISMATCH, IN_PROGRESS,
    IDEMPOTENCY_CONFLICT, CHECKPOINT_UNREADABLE,
)

#: Seconds the SMS channel may spend on the wire: the ``gatewayapi`` class's
#: own request timeout, which the facade does not change (0.32 bytes).
SMS_WIRE_TIMEOUT = 15
#: Margin a caller's function timeout needs above the provider's.
FUNCTION_TIMEOUT_MARGIN = 5

_E164 = re.compile(r"\A\+[1-9][0-9]{6,14}\Z")
_DIGITS = re.compile(r"\A[0-9]{3,10}\Z")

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
        from .channels.sms import canonical_phone
        from .models import NotificationDelivery
        from .services import process_notification

        claims = NotificationDelivery.objects.filter(
            event_id=request.idempotency_key, channel=CHANNEL_SMS)
        if claims.exclude(recipient=canonical_phone(request.phone)).exists():
            # The key already went to another number: the claim (keyed by
            # recipient) would let this one through as a second SMS.
            return CodeDelivery(status=REJECTED, reason=IDEMPOTENCY_CONFLICT)
        result = process_notification(
            notification_type=self.notification_type,
            user_id=None,
            variables={"code": request.code, "expiry_minutes": expiry_minutes(request.ttl_seconds)},
            phone=request.phone,
            language=request.language or None,
            event_id=request.idempotency_key,
            only_channels=[CHANNEL_SMS],
        )
        outcome = result.channels.get(CHANNEL_SMS)
        if outcome is None:
            return CodeDelivery(status=UNAVAILABLE, reason=UNCONFIGURED)
        if outcome.status == SENT:
            return CodeDelivery(status=ACCEPTED, code_length=len(request.code))
        if outcome.reason == DUPLICATE:
            # Somebody holds the claim. Only a confirmed send is "accepted";
            # a claim still in flight may yet fail, so it is "unknown".
            if claims.filter(state=NotificationDelivery.DELIVERED).exists():
                return CodeDelivery(status=ACCEPTED, code_length=len(request.code))
            return CodeDelivery(status=UNKNOWN, reason=IN_PROGRESS)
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


def expiry_minutes(ttl_seconds: int) -> int:
    """Minutes the SMS text announces: rounded up, never zero.

    Equal to ``ttl // 60`` for whole minutes, which is what auth sends over
    the bus, so the text of a 10-minute code is the 0.32 text."""
    return max(1, math.ceil(int(ttl_seconds) / 60))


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
    """The wire answer: every field normalized, whatever the provider said."""
    status = delivery.status if delivery.status in STATUSES else REJECTED
    code = delivery.code if (mode == MODE_PROVIDER_CODE and status == ACCEPTED) else None
    if code:
        code_length = len(code)
    elif isinstance(delivery.code_length, int) and delivery.code_length > 0:
        code_length = delivery.code_length
    else:
        code_length = request.code_length
    ref = delivery.provider_ref
    ref = str(ref)[:255] if ref not in (None, "") else None
    reason = None
    if status != ACCEPTED:
        reason = delivery.reason if delivery.reason in REASONS else PROVIDER_ERROR
    return {
        "status": status,
        "mode": mode if mode in MODES else MODE_CALLER,
        "code": code,
        "code_length": code_length,
        "provider_ref": ref,
        "reason": reason,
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
        reason = delivery.reason if delivery.reason in REASONS else PROVIDER_ERROR
        return CodeDelivery(status=delivery.status, reason=reason,
                            provider_ref=delivery.provider_ref)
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
        data={"notification_type": "otp_code", "event_id": request.idempotency_key},
        library_facts={"mode": answer["mode"], "provider_ref": answer["provider_ref"]},
    )


def _secrets() -> list[str]:
    """SECRET_KEY first, then SECRET_KEY_FALLBACKS: a checkpoint written
    before a rotation stays readable while the old key is a fallback."""
    from django.conf import settings

    return [settings.SECRET_KEY, *getattr(settings, "SECRET_KEY_FALLBACKS", [])]


def _hmac(salt: str, value: str, secret: str):
    from django.utils.crypto import salted_hmac

    return salted_hmac(salt, value, secret=secret, algorithm="sha256")


def _fingerprint(request: CodeRequest, secret: Optional[str] = None) -> str:
    """What the idempotency key was first used for, keyed with a secret so
    the checkpoint does not reveal the code it binds."""
    material = "\x1f".join((request.channel, request.phone, request.code or "",
                            str(request.code_length)))
    return _hmac("stapel_notifications.code_delivery.binding", material,
                 secret if secret is not None else _secrets()[0]).hexdigest()


def _key_id(secret: str) -> str:
    """Names the secret a checkpoint was written under, without revealing it."""
    return _hmac("stapel_notifications.code_delivery.key_id", "", secret).hexdigest()[:16]


def _known_key(stored: dict) -> Optional[str]:
    """The current or fallback secret *stored* was written under, if any."""
    for secret in _secrets():
        if stored.get("key_id") == _key_id(secret):
            return secret
    return None


def _cipher_key(checkpoint_key: str, secret: str) -> bytes:
    return _hmac("stapel_notifications.code_delivery.seal", checkpoint_key, secret).digest()


def _seal(checkpoint_key: str, code: str, secret: Optional[str] = None) -> str:
    """AES-GCM under a key derived from the secret and the checkpoint key,
    which is also the associated data: a blob is readable only where it was
    written."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    key = _cipher_key(checkpoint_key, secret if secret is not None else _secrets()[0])
    sealed = AESGCM(key).encrypt(nonce, code.encode(), checkpoint_key.encode())
    return base64.urlsafe_b64encode(nonce + sealed).decode()


def _unseal(checkpoint_key: str, token: str, secret: str) -> Optional[str]:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        raw = base64.urlsafe_b64decode(token.encode())
        return AESGCM(_cipher_key(checkpoint_key, secret)).decrypt(
            raw[:12], raw[12:], checkpoint_key.encode()).decode()
    except (InvalidTag, ValueError, TypeError):
        return None


def _store(cache, key: str, request: CodeRequest, answer: dict, ttl: int) -> None:
    """The answer as kept for a retry: never the code in the clear."""
    secret = _secrets()[0]
    kept = {**answer, "code": None}
    sealed = _seal(key, answer["code"], secret) if answer.get("code") else None
    cache.set(key, {"state": "done", "key_id": _key_id(secret),
                    "binding": _fingerprint(request, secret), "answer": kept,
                    "sealed_code": sealed}, ttl)


def _replay(key: str, stored: dict, secret: str) -> dict:
    answer = dict(stored["answer"])
    if stored.get("sealed_code"):
        code = _unseal(key, stored["sealed_code"], secret)
        if code is None:
            # Tampered, or moved from another key: an accepted answer without
            # its code would be unusable, and the code may have left.
            logger.error("code delivery checkpoint %s cannot be unsealed", key)
            return {**answer, "status": UNKNOWN, "code": None, "reason": CHECKPOINT_UNREADABLE}
        answer["code"] = code
    return answer


def _from_checkpoint(request: CodeRequest, key: str, stored: dict) -> dict:
    """The answer for a call that found its key already taken."""
    if not stored:
        # Taken a moment ago and already gone (expired or evicted between
        # add and get): somebody is or was on it.
        return _refusal(request, UNKNOWN, IN_PROGRESS)
    secret = _known_key(stored)
    if secret is None:
        # Written under a secret that is neither SECRET_KEY nor a fallback:
        # whether this is the same request cannot be told, and something may
        # have been sent. Never a refusal that claims nothing went out.
        logger.error("code delivery checkpoint %s was written under an unknown secret", key)
        return _refusal(request, UNKNOWN, CHECKPOINT_UNREADABLE)
    if stored.get("binding") != _fingerprint(request, secret):
        logger.warning("code delivery on %s: idempotency key reused for another request",
                       request.channel)
        return _refusal(request, REJECTED, IDEMPOTENCY_CONFLICT)
    if stored.get("state") == "done":
        return _replay(key, stored, secret)
    return _refusal(request, UNKNOWN, IN_PROGRESS)


def _refusal(request: CodeRequest, status: str, reason: str) -> dict:
    return {"status": status, "mode": None, "code": None,
            "code_length": request.code_length, "provider_ref": None, "reason": reason}


def deliver_code(request: CodeRequest) -> dict:
    """Deliver one code; the answer of ``notifications.deliver_code``.

    The answer is checkpointed under ``(channel, idempotency_key)`` for the
    code's lifetime (``ttl_seconds``), bound to the channel, number and code
    it was first used with: a repeated call — the caller's retry after a lost
    reply — returns the first answer and makes no second call or SMS; the same
    key with another number or code is refused (``idempotency_conflict``).
    A repeat that arrives while the first is still running answers
    ``unknown/in_progress``. A provider's code is kept sealed (AES-GCM, key
    derived from SECRET_KEY), never in the clear.
    """
    from django.core.cache import cache

    key = _checkpoint_key(request.channel, request.idempotency_key)
    ttl = max(int(request.ttl_seconds), 1)
    secret = _secrets()[0]
    pending = {"state": "pending", "key_id": _key_id(secret),
               "binding": _fingerprint(request, secret)}
    if not cache.add(key, pending, ttl):
        return _from_checkpoint(request, key, cache.get(key) or {})

    try:
        answer = _deliver_once(request)
    except BaseException:
        # Whatever escaped, the key must not stay "in progress" for the
        # code's lifetime: the caller's retry would be turned away unheard.
        cache.delete(key)
        raise
    _store(cache, key, request, answer, ttl)
    return answer


def _deliver_once(request: CodeRequest) -> dict:
    try:
        provider = code_provider(request.channel)
    except Exception as exc:
        logger.error("code delivery on %s is not configured: %s: %s",
                     request.channel, type(exc).__name__, exc)
        answer = _answer(request, MODE_CALLER, CodeDelivery(status=UNAVAILABLE, reason=UNCONFIGURED))
        if request.channel != CHANNEL_SMS:
            _journal(request, MODE_CALLER, answer)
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


class CodePayloadError(ValueError):
    """A ``deliver_code`` payload the facade will not act on. Checked here as
    well as by the comm schema, which a deployment may switch off."""


def request_from_payload(payload: dict) -> CodeRequest:
    def need(cond, what):
        if not cond:
            raise CodePayloadError(f"notifications.deliver_code: {what}")

    need(isinstance(payload, dict), "payload must be an object")
    channel = payload.get("channel")
    need(channel in CHANNELS, f"channel must be one of {list(CHANNELS)}")
    phone = payload.get("phone")
    need(isinstance(phone, str) and _E164.match(phone), "phone must be E.164")
    code = payload.get("code")
    need(code is None or (isinstance(code, str) and _DIGITS.match(code)),
         "code must be 3-10 digits or null")
    code_length = payload.get("code_length")
    need(isinstance(code_length, int) and not isinstance(code_length, bool)
         and 3 <= code_length <= 10, "code_length must be an integer 3-10")
    ttl = payload.get("ttl_seconds")
    need(isinstance(ttl, int) and not isinstance(ttl, bool) and 1 <= ttl <= 86400,
         "ttl_seconds must be an integer 1-86400")
    key = payload.get("idempotency_key")
    need(isinstance(key, str) and 8 <= len(key) <= 128, "idempotency_key must be 8-128 characters")
    language = payload.get("language") or ""
    need(isinstance(language, str) and len(language) <= 16, "language must be a short string")
    return CodeRequest(
        channel=channel,
        phone=phone,
        code=code,
        code_length=code_length,
        ttl_seconds=ttl,
        language=language,
        idempotency_key=key,
        timeout_seconds=code_delivery_timeout(),
    )


DEFAULT_CODE_DELIVERY_TIMEOUT = 10.0


def parse_timeout(value) -> Optional[float]:
    """*value* as a positive, finite number of seconds, else ``None``."""
    if isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if 0 < seconds < float("inf") else None


def code_delivery_timeout() -> float:
    """``CODE_DELIVERY_TIMEOUT``, or 10 s when it is not a positive number
    (``checks.W010`` says so at boot)."""
    from .conf import notifications_settings

    seconds = parse_timeout(notifications_settings.CODE_DELIVERY_TIMEOUT)
    return DEFAULT_CODE_DELIVERY_TIMEOUT if seconds is None else seconds


def provider_timeout() -> float:
    """The longest a provider call may take: the flash-call providers' bound
    (``CODE_DELIVERY_TIMEOUT``) or the SMS classes' own (``SMS_WIRE_TIMEOUT``)."""
    return max(code_delivery_timeout(), float(SMS_WIRE_TIMEOUT))


def recommended_function_timeouts() -> dict:
    """The ``STAPEL_COMM["FUNCTION_TIMEOUTS"]`` entry a caller needs.

    The comm default (5 s) is shorter than a provider may legitimately take,
    so a caller using it would time out on a code that was in fact sent —
    and, if it then retries under a new key, send a second one."""
    return {"notifications.": provider_timeout() + FUNCTION_TIMEOUT_MARGIN}


__all__ = [
    "ACCEPTED", "REJECTED", "UNAVAILABLE", "UNKNOWN", "STATUSES",
    "MODE_CALLER", "MODE_PROVIDER_CODE", "MODE_PROVIDER_VERIFY", "MODES",
    "CHANNEL_SMS", "CHANNEL_FLASH_CALL", "CHANNELS", "REASONS", "CHECK_RESULTS",
    "CodeRequest", "CodeDelivery", "CodeDeliveryError", "CodeProvider",
    "PipelineSMSCodeProvider", "classify_failure", "code_provider",
    "deliver_code", "check_code", "report_code_outcome", "request_from_payload",
    "secret_from_env", "mask_phone", "CodePayloadError", "expiry_minutes",
    "provider_timeout", "recommended_function_timeouts", "code_delivery_timeout",
    "parse_timeout", "DEFAULT_CODE_DELIVERY_TIMEOUT", "CHECKPOINT_UNREADABLE",
    "IN_PROGRESS", "IDEMPOTENCY_CONFLICT", "SMS_WIRE_TIMEOUT",
]
