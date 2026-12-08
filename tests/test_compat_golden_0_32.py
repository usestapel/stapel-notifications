"""Compatibility gate: an SMS passcode leaves exactly as it did on 0.32.1.

A deployment that keeps ``SMS_PROVIDER`` as it is (``gatewayapi`` or
``twilio`` in production, ``mock``/``unconfigured`` elsewhere) must not be
able to tell a later release from 0.32.1. Each scenario feeds the
``notification.requested`` envelope an auth service publishes for a phone
code (the ``otp_code`` payload, verbatim) through the intake handler and
records what reaches the outside: the HTTP request the provider makes, the
delivery journal rows and this package's log records. The transcripts in
``tests/golden/notifications_0_32/`` were recorded once on ``v0.32.1``.

What this cannot see: a real provider's answer and the network. The provider
is faked at the transport (``requests``, ``twilio.rest.Client``), the same
seam the provider code itself calls.

Recording: ``STAPEL_NOTIFICATIONS_GOLDEN_RECORD=1`` on 0.32.1 only.
"""
import difflib
import importlib.metadata
import json
import logging
import os
import re
import sys
import types
from pathlib import Path

import pytest
from django.test import override_settings

from stapel_notifications.conf import notifications_settings

pytestmark = pytest.mark.django_db

GOLDEN = Path(__file__).resolve().parent / "golden" / "notifications_0_32"
RECORD = os.environ.get("STAPEL_NOTIFICATIONS_GOLDEN_RECORD") == "1"
RECORDED_VERSION = "0.32.1"

#: The payload stapel-auth 0.55.0 publishes for a phone code (its own golden
#: transcript, ``phone_register.json``), with the code fixed.
AUTH_OTP_PAYLOAD = {
    "notification_type": "otp_code",
    "user_id": None,
    "email": None,
    "phone": "+4512345678",
    "telegram_chat_id": None,
    "language": "en-us",
    "variables": {"code": "482913", "expiry_minutes": 10},
}

BRAND = {"COMPANY_NAME": "Acme"}
GATEWAYAPI = {**BRAND, "SMS_PROVIDER": "gatewayapi", "GATEWAYAPI_TOKEN": "gw_tok",
              "GATEWAYAPI_SENDER": "Acme"}
TWILIO = {**BRAND, "SMS_PROVIDER": "twilio", "TWILIO_ACCOUNT_SID": "AC_sid",
          "TWILIO_AUTH_TOKEN": "tw_tok", "TWILIO_PHONE_NUMBER": "+15005550006"}

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class _Response:
    def __init__(self, ok=True, status_code=200, data=None):
        self.ok = ok
        self.status_code = status_code
        self.text = "fake-body"
        self._data = data if data is not None else {"ids": [7]}

    def json(self):
        return self._data

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")


class Wire:
    """Every call that would have left the process."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.response = _Response()
        requests = types.ModuleType("requests")

        def post(url, **kwargs):
            self.calls.append({"transport": "requests.post", "url": url, "kwargs": kwargs})
            return self.response

        requests.post = post
        monkeypatch.setitem(sys.modules, "requests", requests)

        wire = self

        class _Messages:
            def create(self, **kwargs):
                wire.calls.append({"transport": "twilio.messages.create", "kwargs": kwargs})

        class Client:
            def __init__(self, sid, token):
                wire.calls.append({"transport": "twilio.Client", "args": [sid, token]})
                self.messages = _Messages()

        rest = types.ModuleType("twilio.rest")
        rest.Client = Client
        twilio = types.ModuleType("twilio")
        twilio.rest = rest
        monkeypatch.setitem(sys.modules, "twilio", twilio)
        monkeypatch.setitem(sys.modules, "twilio.rest", rest)


class RecordingSMSProvider:
    """A host provider reached through a dotted ``SMS_PROVIDER`` path."""

    sent = []

    def send(self, phone, body):
        type(self).sent.append({"transport": "dotted.send", "phone": phone, "body": body})


class _Logs(logging.Handler):
    """INFO and above: DEBUG lines name optional siblings that may or may
    not be installed (the translate fallback), which is the environment, not
    the release."""

    def __init__(self):
        super().__init__(level=logging.INFO)
        self.records = []

    def emit(self, record):
        if record.name.startswith("stapel_notifications"):
            self.records.append(
                {"logger": record.name, "level": record.levelname, "message": record.getMessage()}
            )


def _scrub(obj):
    if isinstance(obj, dict):
        return {k: _scrub(v) for k, v in sorted(obj.items())}
    if isinstance(obj, (list, tuple)):
        return [_scrub(v) for v in obj]
    if isinstance(obj, str):
        # This module's import path depends on how pytest was invoked
        # (``tests.…`` in the repo, ``stapel_notifications.tests.…`` from
        # site-packages); the transcript records it as a placeholder.
        return _UUID.sub("<uuid>", obj.replace(f"{__name__}.", "<golden module>."))
    return obj


def _journal():
    from stapel_notifications.models import NotificationLog

    return [
        {
            "notification_type": row.notification_type,
            "channel": row.channel,
            "status": row.status,
            "language": row.language,
            "recipient": row.recipient,
            "title": row.title,
            "body": row.body,
            "data": row.data,
            "error_message": row.error_message,
            "reason": row.reason,
            "device_count": row.device_count,
            "user_id": str(row.user_id) if row.user_id else None,
        }
        for row in NotificationLog.objects.order_by("channel", "created_at")
    ]


def _deliver(payload, *, via_bus=False):
    """Hand one envelope to this package the way a deployment does."""
    from stapel_core.bus import Event

    from stapel_notifications.intake import handle_notification_requested

    if via_bus:
        from stapel_core.notifications import request_notification

        from stapel_notifications.intake import ensure_in_process_consumer

        ensure_in_process_consumer()
        kwargs = {k: v for k, v in payload.items() if k != "notification_type" and v is not None}
        request_notification(payload["notification_type"], source_service="auth", **kwargs)
        return
    handle_notification_requested(Event(
        event_type="notification.requested", service="auth", payload=dict(payload),
        key=payload.get("phone"),
    ))


def _run(settings_dict, payload=AUTH_OTP_PAYLOAD, *, monkeypatch, response=None,
         via_bus=False, capture_on_commit=None):
    wire = Wire(monkeypatch)
    if response is not None:
        wire.response = response
    RecordingSMSProvider.sent = []
    handler = _Logs()
    root = logging.getLogger()
    logger = logging.getLogger("stapel_notifications")
    old = logger.level
    logger.setLevel(logging.DEBUG)
    root.addHandler(handler)
    error = None
    try:
        with override_settings(STAPEL_NOTIFICATIONS=settings_dict):
            notifications_settings.reload()
            try:
                if capture_on_commit is not None:
                    with capture_on_commit(execute=True):
                        _deliver(payload, via_bus=via_bus)
                else:
                    _deliver(payload, via_bus=via_bus)
            except Exception as exc:  # the transcript records what escaped
                error = f"{type(exc).__name__}: {exc}"
    finally:
        root.removeHandler(handler)
        logger.setLevel(old)
        notifications_settings.reload()
    return _scrub({
        "settings": settings_dict,
        "payload": payload,
        "wire": wire.calls + RecordingSMSProvider.sent,
        "journal": _journal(),
        "logs": handler.records,
        "raised": error,
    })


SCENARIOS = {
    "sms_gatewayapi": lambda mp, cc: _run(GATEWAYAPI, monkeypatch=mp),
    "sms_gatewayapi_http_error": lambda mp, cc: _run(
        GATEWAYAPI, monkeypatch=mp, response=_Response(ok=False, status_code=500)),
    "sms_gatewayapi_without_token": lambda mp, cc: _run(
        {**GATEWAYAPI, "GATEWAYAPI_TOKEN": ""}, monkeypatch=mp),
    "sms_gatewayapi_russian": lambda mp, cc: _run(
        GATEWAYAPI, {**AUTH_OTP_PAYLOAD, "language": "ru", "phone": "+79991230136"},
        monkeypatch=mp),
    "sms_gatewayapi_over_the_bus": lambda mp, cc: _run(
        GATEWAYAPI, monkeypatch=mp, via_bus=True, capture_on_commit=cc),
    "sms_twilio": lambda mp, cc: _run(TWILIO, monkeypatch=mp),
    "sms_twilio_without_credentials": lambda mp, cc: _run(
        {**TWILIO, "TWILIO_AUTH_TOKEN": ""}, monkeypatch=mp),
    "sms_mock": lambda mp, cc: _run({**BRAND, "SMS_PROVIDER": "mock"}, monkeypatch=mp),
    "sms_default_config": lambda mp, cc: _run({}, monkeypatch=mp),
    "sms_dotted_path": lambda mp, cc: _run(
        {**BRAND, "SMS_PROVIDER": f"{__name__}.RecordingSMSProvider"}, monkeypatch=mp),
    "phone_invitation_gatewayapi": lambda mp, cc: _run(GATEWAYAPI, {
        "notification_type": "workspace.invitation.phone", "user_id": None, "email": None,
        "phone": "+4512345678", "telegram_chat_id": None, "language": "en",
        "variables": {"workspace_name": "Nord", "inviter_name": "Ann",
                      "accept_url": "https://shop.example/i/abc"},
    }, monkeypatch=mp),
}


def _dump(obj) -> str:
    return json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_sms_leaves_as_on_0_32(name, monkeypatch, django_capture_on_commit_callbacks):
    actual = _dump(SCENARIOS[name](monkeypatch, django_capture_on_commit_callbacks))
    path = GOLDEN / "transcript" / f"{name}.json"
    if RECORD:
        installed = importlib.metadata.version("stapel-notifications")
        assert installed == RECORDED_VERSION, (
            f"recorded on {RECORDED_VERSION} only; stapel-notifications {installed} is installed"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(actual)
    expected = path.read_text()
    assert actual == expected, "".join(difflib.unified_diff(
        expected.splitlines(True), actual.splitlines(True), "golden 0.32.1", "this build", n=4))


def test_the_transcripts_saw_the_wire():
    """Agreement with an empty recording would prove nothing."""
    gw = json.loads((GOLDEN / "transcript" / "sms_gatewayapi.json").read_text())
    (call,) = gw["wire"]
    assert call["url"] == "https://gatewayapi.com/rest/mtsms"
    assert call["kwargs"]["json"]["recipients"] == [{"msisdn": 4512345678}]
    assert "482913" in call["kwargs"]["json"]["message"]
    tw = json.loads((GOLDEN / "transcript" / "sms_twilio.json").read_text())
    assert [c["transport"] for c in tw["wire"]] == ["twilio.Client", "twilio.messages.create"]
    assert {r["status"] for r in gw["journal"] if r["channel"] == "sms"} == {"sent"}


# ─────────────────────────────────────────────────────────────────────────────
# Settings surface
# ─────────────────────────────────────────────────────────────────────────────


def _surface() -> dict:
    from stapel_notifications.channels import email, push, sms, telegram
    from stapel_notifications.conf import DEFAULTS, PROVIDER_SETTINGS

    return {
        "defaults": json.loads(json.dumps(DEFAULTS, sort_keys=True, default=repr)),
        "provider_settings": list(PROVIDER_SETTINGS),
        "providers": {
            "email": sorted(email._PROVIDERS),
            "push": sorted(push._PROVIDERS),
            "sms": {k: f"{v.__module__}.{v.__qualname__}" for k, v in sorted(sms._PROVIDERS.items())},
            "telegram": sorted(telegram._PROVIDERS),
        },
    }


def test_settings_surface_only_grows():
    current = _surface()
    path = GOLDEN / "surface.json"
    if RECORD:
        assert importlib.metadata.version("stapel-notifications") == RECORDED_VERSION
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_dump(current))
    golden = json.loads(path.read_text())
    assert golden["defaults"], "the snapshot did not see the defaults"
    lost = {k: v for k, v in golden["defaults"].items() if current["defaults"].get(k, "<absent>") != v}
    assert lost == {}
    assert current["provider_settings"][: len(golden["provider_settings"])] == golden["provider_settings"]
    for channel, names in golden["providers"].items():
        if isinstance(names, dict):
            assert {k: current["providers"][channel].get(k) for k in names} == names
        else:
            assert set(names) <= set(current["providers"][channel])


def test_sms_provider_default_is_unconfigured():
    """Named, not read back: a shipped default that sends nothing loudly."""
    from stapel_notifications.conf import DEFAULTS

    assert DEFAULTS["SMS_PROVIDER"] == "unconfigured"
    assert DEFAULTS["GATEWAYAPI_SENDER"] == ""
    assert DEFAULTS["GATEWAYAPI_TOKEN"] == ""
    assert DEFAULTS["TWILIO_ACCOUNT_SID"] == ""
