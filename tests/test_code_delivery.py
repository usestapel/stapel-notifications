"""The code facade: notifications.deliver_code / check_code / report_code_outcome.

Contract tests of the three provider modes run twice — in process and over
the HTTP function route a split deployment uses — against the scripted
providers in ``code_delivery_testing``. The SMS channel of the facade is held
to the 0.32.1 golden transcript: a code sent through ``deliver_code`` reaches
``gatewayapi`` and ``twilio`` as the very request the bus path makes.
"""
import json
import logging
import sys
import types
from pathlib import Path
from urllib.parse import urlparse

import pytest
from django.core.cache import cache
from django.test import Client, override_settings

from stapel_core.comm import call
from stapel_core.comm.http import get_function_urls

from stapel_notifications import code_delivery_testing as scripted
from stapel_notifications.conf import notifications_settings

pytestmark = pytest.mark.django_db

GOLDEN = Path(__file__).resolve().parent / "golden" / "notifications_0_32" / "transcript"
TESTING = "stapel_notifications.code_delivery_testing"
BRAND = {"COMPANY_NAME": "Acme"}
GATEWAYAPI = {**BRAND, "SMS_PROVIDER": "gatewayapi", "GATEWAYAPI_TOKEN": "gw_tok",
              "GATEWAYAPI_SENDER": "Acme"}
TWILIO = {**BRAND, "SMS_PROVIDER": "twilio", "TWILIO_ACCOUNT_SID": "AC_sid",
          "TWILIO_AUTH_TOKEN": "tw_tok", "TWILIO_PHONE_NUMBER": "+15005550006"}
PHONE = "+4512345678"

# The HTTP route a split deployment mounts.
urlpatterns = [*get_function_urls("notifications/")]


@pytest.fixture(autouse=True)
def _fresh():
    cache.clear()
    scripted.reset_test_providers()
    notifications_settings.reload()
    yield
    cache.clear()
    notifications_settings.reload()


def _flash(provider: str, **extra):
    return override_settings(STAPEL_NOTIFICATIONS={
        **BRAND, "FLASH_CALL_PROVIDER": f"{TESTING}.{provider}", **extra,
    })


def _req(channel="flash_call", code=None, code_length=4, key="attempt-0001", **extra):
    payload = {"channel": channel, "phone": PHONE, "code": code, "code_length": code_length,
               "ttl_seconds": 300, "language": "en", "idempotency_key": key}
    payload.update(extra)
    return payload


class _HttpSession:
    """``requests.Session`` stand-in that carries the call through Django."""

    def __init__(self):
        self.client = Client()
        self.posts = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.posts.append(url)
        resp = self.client.post(
            urlparse(url).path, data=json, content_type="application/json",
            HTTP_X_API_KEY=(headers or {}).get("X-API-KEY", ""),
        )
        resp.json = lambda: __import__("json").loads(resp.content)
        resp.headers = {"Content-Type": resp["Content-Type"]}
        resp.text = resp.content.decode()
        return resp


@pytest.fixture(params=["inprocess", "http"])
def transport(request, monkeypatch):
    """Run the test once in process and once over the HTTP function route."""
    if request.param == "inprocess":
        yield "inprocess"
        return
    session = _HttpSession()
    monkeypatch.setattr("stapel_core.comm.functions._http_session", lambda: session)
    with override_settings(
        ROOT_URLCONF=__name__,
        SERVICE_API_KEY="svc-key",
        MIDDLEWARE=["stapel_core.django.jwt.middleware.ServiceAPIKeyMiddleware"],
        STAPEL_COMM={"FUNCTION_TRANSPORT": "http",
                     "FUNCTION_ROUTES": {"notifications.": "http://notifications.internal/notifications/"}},
    ):
        yield "http"
    assert session.posts, "the HTTP transport was never used"


# ── The three modes, both transports ─────────────────────────────────────────


def test_caller_mode(transport):
    with _flash("CallerTestProvider"):
        answer = call("notifications.deliver_code", _req(code="4821"))
    assert answer == {"status": "accepted", "mode": "caller", "code": None, "code_length": 4,
                      "provider_ref": "caller-1", "reason": None}
    (sent,) = scripted.CallerTestProvider.calls
    assert (sent.phone, sent.code, sent.idempotency_key) == (PHONE, "4821", "attempt-0001")


def test_provider_code_mode_returns_the_code_as_a_string(transport):
    with _flash("ProviderCodeTestProvider"):
        answer = call("notifications.deliver_code", _req(code=None))
    assert answer == {"status": "accepted", "mode": "provider_code", "code": "0427",
                      "code_length": 4, "provider_ref": "code-1", "reason": None}
    assert scripted.ProviderCodeTestProvider.calls[0].code is None


def test_provider_verify_mode_and_check(transport):
    with _flash("ProviderVerifyTestProvider"):
        answer = call("notifications.deliver_code", _req(code=None))
        assert answer == {"status": "accepted", "mode": "provider_verify", "code": None,
                          "code_length": 4, "provider_ref": "verify-1", "reason": None}
        ref = answer["provider_ref"]
        assert call("notifications.check_code",
                    {"channel": "flash_call", "provider_ref": ref, "code": "1111"}) == {"result": "mismatch"}
        assert call("notifications.check_code",
                    {"channel": "flash_call", "provider_ref": ref, "code": "5081"}) == {"result": "ok"}
        assert call("notifications.check_code",
                    {"channel": "flash_call", "provider_ref": ref, "code": "5081"}) == {"result": "expired"}


def test_report_outcome_reaches_the_provider(transport):
    with _flash("ProviderVerifyTestProvider"):
        assert call("notifications.report_code_outcome",
                    {"channel": "flash_call", "provider_ref": "verify-1", "verified": True}) is None
    assert scripted.ProviderVerifyTestProvider.outcomes == [("verify-1", True)]


def test_a_retry_with_the_same_key_calls_nobody_twice(transport):
    with _flash("ProviderCodeTestProvider"):
        first = call("notifications.deliver_code", _req(code=None, key="attempt-retry"))
        again = call("notifications.deliver_code", _req(code=None, key="attempt-retry"))
        other = call("notifications.deliver_code", _req(code=None, key="attempt-other"))
    assert again == first
    assert other["code"] == "9310"
    assert len(scripted.ProviderCodeTestProvider.calls) == 2


# ── Failures, normalized ─────────────────────────────────────────────────────


def test_the_default_is_a_refusal_not_a_mock():
    from stapel_notifications.models import NotificationLog

    answer = call("notifications.deliver_code", _req(code="4821"))
    assert answer["status"] == "unavailable"
    assert answer["reason"] == "unconfigured"
    row = NotificationLog.objects.get(channel="flash_call")
    assert (row.status, row.reason) == ("failed", "provider_unconfigured")


def test_mock_accepts_in_caller_mode():
    with override_settings(STAPEL_NOTIFICATIONS={**BRAND, "FLASH_CALL_PROVIDER": "mock"}):
        answer = call("notifications.deliver_code", _req(code="4821"))
    assert (answer["status"], answer["mode"], answer["provider_ref"]) == (
        "accepted", "caller", "mock:attempt-0001")


def test_insufficient_funds_is_a_confirmed_refusal_and_an_error_log(caplog):
    with _flash("FailingTestProvider"), caplog.at_level(logging.ERROR):
        answer = call("notifications.deliver_code", _req(code="4821"))
    assert (answer["status"], answer["reason"]) == ("rejected", "insufficient_funds")
    assert any("out of funds" in r.getMessage() for r in caplog.records)


def test_a_timeout_is_unknown_not_a_refusal():
    scripted.CallerTestProvider.fail_with = TimeoutError("read timed out")
    with _flash("CallerTestProvider"):
        answer = call("notifications.deliver_code", _req(code="4821"))
    assert (answer["status"], answer["reason"]) == ("unknown", "timeout")


def test_any_other_provider_exception_is_provider_error():
    scripted.CallerTestProvider.fail_with = ValueError("bad gateway answer")
    with _flash("CallerTestProvider"):
        answer = call("notifications.deliver_code", _req(code="4821"))
    assert (answer["status"], answer["reason"]) == ("rejected", "provider_error")


def test_a_length_the_provider_cannot_issue_is_refused_before_the_call():
    with _flash("ProviderCodeTestProvider"):
        answer = call("notifications.deliver_code", _req(code=None, code_length=6))
    assert (answer["status"], answer["reason"]) == ("unavailable", "code_length_mismatch")
    assert scripted.ProviderCodeTestProvider.calls == []


def test_a_provider_code_of_the_wrong_shape_is_not_passed_on():
    scripted.ProviderCodeTestProvider.codes = ("12a4",)
    try:
        with _flash("ProviderCodeTestProvider"):
            answer = call("notifications.deliver_code", _req(code=None))
    finally:
        scripted.ProviderCodeTestProvider.codes = ("0427", "9310")
    assert answer["status"] == "rejected"
    assert answer["code"] is None


def test_caller_mode_without_a_code_is_refused():
    with _flash("CallerTestProvider"):
        answer = call("notifications.deliver_code", _req(code=None))
    assert (answer["status"], answer["reason"]) == ("unavailable", "code_length_mismatch")


def test_check_code_on_a_provider_that_does_not_verify_is_unavailable():
    with _flash("ProviderCodeTestProvider"):
        assert call("notifications.check_code",
                    {"channel": "flash_call", "provider_ref": "x", "code": "0427"}) == {"result": "unavailable"}


def test_check_code_when_the_provider_breaks_is_unavailable(monkeypatch):
    def boom(self, provider_ref, code, timeout_seconds=10.0):
        raise ConnectionError("down")

    monkeypatch.setattr(scripted.ProviderVerifyTestProvider, "check", boom)
    with _flash("ProviderVerifyTestProvider"):
        assert call("notifications.check_code",
                    {"channel": "flash_call", "provider_ref": "x", "code": "0427"}) == {"result": "unavailable"}


def test_report_outcome_swallows_provider_errors(monkeypatch):
    def boom(self, provider_ref, verified):
        raise ConnectionError("down")

    monkeypatch.setattr(scripted.CallerTestProvider, "report_outcome", boom)
    with _flash("CallerTestProvider"):
        assert call("notifications.report_code_outcome",
                    {"channel": "flash_call", "provider_ref": "x", "verified": False}) is None


def test_the_payload_schema_refuses_a_number_that_is_not_e164():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(
        (Path(__file__).resolve().parent.parent / "schemas" / "functions"
         / "notifications.deliver_code.json").read_text())
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(_req(code="4821", phone="8 999 123"), schema)
    jsonschema.validate(_req(code="4821"), schema)


# ── The flash-call journal row ───────────────────────────────────────────────


def test_a_call_is_journalled_without_its_code():
    from stapel_notifications.models import NotificationLog

    with _flash("ProviderCodeTestProvider"):
        call("notifications.deliver_code", _req(code=None, key="attempt-journal"))
    row = NotificationLog.objects.get(channel="flash_call")
    assert (row.status, row.recipient, row.notification_type) == ("sent", PHONE, "otp_code")
    assert row.data == {"notification_type": "otp_code", "event_id": "attempt-journal",
                        "mode": "provider_code", "provider_ref": "code-1"}
    assert "0427" not in json.dumps(row.data) + row.body + row.title + row.error_message


def test_a_callers_variables_cannot_pose_as_library_facts():
    """``mode`` / ``provider_ref`` from a caller stay out of the journal, as in 0.32."""
    from stapel_notifications.telemetry import telemetry

    assert telemetry("otp_code", {"mode": "x", "provider_ref": "eyJhbGciOi.secret.token",
                                  "code": "1"}) == {}


def test_logs_never_carry_the_number_or_the_code(caplog):
    with caplog.at_level(logging.DEBUG):
        with _flash("ProviderCodeTestProvider"):
            call("notifications.deliver_code", _req(code=None))
        with _flash("CallerTestProvider"):
            call("notifications.deliver_code", _req(code="4821", key="attempt-0002"))
        with override_settings(STAPEL_NOTIFICATIONS={**BRAND, "FLASH_CALL_PROVIDER": "mock"}):
            call("notifications.deliver_code", _req(code="4821", key="attempt-0003"))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert text, "nothing was logged, so nothing was checked"
    assert PHONE not in text and "12345678" not in text
    assert "0427" not in text and "4821" not in text


# ── SMS through the facade: the 0.32.1 request, byte for byte ────────────────


class _Wire:
    def __init__(self, monkeypatch, response_ok=True, exc=None):
        self.calls = []
        requests = types.ModuleType("requests")

        class _Resp:
            ok = response_ok
            status_code = 200 if response_ok else 500
            text = "fake-body"

            def json(self):
                return {"ids": [7]}

            def raise_for_status(self):
                if not response_ok:
                    raise RuntimeError("HTTP 500")

        def post(url, **kwargs):
            self.calls.append({"transport": "requests.post", "url": url, "kwargs": kwargs})
            if exc is not None:
                raise exc
            return _Resp()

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


def _sms(code="482913", language="en-us", key="attempt-sms-0001"):
    return {"channel": "sms", "phone": PHONE, "code": code, "code_length": len(code),
            "ttl_seconds": 600, "language": language, "idempotency_key": key}


def _golden_wire(name):
    return json.loads(json.dumps(json.loads((GOLDEN / f"{name}.json").read_text())["wire"]))


@pytest.mark.parametrize("name, config", [("sms_gatewayapi", GATEWAYAPI), ("sms_twilio", TWILIO)])
def test_sms_through_the_facade_is_the_recorded_request(name, config, monkeypatch):
    wire = _Wire(monkeypatch)
    with override_settings(STAPEL_NOTIFICATIONS=config):
        answer = call("notifications.deliver_code", _sms())
    assert answer == {"status": "accepted", "mode": "caller", "code": None, "code_length": 6,
                      "provider_ref": None, "reason": None}
    assert json.loads(json.dumps(wire.calls)) == _golden_wire(name)


def test_sms_retry_sends_one_sms(monkeypatch):
    wire = _Wire(monkeypatch)
    with override_settings(STAPEL_NOTIFICATIONS=GATEWAYAPI):
        first = call("notifications.deliver_code", _sms())
        cache.clear()  # even with the answer lost, the delivery claim holds
        again = call("notifications.deliver_code", _sms())
    assert first["status"] == again["status"] == "accepted"
    assert len(wire.calls) == 1


def test_sms_failures_are_known_at_once(monkeypatch):
    with override_settings(STAPEL_NOTIFICATIONS={**BRAND}):
        assert call("notifications.deliver_code", _sms(key="attempt-u"))["status"] == "unavailable"
    _Wire(monkeypatch, response_ok=False)
    with override_settings(STAPEL_NOTIFICATIONS=GATEWAYAPI):
        answer = call("notifications.deliver_code", _sms(key="attempt-f"))
    assert (answer["status"], answer["reason"]) == ("rejected", "provider_error")


def test_an_sms_timeout_is_unknown(monkeypatch):
    class Timeout(Exception):
        pass

    _Wire(monkeypatch, exc=Timeout("read timeout"))
    with override_settings(STAPEL_NOTIFICATIONS=GATEWAYAPI):
        answer = call("notifications.deliver_code", _sms(key="attempt-t"))
    assert (answer["status"], answer["reason"]) == ("unknown", "timeout")


def test_an_sms_provider_that_knows_why_it_failed_is_heard():
    with override_settings(STAPEL_NOTIFICATIONS={
        **BRAND, "SMS_PROVIDER": f"{__name__}.BrokeSMSProvider",
    }):
        answer = call("notifications.deliver_code", _sms(key="attempt-b"))
    assert (answer["status"], answer["reason"]) == ("rejected", "insufficient_funds")


class BrokeSMSProvider:
    def send(self, phone, body):
        from stapel_notifications.code_delivery import CodeDeliveryError

        raise CodeDeliveryError("rejected", "insufficient_funds")


# ── Default configuration: nothing changed ──────────────────────────────────


def test_default_config_keeps_the_four_channels_and_their_switches():
    from stapel_notifications.channels.registry import registered_channels
    from stapel_notifications.services import valid_pref_fields

    assert registered_channels() == ["email", "push", "sms", "telegram"]
    assert not any(f.startswith("flash_call") for f in valid_pref_fields())


def test_default_config_check_is_silent():
    from stapel_notifications.checks import check_flash_call_provider_shape

    assert check_flash_call_provider_shape(None) == []


def test_the_channel_appears_once_a_provider_is_chosen():
    from stapel_notifications.channels.registry import registered_channels

    with override_settings(STAPEL_NOTIFICATIONS={**BRAND, "FLASH_CALL_PROVIDER": "mock"}):
        notifications_settings.reload()
        assert registered_channels() == ["email", "flash_call", "push", "sms", "telegram"]


def test_the_bus_path_never_calls_the_facade(monkeypatch):
    """An otp_code over the bus takes the 0.32 path whatever is configured."""
    from stapel_core.bus import Event

    from stapel_notifications import code_delivery
    from stapel_notifications.intake import handle_notification_requested

    def forbidden(*a, **k):
        raise AssertionError("the bus path reached the code facade")

    monkeypatch.setattr(code_delivery, "deliver_code", forbidden)
    monkeypatch.setattr(code_delivery.PipelineSMSCodeProvider, "deliver", forbidden)
    wire = _Wire(monkeypatch)
    with override_settings(STAPEL_NOTIFICATIONS={**GATEWAYAPI, "FLASH_CALL_PROVIDER": "mock"}):
        handle_notification_requested(Event(
            event_type="notification.requested", service="auth", payload={
                "notification_type": "otp_code", "phone": PHONE, "language": "en-us",
                "variables": {"code": "482913", "expiry_minutes": 10},
            }))
    assert json.loads(json.dumps(wire.calls)) == _golden_wire("sms_gatewayapi")


# ── Boot checks ──────────────────────────────────────────────────────────────


class NoModeProvider:
    def deliver(self, request):
        raise AssertionError


class VerifyWithoutCheck:
    mode = "provider_verify"
    code_length = 4

    def deliver(self, request):
        raise AssertionError


@pytest.mark.parametrize("cls, needle", [("NoModeProvider", "declares mode"),
                                          ("VerifyWithoutCheck", "no check")])
def test_a_provider_the_facade_cannot_drive_refuses_the_boot(cls, needle):
    from stapel_notifications.checks import check_flash_call_provider_shape

    with override_settings(STAPEL_NOTIFICATIONS={**BRAND, "FLASH_CALL_PROVIDER": f"{__name__}.{cls}"}):
        notifications_settings.reload()
        (error,) = check_flash_call_provider_shape(None)
    assert error.id == "stapel_notifications.E012"
    assert needle in error.msg


def test_an_unknown_flash_call_provider_is_e003():
    from stapel_notifications.checks import check_channel_providers_resolve

    with override_settings(STAPEL_NOTIFICATIONS={**BRAND, "FLASH_CALL_PROVIDER": "nosuchprovider"}):
        notifications_settings.reload()
        errors = check_channel_providers_resolve(None)
    assert [e.id for e in errors] == ["stapel_notifications.E003"]
    assert "FLASH_CALL_PROVIDER" in errors[0].msg


# ── Secrets ──────────────────────────────────────────────────────────────────


def test_provider_secrets_come_from_the_environment_only(monkeypatch):
    from django.core.exceptions import ImproperlyConfigured

    from stapel_notifications.code_delivery import secret_from_env

    monkeypatch.delenv("FLASH_TEST_TOKEN", raising=False)
    with override_settings(FLASH_TEST_TOKEN="from-settings",
                           STAPEL_NOTIFICATIONS={"FLASH_TEST_TOKEN": "from-namespace"}):
        with pytest.raises(ImproperlyConfigured):
            secret_from_env("FLASH_TEST_TOKEN")
    monkeypatch.setenv("FLASH_TEST_TOKEN", "from-env")
    assert secret_from_env("FLASH_TEST_TOKEN") == "from-env"


# ── A notification type routed to the channel ───────────────────────────────


def test_a_type_routed_to_flash_call_journals_the_provider_ref():
    from stapel_notifications.models import NotificationLog
    from stapel_notifications.services import process_notification

    with _flash("CallerTestProvider", TYPES={
        "login_call": {"channels": ["flash_call"], "group": "auth"},
    }):
        notifications_settings.reload()
        result = process_notification("login_call", None, {"code": "4821"}, phone=PHONE)
    assert result.channels["flash_call"].status == "sent"
    row = NotificationLog.objects.get(channel="flash_call")
    assert row.data["provider_ref"] == "caller-1"
    assert scripted.CallerTestProvider.calls[0].code == "4821"
