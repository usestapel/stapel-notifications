"""The device-state report (0.35.0): permission, zone, locale, app version.

What is pinned here:

* ``POST devices/`` takes the four optional state fields, a ``denied`` report
  without a token keyed by ``device_id``, and stays byte-for-byte the same
  for a client that sends none of them;
* sending skips a device whose last report is ``denied`` and the journal row
  says so per device;
* a permanent FCM error deactivates the row, a transient one never does;
* quiet hours fall back on the most recently seen device's zone;
* a ``web`` device gets the ``webpush`` block;
* ``prune_push_devices`` removes rows not seen for ``DEVICE_STALE_DAYS``.
"""
import datetime as dt
import hashlib
import io
import json
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

import jsonschema
import pytest
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.utils import timezone

from stapel_notifications.channels import push as push_channel
from stapel_notifications.models import DevicePushToken, NotificationLog, QuietHours
from stapel_notifications.push_payload import compose
from stapel_notifications.quiet_hours import zone_for
from stapel_notifications.services import process_notification

pytestmark = pytest.mark.django_db

DEVICE = "3f2b9c4e-8a71-4d6e-9b0a-5c1e7f2d4a90"
OTHER_DEVICE = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
MOCK = {"PUSH_PROVIDER": "mock"}
CONTRACT = json.loads(
    (Path(__file__).resolve().parent.parent / "docs" / "push.json").read_text()
)


@pytest.fixture
def outbox():
    push_channel.mock_outbox.clear()
    yield push_channel.mock_outbox
    push_channel.mock_outbox.clear()


def _register(client, **body):
    return client.post("/devices/", body, format="json")


def _validate(message):
    errors = list(jsonschema.Draft202012Validator(
        CONTRACT, format_checker=jsonschema.FormatChecker(),
    ).iter_errors(message))
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors]


# ── N1: the registration contract ───────────────────────────────────────


class TestRegistration:
    def test_a_client_that_sends_nothing_new_gets_the_old_answer(self, authed_client):
        resp = _register(authed_client, token="tok-a", platform="android")
        assert resp.status_code == 201
        assert resp.json() == {
            "token": "tok-a", "platform": "android", "device_id": None, "session_bound": False,
        }
        row = DevicePushToken.objects.get(token="tok-a")
        assert (row.permission, row.timezone, row.locale, row.app_version) == (None,) * 4

    def test_state_fields_are_stored_and_listed(self, authed_client):
        resp = _register(
            authed_client, token="tok-a", platform="ios", device_id=DEVICE,
            permission="granted", timezone="Europe/Berlin", locale="de-DE",
            app_version="2.4.1 (812)",
        )
        assert resp.status_code == 201
        (item,) = authed_client.get("/devices/").json()
        assert item["permission"] == "granted"
        assert item["timezone"] == "Europe/Berlin"
        assert item["locale"] == "de-DE"
        assert item["app_version"] == "2.4.1 (812)"
        assert item["token_fingerprint"] == hashlib.sha256(b"tok-a").hexdigest()

    def test_a_field_left_out_keeps_its_stored_value(self, authed_client):
        _register(authed_client, token="tok-a", platform="ios", permission="granted",
                  timezone="Europe/Berlin")
        _register(authed_client, token="tok-a", platform="ios", permission="denied")
        row = DevicePushToken.objects.get(token="tok-a")
        assert (row.permission, row.timezone) == ("denied", "Europe/Berlin")

    def test_android_locale_spelling_is_stored_as_bcp47(self, authed_client):
        _register(authed_client, token="tok-a", platform="android", locale="ru_RU")
        assert DevicePushToken.objects.get(token="tok-a").locale == "ru-RU"

    def test_resending_the_same_report_only_moves_last_seen(self, authed_client):
        body = {"token": "tok-a", "platform": "ios", "device_id": DEVICE,
                "permission": "granted", "timezone": "Europe/Berlin"}
        _register(authed_client, **body)
        DevicePushToken.objects.update(updated_at=timezone.now() - dt.timedelta(days=3))
        before = DevicePushToken.objects.get()
        assert _register(authed_client, **body).status_code == 201
        after = DevicePushToken.objects.get()
        assert after.pk == before.pk
        assert after.created_at == before.created_at
        assert after.updated_at > before.updated_at
        assert (after.token, after.permission, after.timezone) == ("tok-a", "granted", "Europe/Berlin")


class TestTokenlessDenied:
    def test_denied_without_a_token_records_the_installation(self, authed_client, user):
        resp = _register(authed_client, platform="web", device_id=DEVICE, permission="denied")
        assert resp.status_code == 201
        assert resp.json()["token"] == ""
        row = DevicePushToken.objects.get()
        assert (row.user_id, row.token, row.permission, row.device_id) == (
            user.id, None, "denied", DEVICE)
        (item,) = authed_client.get("/devices/").json()
        assert item["token_fingerprint"] == ""
        assert item["permission"] == "denied"
        assert item["device_id"] == DEVICE

    def test_repeated_denied_reports_keep_one_row(self, authed_client):
        for _ in range(3):
            assert _register(authed_client, platform="web", device_id=DEVICE,
                             permission="denied").status_code == 201
        assert DevicePushToken.objects.count() == 1

    def test_the_first_token_after_a_grant_lands_on_the_same_row(self, authed_client):
        _register(authed_client, platform="android", device_id=DEVICE, permission="denied")
        row = DevicePushToken.objects.get()
        _register(authed_client, token="tok-a", platform="android", device_id=DEVICE,
                  permission="granted")
        after = DevicePushToken.objects.get()
        assert after.pk == row.pk
        assert (after.token, after.permission) == ("tok-a", "granted")

    def test_a_denied_report_keeps_the_token_the_row_holds(self, authed_client):
        _register(authed_client, token="tok-a", platform="ios", device_id=DEVICE,
                  permission="granted")
        _register(authed_client, platform="ios", device_id=DEVICE, permission="denied")
        row = DevicePushToken.objects.get()
        assert (row.token, row.permission) == ("tok-a", "denied")

    def test_a_denied_report_drops_another_accounts_tokenless_row_only(
        self, authed_client, other_user,
    ):
        DevicePushToken.objects.create(user_id=other_user.id, token=None, platform="ios",
                                       device_id=DEVICE, permission="denied", is_active=False)
        DevicePushToken.objects.create(user_id=other_user.id, token="tok-old",
                                       platform="ios", device_id=DEVICE)
        _register(authed_client, platform="ios", device_id=DEVICE, permission="denied")
        assert list(DevicePushToken.objects.filter(user_id=other_user.id)
                    .values_list("token", flat=True)) == ["tok-old"]

    def test_the_database_holds_one_tokenless_row_per_installation(self, user):
        DevicePushToken.objects.create(user_id=user.id, token=None, platform="web",
                                       device_id=DEVICE, permission="denied")
        with pytest.raises(IntegrityError), transaction.atomic():
            DevicePushToken.objects.create(user_id=user.id, token=None, platform="web",
                                           device_id=DEVICE, permission="denied")


class TestRefused:
    @pytest.mark.parametrize("body", [
        {"platform": "ios"},
        {"platform": "ios", "device_id": DEVICE},
        {"platform": "ios", "device_id": DEVICE, "permission": "granted"},
        {"platform": "ios", "permission": "denied"},
    ])
    def test_no_token_outside_a_denied_installation_report(self, authed_client, body):
        resp = _register(authed_client, **body)
        assert resp.status_code == 400
        assert resp.json() == {"token": ["This field is required."]}
        assert DevicePushToken.objects.count() == 0

    @pytest.mark.parametrize("field,value,needle", [
        ("permission", "provisional", "permission"),
        ("timezone", "Mars/Olympus", "invalid_timezone"),
        ("locale", "not a locale", "invalid_locale"),
        ("app_version", "x" * 65, "app_version"),
        ("timezone", "Z" * 65, "timezone"),
    ])
    def test_unknown_values_are_refused(self, authed_client, field, value, needle):
        resp = _register(authed_client, token="tok-a", platform="ios", **{field: value})
        assert resp.status_code == 400
        assert needle in resp.content.decode()
        assert DevicePushToken.objects.count() == 0


# ── N3: the send filter ─────────────────────────────────────────────────


class _CountOnlyProvider:
    """A host provider written against the count-only seam."""

    def send(self, user_id, title, body, data):
        return 2


def _send(user, **conf):
    with override_settings(STAPEL_NOTIFICATIONS={**MOCK, **conf}):
        process_notification(notification_type="new_message", user_id=str(user.id),
                             variables={})


class TestSendFilter:
    def test_a_denied_device_is_skipped_and_the_journal_says_so(self, user, outbox):
        granted = DevicePushToken.objects.create(
            user_id=user.id, token="tok-g", platform="android", permission="granted")
        denied = DevicePushToken.objects.create(
            user_id=user.id, token="tok-d", platform="ios", permission="denied")
        _send(user)
        assert [e["device"] for e in outbox] == [granted.pk]
        row = NotificationLog.objects.get(channel="push")
        assert row.device_count == 1
        assert sorted(row.device_outcomes, key=lambda o: o["device"]) == [
            {"device": granted.pk, "platform": "android", "outcome": "sent"},
            {"device": denied.pk, "platform": "ios", "outcome": "denied"},
        ]

    def test_a_tokenless_row_is_never_handed_to_the_provider(self, user, outbox):
        DevicePushToken.objects.create(user_id=user.id, token=None, platform="web",
                                       device_id=DEVICE, permission="denied")
        _send(user)
        assert outbox == []
        row = NotificationLog.objects.get(channel="push")
        assert row.device_count == 0
        assert row.device_outcomes[0]["outcome"] == "denied"

    @pytest.mark.parametrize("permission", [None, "unknown", "granted"])
    def test_anything_but_denied_is_sent_to(self, user, outbox, permission):
        DevicePushToken.objects.create(user_id=user.id, token="tok", platform="ios",
                                       permission=permission)
        _send(user)
        assert len(outbox) == 1

    def test_a_count_only_provider_keeps_working(self, user):
        path = "tests.test_push_device_state._CountOnlyProvider"
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_PROVIDER": path}):
            report = push_channel.deliver_push(str(user.id), "t", "b")
        assert (report.sent, report.outcomes) == (2, [])


# ── N4: FCM error classes ───────────────────────────────────────────────


@pytest.fixture
def fcm(monkeypatch):
    """The real ``firebase_admin.messaging`` with ``send`` replaced."""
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


def _errors():
    from firebase_admin import exceptions
    from firebase_admin import messaging

    return {
        "permanent": [
            messaging.UnregisteredError("Requested entity was not found."),
            messaging.SenderIdMismatchError("SenderId mismatch"),  # needs a success beside it
            exceptions.InvalidArgumentError(
                "The registration token is not a valid FCM registration token"),
        ],
        "transient": [
            exceptions.InvalidArgumentError("Invalid JSON payload received."),
            exceptions.UnavailableError("The service is currently unavailable."),
            exceptions.InternalError("Internal error."),
            messaging.QuotaExceededError("Quota exceeded."),
            messaging.ThirdPartyAuthError("APNs auth error"),
            exceptions.DeadlineExceededError("Timed out."),
            RuntimeError("connection reset"),
        ],
    }


class TestFcmErrors:
    def test_permanent_errors_deactivate_the_row(self, user, fcm):
        raised, _sent = fcm
        rows = []
        for i, exc in enumerate(_errors()["permanent"][::2]):
            rows.append(DevicePushToken.objects.create(
                user_id=user.id, token=f"tok-{i}", platform="android"))
            raised[f"tok-{i}"] = exc
        report = push_channel._FCMPushProvider().deliver(str(user.id), "T", "B", {})
        assert report.sent == 0
        assert [o["outcome"] for o in report.outcomes] == ["deactivated"] * len(rows)
        assert not DevicePushToken.objects.filter(is_active=True).exists()

    def test_transient_errors_never_deactivate(self, user, fcm):
        raised, _sent = fcm
        for i, exc in enumerate(_errors()["transient"]):
            DevicePushToken.objects.create(user_id=user.id, token=f"tok-{i}", platform="ios")
            raised[f"tok-{i}"] = exc
        report = push_channel._FCMPushProvider().deliver(str(user.id), "T", "B", {})
        assert {o["outcome"] for o in report.outcomes} == {"failed"}
        assert [o["error"] for o in report.outcomes] == [
            type(e).__name__ for e in _errors()["transient"]]
        assert DevicePushToken.objects.filter(is_active=False).count() == 0

    def test_one_dead_device_does_not_stop_the_others(self, user, fcm):
        raised, sent = fcm
        DevicePushToken.objects.create(user_id=user.id, token="tok-dead", platform="ios")
        DevicePushToken.objects.create(user_id=user.id, token="tok-ok", platform="android")
        raised["tok-dead"] = _errors()["permanent"][0]
        assert push_channel._FCMPushProvider().send(str(user.id), "T", "B", {}) == 1
        assert [m.token for m in sent] == ["tok-ok"]

    def test_the_fcm_sdk_retries_5xx_a_bounded_number_of_times(self):
        """VERIFY of the design: the bounded transient retry is the SDK's own."""
        from firebase_admin import _http_client

        retry = _http_client.DEFAULT_RETRY_CONFIG
        assert retry.total is not None or retry.status is not None
        assert 0 < retry.status <= 5
        assert set(retry.status_forcelist) >= {500, 503}


# ── N2: the webpush block ───────────────────────────────────────────────


def _data(**extra):
    return {"v": "1", "notification_id": str(uuid.uuid4()), "notification_type": "new_message",
            "group": "messages", "badge": "1", **extra}


class TestWebpush:
    def test_only_a_web_device_gets_the_block(self):
        data = _data(url="https://app.example/news/1")
        assert "webpush" not in compose(title="T", body="B", data=data, platform="ios")
        assert "webpush" not in compose(title="T", body="B", data=data)
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_WEB_BASE_URL": "https://app.example"}):
            web = compose(title="T", body="B", data=data, platform="web")
        assert web["webpush"] == {
            "headers": {"Urgency": "normal"},
            "fcm_options": {"link": "https://app.example/news/1"},
        }
        _validate(web)

    def test_priority_ttl_icon_badge_and_a_relative_link(self):
        conf = {"PUSH_WEB_BASE_URL": "https://app.example/", "PUSH_WEB_TTL": 3600,
                "PUSH_WEB_ICON": "https://app.example/icon-192.png",
                "PUSH_WEB_BADGE": "https://app.example/badge.png"}
        with override_settings(STAPEL_NOTIFICATIONS=conf):
            web = compose(title="T", body="B", platform="web",
                          data=_data(url="/news/1", priority="critical"))
        assert web["webpush"] == {
            "headers": {"Urgency": "high", "TTL": "3600"},
            "notification": {"icon": "https://app.example/icon-192.png",
                             "badge": "https://app.example/badge.png"},
            "fcm_options": {"link": "https://app.example/news/1"},
        }
        _validate(web)

    @pytest.mark.parametrize("url", ["/news/1", "http://app.example/x", "app://news/1",
                                     "//evil.example/x"])
    def test_no_https_link_no_fcm_options(self, url):
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_WEB_BASE_URL": ""}):
            web = compose(title="T", body="B", data=_data(url=url), platform="web")
        assert "fcm_options" not in web["webpush"]

    def test_the_mock_records_the_web_message_and_it_conforms(self, user, outbox):
        DevicePushToken.objects.create(user_id=user.id, token="tok-w", platform="web")
        DevicePushToken.objects.create(user_id=user.id, token="tok-i", platform="ios")
        with override_settings(STAPEL_NOTIFICATIONS={
            **MOCK, "PUSH_WEB_BASE_URL": "https://shop.example"}):
            process_notification(notification_type="new_message", user_id=str(user.id),
                                 variables={"chat_url": "https://shop.example/chat/42"})
        by_platform = {e["platform"]: e["message"] for e in outbox}
        assert by_platform["web"]["webpush"]["fcm_options"] == {
            "link": "https://shop.example/chat/42"}
        assert "webpush" not in by_platform["ios"]
        for message in by_platform.values():
            _validate(message)

    def test_the_fcm_message_of_a_web_device_carries_it(self, user, fcm):
        _raised, sent = fcm
        DevicePushToken.objects.create(user_id=user.id, token="tok-w", platform="web")
        DevicePushToken.objects.create(user_id=user.id, token="tok-a", platform="android")
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_WEB_ICON": "https://a.example/i.png",
                                                      "PUSH_WEB_BASE_URL": "https://a.example"}):
            push_channel._FCMPushProvider().send(
                str(user.id), "T", "B", _data(url="https://a.example/n/1"))
        by_token = {m.token: m for m in sent}
        web = by_token["tok-w"].webpush
        assert web.fcm_options.link == "https://a.example/n/1"
        assert web.notification.icon == "https://a.example/i.png"
        assert web.headers == {"Urgency": "normal"}
        assert by_token["tok-a"].webpush is None

    def test_a_web_message_encodes_for_fcm(self, user, fcm):
        """The SDK's own encoder accepts the block (it validates the link)."""
        from firebase_admin.messaging import _MessagingService

        _raised, sent = fcm
        DevicePushToken.objects.create(user_id=user.id, token="tok-w", platform="web")
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_WEB_BASE_URL": "https://a.example"}):
            push_channel._FCMPushProvider().send(
                str(user.id), "T", "B", _data(url="https://a.example/n/1", priority="important"))
        encoded = _MessagingService.encode_message(sent[0])
        assert encoded["webpush"]["fcm_options"]["link"] == "https://a.example/n/1"
        assert encoded["webpush"]["headers"]["Urgency"] == "high"


# ── N3: the device zone in the quiet-hours order ────────────────────────


class TestZoneOrder:
    def _device(self, user_id, zone, seen_days_ago, **extra):
        row = DevicePushToken.objects.create(
            user_id=user_id, token=uuid.uuid4().hex, platform="ios", timezone=zone, **extra)
        DevicePushToken.objects.filter(pk=row.pk).update(
            updated_at=timezone.now() - dt.timedelta(days=seen_days_ago))
        return row

    @pytest.mark.parametrize("resolver,saved,devices,default,expected", [
        # resolver → saved → latest device → configured default → TIME_ZONE
        ("Asia/Tokyo", "Europe/Paris", [("America/Chicago", 0)], "Europe/Lisbon", "Asia/Tokyo"),
        (None, "Europe/Paris", [("America/Chicago", 0)], "Europe/Lisbon", "Europe/Paris"),
        (None, "", [("America/Chicago", 0)], "Europe/Lisbon", "America/Chicago"),
        (None, "", [("America/Chicago", 5), ("Asia/Dubai", 1)], "", "Asia/Dubai"),
        (None, "", [("Bogus/Zone", 0), ("Asia/Dubai", 3)], "", "Asia/Dubai"),
        (None, "", [("", 0), (None, 0)], "Europe/Lisbon", "Europe/Lisbon"),
        (None, "", [], "Europe/Lisbon", "Europe/Lisbon"),
        (None, "", [], "", "UTC"),
    ])
    def test_the_order(self, resolver, saved, devices, default, expected):
        uid = uuid.uuid4()
        for zone, days in devices:
            self._device(uid, zone, days)
        conf = {"QUIET_HOURS_DEFAULT_TIMEZONE": default}
        if resolver:
            conf["TIMEZONE_RESOLVER"] = lambda user_id: resolver
        with override_settings(STAPEL_NOTIFICATIONS=conf, TIME_ZONE="UTC"):
            assert zone_for(uid, saved) == ZoneInfo(expected)

    def test_another_users_device_is_not_read(self):
        self._device(uuid.uuid4(), "Asia/Tokyo", 0)
        with override_settings(STAPEL_NOTIFICATIONS={"QUIET_HOURS_DEFAULT_TIMEZONE": "Europe/Lisbon"}):
            assert zone_for(uuid.uuid4(), "") == ZoneInfo("Europe/Lisbon")

    def test_the_device_zone_decides_the_window(self, user, outbox):
        # 22:00-07:00 with no zone saved. 23:30 UTC is 03:30 in Dubai (inside)
        # and 15:30 in Los Angeles (outside).
        night = dt.datetime(2026, 12, 21, 23, 30, tzinfo=dt.timezone.utc)
        QuietHours.objects.create(user_id=user.id, enabled=True,
                                  start=dt.time(22), end=dt.time(7), timezone="")
        from stapel_notifications.quiet_hours import release_time

        with override_settings(STAPEL_NOTIFICATIONS={"QUIET_HOURS_DEFAULT_TIMEZONE": "America/Los_Angeles",
                                                      "QUIET_HOURS_RELEASE_SPREAD": 0}):
            assert release_time(user.id, night) is None
            self._device(user.id, "Asia/Dubai", 0)
            assert release_time(user.id, night) == dt.datetime(
                2026, 12, 22, 3, 0, tzinfo=dt.timezone.utc)


# ── N5: pruning ─────────────────────────────────────────────────────────


class TestPrune:
    def _aged(self, user, token, days):
        row = DevicePushToken.objects.create(user_id=user.id, token=token, platform="ios")
        DevicePushToken.objects.filter(pk=row.pk).update(
            updated_at=timezone.now() - dt.timedelta(days=days))
        return row

    def _run(self, *args, **conf):
        out = io.StringIO()
        with override_settings(STAPEL_NOTIFICATIONS=conf):
            call_command("prune_push_devices", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_counts_and_commit_deletes_rows_past_the_default(self, user):
        self._aged(user, "tok-old", 61)
        self._aged(user, "tok-new", 59)
        assert "would delete 1" in self._run()
        assert DevicePushToken.objects.count() == 2
        assert "deleted 1" in self._run("--commit")
        assert list(DevicePushToken.objects.values_list("token", flat=True)) == ["tok-new"]

    def test_the_setting_and_the_flag(self, user):
        self._aged(user, "tok-a", 20)
        assert "deleted 0" in self._run("--commit", DEVICE_STALE_DAYS=30)
        assert "deleted 1" in self._run("--commit", DEVICE_STALE_DAYS=10)
        self._aged(user, "tok-b", 20)
        assert "deleted 1" in self._run("--commit", "--older-than-days", "10")

    def test_zero_keeps_everything(self, user):
        self._aged(user, "tok-a", 400)
        assert "nothing to do" in self._run("--commit", DEVICE_STALE_DAYS=0)
        assert DevicePushToken.objects.count() == 1

    def test_a_provider_deactivation_does_not_count_as_seen(self, user):
        row = self._aged(user, "tok-a", 61)
        DevicePushToken.objects.filter(pk=row.pk).update(is_active=False)
        assert "deleted 1" in self._run("--commit")


class TestChecks:
    @pytest.mark.parametrize("conf", [
        {"DEVICE_STALE_DAYS": -1}, {"DEVICE_STALE_DAYS": "60"},
        {"PUSH_WEB_TTL": -5}, {"PUSH_WEB_BASE_URL": "http://app.example"},
    ])
    def test_w013(self, conf):
        from stapel_notifications.checks import check_push_device_settings

        with override_settings(STAPEL_NOTIFICATIONS=conf):
            ids = {w.id for w in check_push_device_settings(None)}
        assert ids == {"stapel_notifications.W013"}

    def test_defaults_are_clean(self):
        from stapel_notifications.checks import check_push_device_settings

        assert check_push_device_settings(None) == []


def test_a_merge_keeps_one_tokenless_row_per_installation():
    from types import SimpleNamespace

    from stapel_notifications.actions import handle_user_merged

    guest, survivor = uuid.uuid4(), uuid.uuid4()
    for uid in (guest, survivor):
        DevicePushToken.objects.create(user_id=uid, token=None, platform="web",
                                       device_id=OTHER_DEVICE, permission="denied")
    handle_user_merged(SimpleNamespace(
        payload={"from_user_id": str(guest), "into_user_id": str(survivor),
                 "reason": "anonymous_promotion"},
        event_id="evt-merge"))
    assert list(DevicePushToken.objects.values_list("user_id", flat=True)) == [survivor]
