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


# ── Review regressions (each was a repro against fbf960d) ────────────────────


def test_an_inflight_sms_claim_is_unknown_not_accepted(monkeypatch):
    """Cache lost while the first send still holds the claim: nothing confirmed."""
    from stapel_notifications.models import NotificationDelivery

    wire = _Wire(monkeypatch)
    with override_settings(STAPEL_NOTIFICATIONS=GATEWAYAPI):
        assert call("notifications.deliver_code", _sms(key="attempt-race-1"))["status"] == "accepted"
        NotificationDelivery.objects.filter(event_id="attempt-race-1").update(state="claimed")
        cache.clear()
        second = call("notifications.deliver_code", _sms(key="attempt-race-1"))
    assert (second["status"], second["reason"]) == ("unknown", "in_progress")
    assert len(wire.calls) == 1


def test_a_confirmed_sms_is_accepted_after_cache_loss(monkeypatch):
    wire = _Wire(monkeypatch)
    with override_settings(STAPEL_NOTIFICATIONS=GATEWAYAPI):
        call("notifications.deliver_code", _sms(key="attempt-done-1"))
        cache.clear()
        again = call("notifications.deliver_code", _sms(key="attempt-done-1"))
    assert again["status"] == "accepted"
    assert len(wire.calls) == 1


def test_the_same_key_for_another_number_is_refused():
    with _flash("ProviderCodeTestProvider"):
        first = call("notifications.deliver_code", _req(key="attempt-same-1"))
        other = call("notifications.deliver_code", _req(key="attempt-same-1", phone="+4587654321"))
    assert first["code"] == "0427"
    assert (other["status"], other["reason"], other["code"]) == (
        "rejected", "idempotency_conflict", None)
    assert len(scripted.ProviderCodeTestProvider.calls) == 1


def test_the_same_key_for_another_code_is_refused(monkeypatch):
    wire = _Wire(monkeypatch)
    with override_settings(STAPEL_NOTIFICATIONS=GATEWAYAPI):
        call("notifications.deliver_code", _sms(key="attempt-code-1"))
        other = call("notifications.deliver_code", _sms(key="attempt-code-1", code="111111"))
    assert (other["status"], other["reason"]) == ("rejected", "idempotency_conflict")
    assert len(wire.calls) == 1


def test_an_sms_key_reused_for_another_number_is_refused_after_cache_loss(monkeypatch):
    """The claim is per recipient; the facade checks the key's other claims."""
    wire = _Wire(monkeypatch)
    with override_settings(STAPEL_NOTIFICATIONS=GATEWAYAPI):
        call("notifications.deliver_code", _sms(key="attempt-num-1"))
        cache.clear()
        other = call("notifications.deliver_code", {**_sms(key="attempt-num-1"), "phone": "+4587654321"})
    assert (other["status"], other["reason"]) == ("rejected", "idempotency_conflict")
    assert len(wire.calls) == 1


def test_the_checkpoint_never_holds_the_code_in_the_clear(monkeypatch):
    from stapel_notifications.code_delivery import _checkpoint_key

    timeouts = []
    real_set = cache.set

    def spy_set(key, value, timeout=None, *a, **k):
        timeouts.append(timeout)
        return real_set(key, value, timeout, *a, **k)

    monkeypatch.setattr(cache, "set", spy_set)
    with _flash("ProviderCodeTestProvider"):
        first = call("notifications.deliver_code", _req(key="attempt-cache-1"))
        stored = cache.get(_checkpoint_key("flash_call", "attempt-cache-1"))
        again = call("notifications.deliver_code", _req(key="attempt-cache-1"))
    assert first["code"] == "0427"
    assert "0427" not in json.dumps(stored)
    assert stored["answer"]["code"] is None and stored["sealed_code"]
    assert again == first  # a retry still gets the code back
    assert timeouts == [300]  # the code's own lifetime, not a day


NEW_SECRET = "another-secret-key-for-the-test-0123456789"


def test_a_secret_rotated_without_fallback_is_unknown_never_a_refusal():
    with _flash("ProviderCodeTestProvider"):
        call("notifications.deliver_code", _req(key="attempt-rot-1"))
        with override_settings(SECRET_KEY=NEW_SECRET):
            again = call("notifications.deliver_code", _req(key="attempt-rot-1"))
    assert (again["status"], again["reason"], again["code"]) == (
        "unknown", "checkpoint_unreadable", None)
    assert len(scripted.ProviderCodeTestProvider.calls) == 1


def test_a_secret_rotated_with_the_old_one_as_fallback_replays_the_answer():
    from django.conf import settings

    old = settings.SECRET_KEY
    with _flash("ProviderCodeTestProvider"):
        first = call("notifications.deliver_code", _req(key="attempt-rot-2"))
        with override_settings(SECRET_KEY=NEW_SECRET, SECRET_KEY_FALLBACKS=[old]):
            again = call("notifications.deliver_code", _req(key="attempt-rot-2"))
            other = call("notifications.deliver_code", _req(key="attempt-rot-2", phone="+4587654321"))
    assert again == first and again["code"] == "0427"
    assert (other["status"], other["reason"]) == ("rejected", "idempotency_conflict")
    assert len(scripted.ProviderCodeTestProvider.calls) == 1


def test_a_sealed_code_moved_to_another_key_does_not_open():
    from stapel_notifications.code_delivery import _checkpoint_key

    with _flash("ProviderCodeTestProvider"):
        call("notifications.deliver_code", _req(key="attempt-src-1"))
        call("notifications.deliver_code", _req(key="attempt-dst-1"))
        src = cache.get(_checkpoint_key("flash_call", "attempt-src-1"))
        dst = _checkpoint_key("flash_call", "attempt-dst-1")
        cache.set(dst, {**cache.get(dst), "sealed_code": src["sealed_code"]}, 300)
        again = call("notifications.deliver_code", _req(key="attempt-dst-1"))
    assert (again["status"], again["reason"], again["code"]) == (
        "unknown", "checkpoint_unreadable", None)


def test_seals_use_a_fresh_nonce():
    import base64

    from stapel_notifications.code_delivery import _seal

    a, b = (base64.urlsafe_b64decode(_seal("k", "0427")) for _ in range(2))
    assert a[:12] != b[:12]


def test_a_pending_marker_left_by_a_killed_worker_blocks_retries_for_the_ttl():
    """Documented: a hard kill (no finally) leaves the key in progress."""
    from stapel_notifications.code_delivery import _checkpoint_key, _fingerprint, _key_id, _secrets
    from stapel_notifications.code_delivery import request_from_payload

    with _flash("CallerTestProvider"):
        req = request_from_payload(_req(code="1234", key="attempt-kill-1"))
        cache.add(_checkpoint_key("flash_call", "attempt-kill-1"),
                  {"state": "pending", "key_id": _key_id(_secrets()[0]),
                   "binding": _fingerprint(req)}, 300)
        answer = call("notifications.deliver_code", _req(code="1234", key="attempt-kill-1"))
    assert (answer["status"], answer["reason"]) == ("unknown", "in_progress")
    assert scripted.CallerTestProvider.calls == []


def test_a_tampered_seal_is_unknown_not_a_code(monkeypatch):
    from stapel_notifications.code_delivery import _checkpoint_key

    with _flash("ProviderCodeTestProvider"):
        call("notifications.deliver_code", _req(key="attempt-tamper-1"))
        key = _checkpoint_key("flash_call", "attempt-tamper-1")
        stored = cache.get(key)
        cache.set(key, {**stored, "sealed_code": stored["sealed_code"][:-4] + "AAAA"}, 300)
        again = call("notifications.deliver_code", _req(key="attempt-tamper-1"))
    assert (again["status"], again["code"]) == ("unknown", None)


class InitModeProvider:
    code_length = 4

    def __init__(self):
        self.mode = "provider_code"

    def deliver(self, request):
        from stapel_notifications.code_delivery import CodeDelivery

        return CodeDelivery(status="accepted", code="1234", provider_ref="r")


def test_e012_accepts_a_mode_set_in_init():
    from stapel_notifications.checks import check_flash_call_provider_shape

    with override_settings(STAPEL_NOTIFICATIONS={**BRAND, "FLASH_CALL_PROVIDER": f"{__name__}.InitModeProvider"}):
        notifications_settings.reload()
        assert check_flash_call_provider_shape(None) == []
        answer = call("notifications.deliver_code", _req(key="attempt-init-1"))
    assert (answer["status"], answer["code"]) == ("accepted", "1234")


class BrokenInitProvider:
    mode = "caller"
    code_length = None

    def __init__(self):
        raise KeyError("boom")

    def deliver(self, request):
        raise AssertionError


def test_a_provider_that_cannot_be_built_is_unavailable_not_a_wedge():
    with override_settings(STAPEL_NOTIFICATIONS={**BRAND, "FLASH_CALL_PROVIDER": f"{__name__}.BrokenInitProvider"}):
        notifications_settings.reload()
        answer = call("notifications.deliver_code", _req(code="1234", key="attempt-wedge-1"))
    assert (answer["status"], answer["reason"]) == ("unavailable", "unconfigured")


def test_a_failure_after_the_marker_does_not_block_the_retry(monkeypatch):
    from stapel_core.comm import FunctionCallError

    from stapel_notifications import code_delivery

    def broken_journal(*a, **k):
        raise RuntimeError("database went away")

    with _flash("CallerTestProvider"):
        monkeypatch.setattr(code_delivery, "_journal", broken_journal)
        with pytest.raises(FunctionCallError):
            call("notifications.deliver_code", _req(code="1234", key="attempt-wedge-2"))
        monkeypatch.undo()
        again = call("notifications.deliver_code", _req(code="1234", key="attempt-wedge-2"))
    assert again["status"] == "accepted"
    assert len(scripted.CallerTestProvider.calls) == 2


@pytest.mark.parametrize("bad", [
    {"phone": "999"}, {"code": "12ab"}, {"code_length": 2}, {"ttl_seconds": 0},
    {"idempotency_key": "k"}, {"channel": "voice"},
])
def test_a_bad_payload_is_refused_with_schema_validation_off(bad):
    from stapel_core.comm import FunctionCallError

    from stapel_notifications.code_delivery import CodePayloadError

    payload = {**_req(code="1234", key="attempt-bad-1"), **bad}
    with override_settings(STAPEL_COMM={"VALIDATE_SCHEMAS": False}), _flash("CallerTestProvider"):
        with pytest.raises(FunctionCallError) as caught:
            call("notifications.deliver_code", payload)
    assert isinstance(caught.value.__cause__, CodePayloadError)
    assert scripted.CallerTestProvider.calls == []


def test_a_short_lived_sms_code_never_says_zero_minutes(monkeypatch):
    wire = _Wire(monkeypatch)
    with override_settings(STAPEL_NOTIFICATIONS=GATEWAYAPI):
        call("notifications.deliver_code", {**_sms(key="attempt-ttl-1"), "ttl_seconds": 59})
    message = wire.calls[0]["kwargs"]["json"]["message"]
    assert "Expires in 1 min" in message


class SloppyProvider:
    mode = "provider_code"
    code_length = 4
    answer = None

    def deliver(self, request):
        return type(self).answer


@pytest.mark.parametrize("given, expected", [
    ({"status": "rejected", "reason": "carrier_said_no"}, ("rejected", "provider_error", None, 4)),
    ({"status": "accepted", "code": "0427", "code_length": 9}, ("accepted", None, "0427", 4)),
    ({"status": "unavailable"}, ("unavailable", "provider_error", None, 4)),
])
def test_provider_answers_are_normalized(given, expected):
    from stapel_notifications.code_delivery import CodeDelivery

    SloppyProvider.answer = CodeDelivery(**given)
    with override_settings(STAPEL_NOTIFICATIONS={**BRAND, "FLASH_CALL_PROVIDER": f"{__name__}.SloppyProvider"}):
        notifications_settings.reload()
        answer = call("notifications.deliver_code", _req(key="attempt-norm-1"))
    assert (answer["status"], answer["reason"], answer["code"], answer["code_length"]) == expected


def test_the_function_timeout_check():
    from stapel_notifications.checks import check_code_function_timeout
    from stapel_notifications.code_delivery import recommended_function_timeouts

    routed = {"notifications.": "http://notifications.internal/notifications/"}
    assert recommended_function_timeouts() == {"notifications.": 20.0}
    assert check_code_function_timeout(None) == []  # in process: no wire
    # The serving side: http, but nothing routes notifications. away from it.
    with override_settings(STAPEL_COMM={"FUNCTION_TRANSPORT": "http",
                                        "FUNCTION_ROUTES": {"users.": "http://users/"}}):
        assert check_code_function_timeout(None) == []
    # nats/custom: caller and callee look alike, nothing is judged.
    with override_settings(STAPEL_COMM={"FUNCTION_TRANSPORT": "nats"}):
        assert check_code_function_timeout(None) == []
    # A caller that routes the function over HTTP with the 5 s default.
    with override_settings(STAPEL_COMM={"FUNCTION_TRANSPORT": "http", "FUNCTION_ROUTES": routed}):
        (warning,) = check_code_function_timeout(None)
        assert warning.id == "stapel_notifications.W009"
    with override_settings(STAPEL_COMM={"FUNCTION_TRANSPORT": "http", "FUNCTION_ROUTES": routed,
                                        "FUNCTION_TIMEOUTS": recommended_function_timeouts()}):
        assert check_code_function_timeout(None) == []


def test_a_bad_code_delivery_timeout_falls_back_and_warns():
    from stapel_notifications.checks import check_code_delivery_timeout_value
    from stapel_notifications.code_delivery import provider_timeout, request_from_payload

    assert check_code_delivery_timeout_value(None) == []
    for bad in ("abc", 0, -3, None, True):
        with override_settings(STAPEL_NOTIFICATIONS={**BRAND, "CODE_DELIVERY_TIMEOUT": bad}):
            notifications_settings.reload()
            assert request_from_payload(_req(code="1234")).timeout_seconds == 10.0
            assert provider_timeout() == 15.0
            (warning,) = check_code_delivery_timeout_value(None)
            assert warning.id == "stapel_notifications.W010"
    with override_settings(STAPEL_NOTIFICATIONS={**BRAND, "CODE_DELIVERY_TIMEOUT": "25"}):
        notifications_settings.reload()
        assert request_from_payload(_req(code="1234")).timeout_seconds == 25.0


def test_a_type_routed_to_flash_call_hands_the_provider_its_timeout():
    from stapel_notifications.services import process_notification

    with _flash("CallerTestProvider", CODE_DELIVERY_TIMEOUT=7, TYPES={
        "login_call": {"channels": ["flash_call"], "group": "auth"},
    }):
        notifications_settings.reload()
        process_notification("login_call", None, {"code": "4821"}, phone=PHONE)
    assert scripted.CallerTestProvider.calls[0].timeout_seconds == 7.0


def test_the_scrub_command_keeps_library_facts():
    from django.core.management import call_command

    from stapel_notifications.models import NotificationLog

    with _flash("ProviderCodeTestProvider"):
        call("notifications.deliver_code", _req(key="attempt-scrub-1"))
    NotificationLog.objects.create(
        user_id=None, notification_type="otp_code", channel="sms", status="sent",
        recipient=PHONE, data={"event_id": "e-9"})
    # A legacy row the command must still rewrite: an undeclared key.
    NotificationLog.objects.filter(channel="sms").update(data={"event_id": "e-9", "code": "482913"})
    call_command("scrub_notification_logs", "--commit", stdout=__import__("io").StringIO())
    data = NotificationLog.objects.get(channel="flash_call").data
    assert (data["mode"], data["provider_ref"]) == ("provider_code", "code-1")
    assert NotificationLog.objects.get(channel="sms").data == {"event_id": "e-9"}


# ── The journal: library facts vs caller data ────────────────────────────────


def test_a_caller_declared_provider_ref_stays_sieved():
    """Declared telemetry named like a library fact gets no exemption."""
    from stapel_notifications.services import process_notification
    from stapel_notifications.models import NotificationLog
    from stapel_notifications.telemetry import REDACTED

    secretish = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"
    with override_settings(STAPEL_NOTIFICATIONS={
        **BRAND, "SMS_PROVIDER": "mock", "TELEMETRY": {"otp_code": ["provider_ref", "mode"]},
    }):
        notifications_settings.reload()
        process_notification("otp_code", None, {"code": "482913", "expiry_minutes": 10,
                                                 "provider_ref": secretish, "mode": "x"}, phone=PHONE)
    row = NotificationLog.objects.get(channel="sms")
    assert row.data["provider_ref"] == REDACTED
    assert row.data["mode"] == "x"


def test_a_host_written_provider_ref_is_filtered_and_library_facts_survive_a_resave():
    from stapel_notifications.models import NotificationLog

    row = NotificationLog.objects.create(
        user_id=None, notification_type="otp_code", channel="flash_call", status="sent",
        recipient=PHONE, data={"provider_ref": "smuggled", "event_id": "e-1"},
    )
    assert "provider_ref" not in row.data
    row = NotificationLog.objects.create(
        user_id=None, notification_type="otp_code", channel="flash_call", status="sent",
        recipient=PHONE, data={"event_id": "e-2"},
        library_facts={"provider_ref": "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6", "mode": "caller"},
    )
    reloaded = NotificationLog.objects.get(pk=row.pk)
    reloaded.status = "failed"
    reloaded.save()
    data = NotificationLog.objects.get(pk=row.pk).data
    assert data["provider_ref"] == "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"
    assert data["mode"] == "caller"


# ── Round-3 review regressions ───────────────────────────────────────────────


def _flash_row(**facts):
    from stapel_notifications.models import NotificationLog

    return NotificationLog.objects.create(
        user_id=None, notification_type="otp_code", channel="flash_call", status="sent",
        recipient=PHONE, data={"event_id": "e-fc"},
        library_facts=facts or {"mode": "caller", "provider_ref": "ref-1"})


def test_rows_load_under_every_fetch_mode():
    """Django 6.1 hands from_db a fetch_mode keyword (earlier versions have
    no fetch modes, and the override's ``**kwargs`` is simply unused)."""
    from django.db import models

    FETCH_PEERS = getattr(models, "FETCH_PEERS", None)
    if FETCH_PEERS is None:
        pytest.skip("fetch modes arrived in Django 6.1")

    from stapel_notifications.models import NotificationLog

    import warnings

    row = _flash_row()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        loaded = NotificationLog.objects.fetch_mode(FETCH_PEERS).get(pk=row.pk)
    # An override without the keyword is deprecated: Django then drops the
    # fetch mode for this model and says so.
    assert not [w for w in caught if "fetch_mode" in str(w.message)]
    assert loaded.library_facts == {"mode": "caller", "provider_ref": "ref-1"}


def test_the_scrub_command_strips_fact_named_keys_from_other_channels():
    from django.core.management import call_command

    from stapel_notifications.models import NotificationLog

    row = NotificationLog.objects.create(
        user_id=None, notification_type="otp_code", channel="sms", status="sent",
        recipient=PHONE, data={"event_id": "e-1"})
    NotificationLog.objects.filter(pk=row.pk).update(data={
        "event_id": "e-1", "provider_ref": "https://x.example/login?token=abcdef0123456789abcdef",
        "mode": "482913"})
    call_command("scrub_notification_logs", "--commit", stdout=__import__("io").StringIO())
    assert NotificationLog.objects.get(pk=row.pk).data == {"event_id": "e-1"}


def test_a_row_loaded_with_channel_deferred_keeps_its_facts_on_save():
    from stapel_notifications.models import NotificationLog

    row = _flash_row()
    loaded = NotificationLog.objects.only("id", "data", "notification_type").get(pk=row.pk)
    loaded.save(update_fields=["data"])
    data = NotificationLog.objects.get(pk=row.pk).data
    assert (data["mode"], data["provider_ref"]) == ("caller", "ref-1")
    # Data deferred instead: the facts still come from the stored row.
    loaded = NotificationLog.objects.defer("data").get(pk=row.pk)
    loaded.status = "failed"
    loaded.save()
    assert NotificationLog.objects.get(pk=row.pk).data["provider_ref"] == "ref-1"


def test_a_deferred_load_of_another_channel_keeps_no_facts():
    from stapel_notifications.models import NotificationLog

    row = NotificationLog.objects.create(
        user_id=None, notification_type="otp_code", channel="sms", status="sent",
        recipient=PHONE, data={"event_id": "e-3"})
    NotificationLog.objects.filter(pk=row.pk).update(
        data={"event_id": "e-3", "provider_ref": "smuggled"})
    loaded = NotificationLog.objects.only("id", "data", "notification_type").get(pk=row.pk)
    loaded.save(update_fields=["data"])
    assert NotificationLog.objects.get(pk=row.pk).data == {"event_id": "e-3"}


def test_an_in_place_edit_of_data_cannot_forge_a_fact():
    from stapel_notifications.models import NotificationLog

    row = _flash_row()
    loaded = NotificationLog.objects.get(pk=row.pk)
    loaded.data["provider_ref"] = "forged"
    loaded.save()
    assert NotificationLog.objects.get(pk=row.pk).data["provider_ref"] == "ref-1"


def test_a_key_evicted_between_add_and_get_is_in_progress(monkeypatch):
    from stapel_notifications import code_delivery

    monkeypatch.setattr(cache, "add", lambda *a, **k: False)
    answer = code_delivery.deliver_code(code_delivery.request_from_payload(
        {**_sms(key="attempt-evict-1")}))
    assert (answer["status"], answer["reason"]) == ("unknown", "in_progress")


def test_w009_covers_check_code_too():
    from stapel_notifications.checks import check_code_function_timeout

    with override_settings(STAPEL_COMM={
        "FUNCTION_TRANSPORT": "http",
        "FUNCTION_ROUTES": {"notifications.check_code": "http://n/"},
        "FUNCTION_TIMEOUTS": {"notifications.deliver_code": 20},
    }):
        (warning,) = check_code_function_timeout(None)
    assert "notifications.check_code" in warning.msg
    assert "deliver_code" not in warning.msg


# ── Erasure by address ───────────────────────────────────────────────────────


def test_erasure_anonymises_account_less_rows_addressed_to_the_contact():
    import uuid

    from stapel_notifications.erasure import erase_account
    from stapel_notifications.models import NotificationLog, UserContact

    uid = uuid.uuid4()
    UserContact.objects.create(user_id=uid, phone="+45 12 34 56 78")
    with _flash("ProviderCodeTestProvider"):
        call("notifications.deliver_code", _req(key="attempt-erase-1"))
    stranger = NotificationLog.objects.create(
        user_id=None, notification_type="otp_code", channel="sms", status="sent",
        recipient="+4587654321", data={"event_id": "e-x"})
    counts = erase_account(uid)
    row = NotificationLog.objects.get(channel="flash_call")
    assert (row.recipient, row.user_id) == ("", None)
    assert "provider_ref" not in row.data and row.data["mode"] == "provider_code"
    assert NotificationLog.objects.get(pk=stranger.pk).recipient == "+4587654321"
    assert counts["log_rows_anonymized"] == 1


def test_erasure_takes_further_contacts_from_the_caller(monkeypatch):
    import uuid

    from stapel_notifications.erasure import erase_account
    from stapel_notifications.models import NotificationDelivery, NotificationLog

    wire = _Wire(monkeypatch)
    with override_settings(STAPEL_NOTIFICATIONS=GATEWAYAPI):
        call("notifications.deliver_code", _sms(key="attempt-erase-2"))
    assert wire.calls and NotificationDelivery.objects.filter(recipient=PHONE).exists()
    counts = erase_account(uuid.uuid4(), contacts=["+45 1234 5678", "nobody@shop.example"])
    row = NotificationLog.objects.get(channel="sms")
    assert (row.recipient, row.body) == ("", "")
    assert not NotificationDelivery.objects.filter(recipient=PHONE).exists()
    assert counts["log_rows_anonymized"] == 1
    assert erase_account(uuid.uuid4(), contacts=[PHONE])["log_rows_anonymized"] == 0


# ── Round-4 review regressions ───────────────────────────────────────────────


def _log(**kw):
    from stapel_notifications.models import NotificationLog

    base = dict(user_id=None, notification_type="otp_code", channel="sms", status="sent",
                recipient=PHONE, data={"event_id": "e"})
    base.update(kw)
    return NotificationLog.objects.create(**base)


def test_an_account_flash_call_loses_its_provider_ref_on_erasure():
    """End to end: a type routed to flash_call, sent to an account, erased."""
    import uuid

    from stapel_notifications.erasure import erase_account
    from stapel_notifications.models import NotificationLog
    from stapel_notifications.services import process_notification

    uid = uuid.uuid4()
    with _flash("CallerTestProvider", TYPES={
        "login_call": {"channels": ["flash_call"], "group": "auth"},
    }):
        notifications_settings.reload()
        process_notification("login_call", str(uid), {"code": "4821"}, phone=PHONE)
    row = NotificationLog.objects.get(channel="flash_call")
    assert row.user_id is not None and row.data["provider_ref"] == "caller-1"
    erase_account(uid)
    row = NotificationLog.objects.get(pk=row.pk)
    assert (row.user_id, row.recipient) == (None, "")
    assert "provider_ref" not in row.data


def test_a_chat_id_never_erases_an_sms_to_the_same_digits():
    import uuid

    from stapel_notifications.erasure import erase_account
    from stapel_notifications.models import NotificationDelivery, NotificationLog, UserContact

    uid = uuid.uuid4()
    UserContact.objects.create(user_id=uid, telegram_chat_id="6505551234")
    sms = _log(recipient="6505551234")
    chat = _log(channel="telegram", recipient="6505551234")
    NotificationDelivery.objects.create(event_id="ev-sms", channel="sms", recipient="6505551234",
                                        template_version="otp_code", state="delivered")
    NotificationDelivery.objects.create(event_id="ev-tg", channel="telegram", recipient="6505551234",
                                        template_version="otp_code", state="delivered")
    erase_account(uid)
    assert NotificationLog.objects.get(pk=sms.pk).recipient == "6505551234"
    assert NotificationLog.objects.get(pk=chat.pk).recipient == ""
    assert NotificationDelivery.objects.filter(event_id="ev-sms").exists()
    assert not NotificationDelivery.objects.filter(event_id="ev-tg").exists()


def test_a_shared_number_leaves_the_other_accounts_rows_alone():
    import uuid

    from stapel_notifications.erasure import erase_account
    from stapel_notifications.models import NotificationLog, UserContact

    a, b = uuid.uuid4(), uuid.uuid4()
    UserContact.objects.create(user_id=a, phone=PHONE)
    UserContact.objects.create(user_id=b, phone=PHONE)
    theirs = _log(user_id=b)
    nobodys = _log()
    erase_account(a)
    assert NotificationLog.objects.get(pk=theirs.pk).recipient == PHONE
    assert NotificationLog.objects.get(pk=nobodys.pk).recipient == ""


@pytest.mark.parametrize("junk", ["()", "-", " . ", "unknown", ""])
def test_junk_contacts_touch_no_blank_or_placeholder_row(junk):
    import uuid

    from stapel_notifications.erasure import erase_account
    from stapel_notifications.models import NotificationDelivery, NotificationLog

    blank = _log(recipient="", body="kept")
    placeholder = _log(recipient="unknown", body="kept")
    NotificationDelivery.objects.create(event_id="ev-blank", channel="sms", recipient="",
                                        template_version="otp_code", state="delivered")
    counts = erase_account(uuid.uuid4(), contacts=[junk])
    assert counts["log_rows_anonymized"] == 0 and counts["delivery_claims"] == 0
    assert NotificationLog.objects.get(pk=blank.pk).body == "kept"
    assert NotificationLog.objects.get(pk=placeholder.pk).recipient == "unknown"
    assert NotificationDelivery.objects.filter(event_id="ev-blank").exists()


def test_an_email_contact_matches_its_lower_case_spelling():
    import uuid

    from stapel_notifications.erasure import erase_account
    from stapel_notifications.models import NotificationLog, UserContact

    uid = uuid.uuid4()
    UserContact.objects.create(user_id=uid, email="Bob@Shop.example")
    row = _log(channel="email", recipient="bob@shop.example")
    sms = _log(recipient="bob@shop.example")
    erase_account(uid)
    assert NotificationLog.objects.get(pk=row.pk).recipient == ""
    assert NotificationLog.objects.get(pk=sms.pk).recipient == "bob@shop.example"


def test_refresh_after_an_erasure_does_not_resurrect_the_provider_ref():
    import uuid

    from stapel_notifications.erasure import erase_account
    from stapel_notifications.models import NotificationLog

    uid = uuid.uuid4()
    row = _log(user_id=uid, channel="flash_call",
               library_facts={"mode": "caller", "provider_ref": "ref-U"})
    loaded = NotificationLog.objects.get(pk=row.pk)
    assert loaded.library_facts["provider_ref"] == "ref-U"
    erase_account(uid)
    loaded.refresh_from_db()
    loaded.status = "failed"
    loaded.save()
    data = NotificationLog.objects.get(pk=row.pk).data
    assert "provider_ref" not in data and data["mode"] == "caller"


def test_facts_never_cost_a_query_on_another_channel():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from stapel_notifications.models import NotificationLog

    for _ in range(3):
        _log()
    with CaptureQueriesContext(connection) as queries:
        facts = [r.library_facts for r in NotificationLog.objects.defer("data")]
    assert facts == [{}, {}, {}]
    assert len(queries.captured_queries) == 1


def test_library_facts_are_kept_only_on_flash_call_rows():
    row = _log(channel="sms", library_facts={"provider_ref": "ref-S"})
    assert "provider_ref" not in row.data
