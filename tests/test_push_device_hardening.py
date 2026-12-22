"""Hardening of the device report (0.35.0 review): each test names what it pins.

* a report never reads a stored token back out, and one session cannot
  silence, re-platform or re-bind another session's device by its
  installation id — with or without a token of its own;
* a web push link opens only the configured origins;
* tokenless rows are inactive (an older process never meets them);
* "every device denied" is the person's setting, not a delivery gap;
* a wrong-project credential cannot deactivate the fleet;
* the invalid-token class reads the structured error first;
* merge, GDPR, queryset seam, closure pause, caps and the prune schedule.
"""
import datetime as dt
import logging
import types
import uuid

import pytest
from django.test import override_settings
from django.utils import timezone

from stapel_notifications.channels import push as push_channel
from stapel_notifications.models import (
    DeferredDelivery,
    DevicePushToken,
    NotificationLog,
    QuietHours,
)
from stapel_notifications.push_payload import web_link
from stapel_notifications.services import process_notification

pytestmark = pytest.mark.django_db

DEVICE = "3f2b9c4e-8a71-4d6e-9b0a-5c1e7f2d4a90"
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
PUSH_ONLY = {"t.push": {"channels": ["push"], "group": "system"}}


def _post(client, **body):
    return client.post("/devices/", body, format="json")


def _row(**kw):
    return DevicePushToken.objects.get(**kw)


@pytest.fixture
def outbox():
    push_channel.mock_outbox.clear()
    yield push_channel.mock_outbox
    push_channel.mock_outbox.clear()


# ── 1. sessions and installations ───────────────────────────────────────


class TestAnotherSessionsDevice:
    def _victim(self, client):
        assert _post(client, token="tok-victim", platform="ios", device_id=DEVICE,
                     session_id=S1, permission="granted").status_code == 201
        return _row(token="tok-victim")

    def test_a_tokenless_report_never_reads_the_stored_token_back(self, authed_client):
        self._victim(authed_client)
        resp = _post(authed_client, platform="web", device_id=DEVICE,
                     permission="denied", session_id=S2)
        assert resp.status_code == 201
        assert resp.json()["token"] == ""
        assert "tok-victim" not in resp.content.decode()

    def test_it_does_not_silence_or_rebind_the_other_sessions_row(self, authed_client):
        before = self._victim(authed_client)
        _post(authed_client, platform="web", device_id=DEVICE, permission="denied",
              session_id=S2)
        after = _row(pk=before.pk)
        assert (after.token, after.platform, after.session_id, after.permission,
                after.is_active) == ("tok-victim", "ios", S1, "granted", True)
        # The report is recorded as this session's own tokenless installation row.
        mine = _row(token__isnull=True)
        assert (mine.session_id, mine.permission, mine.is_active) == (S2, "denied", False)

    def test_a_fake_token_cannot_take_the_other_sessions_row(self, authed_client):
        before = self._victim(authed_client)
        assert _post(authed_client, token="tok-fake", platform="web", device_id=DEVICE,
                     session_id=S2).status_code == 201
        after = _row(pk=before.pk)
        assert (after.token, after.session_id, after.is_active) == ("tok-victim", S1, True)
        assert _row(token="tok-fake").session_id == S2

    def test_the_own_session_report_marks_its_row_and_keeps_token_and_platform(
        self, authed_client,
    ):
        before = self._victim(authed_client)
        resp = _post(authed_client, platform="web", device_id=DEVICE, permission="denied",
                     session_id=S1)
        assert resp.json()["token"] == ""
        after = _row(pk=before.pk)
        assert (after.token, after.platform, after.session_id, after.permission) == (
            "tok-victim", "ios", S1, "denied")
        assert DevicePushToken.objects.count() == 1

    @pytest.mark.parametrize("session", [None, S1])
    def test_rotation_in_the_same_session_or_unbound_still_works(self, authed_client, session):
        extra = {"session_id": session} if session else {}
        _post(authed_client, token="tok-1", platform="ios", device_id=DEVICE, **extra)
        _post(authed_client, token="tok-2", platform="ios", device_id=DEVICE, **extra)
        assert list(DevicePushToken.objects.values_list("token", flat=True)) == ["tok-2"]


class TestInstallationRows:
    def test_c_a_report_leaves_one_row_for_the_installation(self, authed_client, user):
        bound = DevicePushToken.objects.create(user_id=user.id, token="tok-a", platform="ios",
                                               device_id=DEVICE)
        DevicePushToken.objects.create(user_id=user.id, token=None, platform="ios",
                                       device_id=DEVICE, permission="denied", is_active=False)
        _post(authed_client, platform="ios", device_id=DEVICE, permission="denied")
        assert list(DevicePushToken.objects.values_list("pk", flat=True)) == [bound.pk]

    def test_d_session_revocation_removes_a_tokenless_row(self, authed_client, user):
        from stapel_notifications.actions import handle_user_session_ended

        _post(authed_client, platform="web", device_id=DEVICE, permission="denied",
              session_id=S1)
        assert DevicePushToken.objects.filter(token__isnull=True).count() == 1
        handle_user_session_ended(types.SimpleNamespace(
            payload={"user_id": str(user.id), "session_id": S1},
            event_id="e1", event_type="user.session_revoked"))
        assert DevicePushToken.objects.count() == 0

    def test_e_rotation_keeps_the_newest_row(self, authed_client, user):
        old = DevicePushToken.objects.create(user_id=user.id, token="tok-old", platform="ios",
                                             device_id=DEVICE)
        new = DevicePushToken.objects.create(user_id=user.id, token="tok-new", platform="ios",
                                             device_id=DEVICE)
        now = timezone.now()
        DevicePushToken.objects.filter(pk=old.pk).update(updated_at=now - dt.timedelta(days=2))
        DevicePushToken.objects.filter(pk=new.pk).update(updated_at=now - dt.timedelta(days=1))
        _post(authed_client, token="tok-3", platform="ios", device_id=DEVICE)
        assert list(DevicePushToken.objects.values_list("pk", "token")) == [(new.pk, "tok-3")]

    def test_a_token_vs_tokenless_race_heals_on_the_next_report(self, authed_client, user):
        # What two racing first reports can leave (no constraint spans a
        # NULL and a non-NULL token): the next report of either kind converges.
        DevicePushToken.objects.create(user_id=user.id, token="tok-a", platform="ios",
                                       device_id=DEVICE)
        DevicePushToken.objects.create(user_id=user.id, token=None, platform="ios",
                                       device_id=DEVICE, permission="denied", is_active=False)
        _post(authed_client, token="tok-a", platform="ios", device_id=DEVICE)
        assert DevicePushToken.objects.count() == 1


# ── 2. web push link origins ────────────────────────────────────────────


class TestWebLink:
    BASE = {"PUSH_WEB_BASE_URL": "https://app.example"}

    @pytest.mark.parametrize("url,expected", [
        ("/news/1", "https://app.example/news/1"),
        ("https://app.example/news/1", "https://app.example/news/1"),
        ("https://APP.example:443/x", "https://APP.example:443/x"),
        ("https://evil.example/x", None),
        ("https://app.example.evil.example/x", None),
        ("//evil.example/x", None),
        ("/\\evil.example/x", None),
        ("http://app.example/x", None),
        ("javascript:alert(1)", None),
    ])
    def test_only_the_configured_origin(self, url, expected):
        with override_settings(STAPEL_NOTIFICATIONS=self.BASE):
            assert web_link(url) == expected

    def test_an_allowlisted_origin(self):
        conf = {**self.BASE, "PUSH_WEB_LINK_ORIGINS": ["https://cabinet.example"]}
        with override_settings(STAPEL_NOTIFICATIONS=conf):
            assert web_link("https://cabinet.example/a") == "https://cabinet.example/a"
            assert web_link("https://other.example/a") is None

    @pytest.mark.parametrize("base", ["", "http://app.example"])
    def test_no_https_base_no_link(self, base):
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_WEB_BASE_URL": base}):
            assert web_link("/news/1") is None
            assert web_link("https://app.example/news/1") is None


# ── 3. tokenless rows are inactive ──────────────────────────────────────


class TestTokenlessInactive:
    def test_an_older_process_never_meets_one(self, authed_client):
        _post(authed_client, platform="web", device_id=DEVICE, permission="denied")
        # 0.34.x sends to filter(user_id=..., is_active=True) and slices the token.
        assert not DevicePushToken.objects.filter(is_active=True, token__isnull=True).exists()

    def test_the_planner_still_records_it_and_a_grant_activates_it(
        self, authed_client, user, outbox,
    ):
        _post(authed_client, platform="web", device_id=DEVICE, permission="denied")
        report = push_channel._MockPushProvider().deliver(str(user.id), "T", "B", {})
        assert [o["outcome"] for o in report.outcomes] == ["denied"]
        _post(authed_client, token="tok-w", platform="web", device_id=DEVICE,
              permission="granted")
        assert _row(device_id=DEVICE).is_active is True

    def test_a_tokenless_row_that_is_not_denied_is_not_sent_to(self, user, outbox):
        # A row no API path writes (an admin edit, a hand-made row): mutation A.
        DevicePushToken.objects.create(user_id=user.id, token=None, platform="web",
                                       device_id=DEVICE, permission="unknown")
        report = push_channel._MockPushProvider().deliver(str(user.id), "T", "B", {})
        assert outbox == []
        assert [o["outcome"] for o in report.outcomes] == ["no_token"]


# ── 4. every device denied ──────────────────────────────────────────────


class TestAllDenied:
    def _denied(self, user):
        return DevicePushToken.objects.create(user_id=user.id, token="tok-d", platform="ios",
                                              permission="denied")

    def test_no_undeliverable_error_and_its_own_reason(self, user, outbox, caplog):
        self._denied(user)
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_PROVIDER": "mock", "TYPES": PUSH_ONLY}):
            with caplog.at_level(logging.INFO):
                result = process_notification("t.push", str(user.id), {})
        text = caplog.text
        assert "NOTIFICATION UNDELIVERABLE" not in text
        assert "No active push tokens" not in text
        row = NotificationLog.objects.get(channel="push")
        assert (row.status, row.reason, row.device_count) == ("sent", "devices_denied", 0)
        assert result.reason("push") == "devices_denied"

    def test_no_devices_at_all_is_still_a_gap(self, user, caplog):
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_PROVIDER": "mock", "TYPES": PUSH_ONLY}):
            with caplog.at_level(logging.INFO):
                process_notification("t.push", str(user.id), {})
        assert "NOTIFICATION UNDELIVERABLE" in caplog.text

    @pytest.mark.parametrize("permission,deferred", [("denied", False), ("granted", True)])
    def test_quiet_hours_hold_only_a_push_that_can_reach_a_device(
        self, user, outbox, permission, deferred,
    ):
        DevicePushToken.objects.create(user_id=user.id, token="tok", platform="ios",
                                       permission=permission)
        now = timezone.localtime(timezone.now(), dt.timezone.utc)
        QuietHours.objects.create(
            user_id=user.id, enabled=True, timezone="UTC",
            start=(now - dt.timedelta(hours=1)).time().replace(microsecond=0),
            end=(now + dt.timedelta(hours=1)).time().replace(microsecond=0),
        )
        conf = {"PUSH_PROVIDER": "mock", "TYPES": PUSH_ONLY, "QUIET_HOURS_RELEASE_SPREAD": 0}
        with override_settings(STAPEL_NOTIFICATIONS=conf):
            process_notification("t.push", str(user.id), {})
        assert DeferredDelivery.objects.exists() is deferred


# ── 5. sender-id mismatch, 6. invalid token, class names ────────────────


@pytest.fixture
def fcm(monkeypatch):
    messaging = pytest.importorskip("firebase_admin.messaging")
    raised = {}
    sent = []

    def send(message):
        exc = raised.get(message.token)
        if exc is not None:
            raise exc
        sent.append(message)
        return "projects/p/messages/1"

    monkeypatch.setattr(push_channel, "_ensure_firebase", lambda: True)
    monkeypatch.setattr(messaging, "send", send)
    return raised, sent


class TestSenderIdMismatch:
    def test_every_device_refused_deactivates_nothing(self, user, fcm, caplog):
        from firebase_admin import messaging

        raised, _ = fcm
        for i in range(3):
            DevicePushToken.objects.create(user_id=user.id, token=f"tok-{i}", platform="ios")
            raised[f"tok-{i}"] = messaging.SenderIdMismatchError("SenderId mismatch")
        with caplog.at_level(logging.ERROR):
            report = push_channel._FCMPushProvider().deliver(str(user.id), "T", "B", {})
        assert {o["outcome"] for o in report.outcomes} == {"failed"}
        assert DevicePushToken.objects.filter(is_active=True).count() == 3
        assert caplog.text.count("PUSH SENDER ID MISMATCH") == 1

    def test_beside_a_success_it_deactivates_the_stray_token(self, user, fcm):
        from firebase_admin import messaging

        raised, _ = fcm
        DevicePushToken.objects.create(user_id=user.id, token="tok-ok", platform="ios")
        stray = DevicePushToken.objects.create(user_id=user.id, token="tok-x", platform="web")
        raised["tok-x"] = messaging.SenderIdMismatchError("SenderId mismatch")
        report = push_channel._FCMPushProvider().deliver(str(user.id), "T", "B", {})
        assert report.sent == 1
        assert _row(pk=stray.pk).is_active is False

    def test_a_renamed_class_fails_loudly(self, user, fcm, monkeypatch):
        from firebase_admin import exceptions, messaging

        from stapel_notifications.checks import check_fcm_error_classes

        raised, _ = fcm
        DevicePushToken.objects.create(user_id=user.id, token="tok-0", platform="ios")
        raised["tok-0"] = exceptions.UnavailableError("down")
        monkeypatch.delattr(messaging, "SenderIdMismatchError")
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_PROVIDER": "fcm"}):
            assert [e.id for e in check_fcm_error_classes(None)] == ["stapel_notifications.E013"]
        with pytest.raises(AttributeError):
            push_channel._FCMPushProvider().deliver(str(user.id), "T", "B", {})

    def test_the_shipped_release_has_every_class(self):
        pytest.importorskip("firebase_admin.messaging")
        from stapel_notifications.checks import check_fcm_error_classes

        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_PROVIDER": "fcm"}):
            assert check_fcm_error_classes(None) == []


class _Response:
    def __init__(self, body):
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _bad_request(field):
    return {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "Request contains an invalid argument.",
                      "details": [
                          {"@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError",
                           "errorCode": "INVALID_ARGUMENT"},
                          {"@type": "type.googleapis.com/google.rpc.BadRequest",
                           "fieldViolations": [{"field": field, "description": "Invalid"}]},
                      ]}}


class TestInvalidTokenClassification:
    """Fabricated responses in the FCM v1 documented shape; not observed live."""

    @pytest.mark.parametrize("body,message,expected", [
        (_bad_request("message.token"), "Request contains an invalid argument.", "invalid_token"),
        (_bad_request("message.webpush.fcm_options.link"), "Request contains an invalid argument.",
         "transient"),
        (ValueError("not json"), "The registration token is not a valid FCM registration token",
         "invalid_token"),
        ({"error": {"details": "garbage"}}, "Invalid JSON payload received.", "transient"),
    ])
    def test_structured_detail_first_then_text(self, body, message, expected):
        from firebase_admin import exceptions, messaging

        exc = exceptions.InvalidArgumentError(message, http_response=_Response(body))
        assert push_channel.classify_fcm_error(exc, messaging) == expected


# ── 7. merge, 8. GDPR ───────────────────────────────────────────────────


@pytest.mark.parametrize("newest", ["guest", "survivor"])
def test_f_a_merge_keeps_the_newest_row_per_installation(newest):
    from stapel_notifications.actions import handle_user_merged

    guest, survivor = uuid.uuid4(), uuid.uuid4()
    g = DevicePushToken.objects.create(user_id=guest, token="tok-g", platform="ios",
                                       device_id=DEVICE)
    s = DevicePushToken.objects.create(user_id=survivor, token=None, platform="ios",
                                       device_id=DEVICE, permission="denied", is_active=False)
    older, newer = (s, g) if newest == "guest" else (g, s)
    DevicePushToken.objects.filter(pk=older.pk).update(
        updated_at=timezone.now() - dt.timedelta(days=1))
    handle_user_merged(types.SimpleNamespace(
        payload={"from_user_id": str(guest), "into_user_id": str(survivor),
                 "reason": "anonymous_promotion"}, event_id="evt"))
    assert list(DevicePushToken.objects.values_list("pk", "user_id")) == [(newer.pk, survivor)]


def test_gdpr_export_carries_the_report_and_erasure_takes_tokenless_rows():
    from stapel_notifications.erasure import erase_account
    from stapel_notifications.gdpr import NotificationsGDPRProvider

    uid = uuid.uuid4()
    DevicePushToken.objects.create(user_id=uid, token=None, platform="web", device_id=DEVICE,
                                   permission="denied", timezone="Europe/Lisbon", locale="pt-PT",
                                   app_version="1.2", is_active=False)
    (device,) = NotificationsGDPRProvider().export(uid)["devices"]
    assert {k: device[k] for k in ("permission", "timezone", "locale", "app_version")} == {
        "permission": "denied", "timezone": "Europe/Lisbon", "locale": "pt-PT",
        "app_version": "1.2"}
    erase_account(uid)
    assert not DevicePushToken.objects.filter(user_id=uid).exists()


# ── 9. queryset seam ────────────────────────────────────────────────────


def test_the_deliverable_seam():
    uid = uuid.uuid4()
    make = DevicePushToken.objects.create
    ok = make(user_id=uid, token="a", platform="ios")
    make(user_id=uid, token="b", platform="ios", permission="denied")
    make(user_id=uid, token="c", platform="ios", is_active=False)
    make(user_id=uid, token=None, platform="web", device_id=DEVICE, permission="denied")
    granted = make(user_id=uid, token="e", platform="web", permission="granted")
    assert set(DevicePushToken.objects.filter(user_id=uid).deliverable()) == {ok, granted}


# ── 11. small hardening ─────────────────────────────────────────────────


def test_an_over_long_token_is_a_400(authed_client):
    resp = _post(authed_client, token="x" * 501, platform="ios")
    assert resp.status_code == 400
    assert "token" in resp.json()


def test_registration_does_not_revive_a_row_paused_for_account_closure(authed_client, user):
    DevicePushToken.objects.create(user_id=user.id, token="tok-p", platform="ios",
                                   is_active=False, closure_paused_at=timezone.now())
    _post(authed_client, token="tok-p", platform="ios", permission="granted")
    row = _row(token="tok-p")
    assert (row.is_active, row.permission) == (False, "granted")


def test_device_outcomes_are_capped(user):
    for i in range(push_channel.MAX_OUTCOMES + 5):
        DevicePushToken.objects.create(user_id=user.id, token=f"t{i}", platform="ios",
                                       permission="denied")
    with override_settings(STAPEL_NOTIFICATIONS={"PUSH_PROVIDER": "mock", "TYPES": PUSH_ONLY}):
        process_notification("t.push", str(user.id), {})
    outcomes = NotificationLog.objects.get(channel="push").device_outcomes
    assert len(outcomes) == push_channel.MAX_OUTCOMES + 1
    assert outcomes[-1] == {"truncated": 5}


# ── 12. locale as language fallback, prune schedule, index ──────────────


def test_the_device_locale_is_a_language_fallback(profiles_language, user):
    from stapel_notifications.language import SOURCE_RECIPIENT_DEVICE, resolve

    profiles_language[str(user.id)] = (None, None)
    DevicePushToken.objects.create(user_id=user.id, token="t", platform="ios", locale="pt-BR")
    choice = resolve(user.id, None)
    assert (choice.language, choice.source) == ("pt", SOURCE_RECIPIENT_DEVICE)
    profiles_language[str(user.id)] = (None, "de")
    assert resolve(user.id, None).language == "de"  # profiles' observation comes first


def test_the_beat_entry_and_its_check():
    from stapel_notifications.beat import PRUNE_TASK_NAME, get_push_devices_beat_schedule
    from stapel_notifications.checks import check_push_device_prune_is_scheduled

    entry = get_push_devices_beat_schedule()
    assert [e["task"] for e in entry.values()] == [PRUNE_TASK_NAME]
    other = {"x": {"task": "other.task", "schedule": 60.0}}
    with override_settings(CELERY_BEAT_SCHEDULE=other):
        assert [w.id for w in check_push_device_prune_is_scheduled(None)] == [
            "stapel_notifications.W014"]
    with override_settings(CELERY_BEAT_SCHEDULE={**other, **entry}):
        assert check_push_device_prune_is_scheduled(None) == []
    with override_settings(CELERY_BEAT_SCHEDULE=other,
                           STAPEL_NOTIFICATIONS={"DEVICE_STALE_DAYS": 0}):
        assert check_push_device_prune_is_scheduled(None) == []
    assert check_push_device_prune_is_scheduled(None) == []  # no beat in this process


def test_the_beat_callable_prunes(user):
    from stapel_notifications.beat import prune_push_devices

    row = DevicePushToken.objects.create(user_id=user.id, token="old", platform="ios")
    DevicePushToken.objects.filter(pk=row.pk).update(
        updated_at=timezone.now() - dt.timedelta(days=90))
    getattr(prune_push_devices, "run", prune_push_devices)()
    assert not DevicePushToken.objects.exists()


def test_prune_reads_an_index():
    field = DevicePushToken._meta.get_field("updated_at")
    assert field.db_index is True
