"""Follow-ups of the device-state review: each test pins one branch a mutation used to survive.

* the device locale is a language only when the host supports it, and the
  newest device speaks;
* the prune task registers from ``tasks`` alone, with or without Celery;
* a session-less registration takes no row bound to a session;
* a web link compares the port; ``deliverable()`` drops an empty token;
* the prune reports the total over all batches;
* a lone sender-mismatched device is let go, a wrong fleet credential is not.
"""
import datetime as dt
import io
import logging
import subprocess
import sys
import uuid

import pytest
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from stapel_notifications.channels import push as push_channel
from stapel_notifications.models import DevicePushToken, NotificationLog
from stapel_notifications.push_payload import web_link

pytestmark = pytest.mark.django_db

DEVICE = "3f2b9c4e-8a71-4d6e-9b0a-5c1e7f2d4a90"
S1 = "11111111-1111-4111-8111-111111111111"
RU_EN = [("ru", "Russian"), ("en", "English")]


def _device(user, token, *, locale=None, age_minutes=0, **kw):
    row = DevicePushToken.objects.create(
        user_id=user.id, token=token, platform="ios", locale=locale, **kw)
    DevicePushToken.objects.filter(pk=row.pk).update(
        updated_at=timezone.now() - dt.timedelta(minutes=age_minutes))
    return row


class TestDeviceLanguage:
    def test_an_unsupported_device_language_is_skipped(self, profiles_language, user):
        from stapel_notifications.language import SOURCE_SENDER, resolve

        profiles_language[str(user.id)] = (None, None)
        _device(user, "t", locale="zz-ZZ")
        with override_settings(LANGUAGES=RU_EN):
            choice = resolve(user.id, None)
        assert choice.source == SOURCE_SENDER
        assert choice.language != "zz"

    def test_a_supported_one_is_taken(self, profiles_language, user):
        from stapel_notifications.language import SOURCE_RECIPIENT_DEVICE, resolve

        profiles_language[str(user.id)] = (None, None)
        _device(user, "t", locale="ru-RU")
        with override_settings(LANGUAGES=RU_EN):
            choice = resolve(user.id, None)
        assert (choice.language, choice.source) == ("ru", SOURCE_RECIPIENT_DEVICE)

    def test_the_most_recent_device_wins(self, profiles_language, user):
        from stapel_notifications.language import device_language

        _device(user, "old", locale="en-US", age_minutes=120)
        _device(user, "new", locale="ru-RU", age_minutes=1)
        _device(user, "mid", locale="en-GB", age_minutes=60)
        with override_settings(LANGUAGES=RU_EN):
            assert device_language(user.id) == "ru"


class TestTaskRegistration:
    PROBE = (
        "import sys\n"
        "{block}"
        "import stapel_notifications.tasks\n"
        "{check}"
    )

    def _run(self, block, check):
        return subprocess.run(
            [sys.executable, "-I", "-c", self.PROBE.format(block=block, check=check)],
            capture_output=True, text=True,
        )

    def test_the_task_registers_without_importing_beat(self):
        pytest.importorskip("celery")
        done = self._run("", (
            "from celery import current_app\n"
            "assert 'stapel_notifications.beat' in sys.modules\n"
            "assert 'stapel_notifications.prune_push_devices' in current_app.tasks\n"
        ))
        assert done.returncode == 0, done.stderr

    def test_the_module_imports_without_celery(self):
        done = self._run("sys.modules['celery'] = None\n", (
            "from stapel_notifications.beat import prune_push_devices\n"
            "assert callable(prune_push_devices)\n"
        ))
        assert done.returncode == 0, done.stderr


class TestSessionlessTake:
    def _bound_row(self, user):
        return DevicePushToken.objects.create(
            user_id=user.id, token="tok-bound", platform="ios",
            device_id=DEVICE, session_id=S1)

    def test_mine_to_take_leaves_a_bound_row(self, user):
        from stapel_notifications.views import DeviceTokenView

        bound = self._bound_row(user)
        unbound = DevicePushToken.objects.create(
            user_id=user.id, token="tok-free", platform="ios", device_id=DEVICE)
        taken = DeviceTokenView._mine_to_take(user.id, DEVICE, None)
        assert set(taken.values_list("pk", flat=True)) == {unbound.pk}
        assert bound.pk not in taken.values_list("pk", flat=True)

    def test_a_sessionless_registration_does_not_rotate_it(self, authed_client, user):
        bound = self._bound_row(user)
        response = authed_client.post("/devices/", {
            "token": "tok-intruder", "platform": "ios", "device_id": DEVICE,
        }, format="json")
        assert response.status_code in (200, 201)
        bound.refresh_from_db()
        assert (bound.token, bound.session_id) == ("tok-bound", S1)
        assert DevicePushToken.objects.filter(token="tok-intruder").exists()

    def test_a_sessionless_denied_report_does_not_mark_it(self, authed_client, user):
        bound = self._bound_row(user)
        authed_client.post("/devices/", {
            "platform": "ios", "device_id": DEVICE, "permission": "denied",
        }, format="json")
        bound.refresh_from_db()
        assert bound.permission is None


class TestWebLinkOrigin:
    BASE = {"PUSH_WEB_BASE_URL": "https://app.example"}

    def test_a_different_port_is_a_different_origin(self):
        with override_settings(STAPEL_NOTIFICATIONS=self.BASE):
            assert web_link("https://app.example:8443/x") is None
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_WEB_BASE_URL": "https://app.example:8443"}):
            assert web_link("https://app.example/x") is None
            assert web_link("https://app.example:8443/x") == "https://app.example:8443/x"

    def test_the_default_port_is_none(self):
        with override_settings(STAPEL_NOTIFICATIONS=self.BASE):
            assert web_link("https://app.example:443/x") == "https://app.example:443/x"
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_WEB_BASE_URL": "https://app.example:443"}):
            assert web_link("https://app.example/x") == "https://app.example/x"

    def test_a_listed_origin_compares_the_port_too(self):
        conf = {**self.BASE, "PUSH_WEB_LINK_ORIGINS": ["https://other.example:8443"]}
        with override_settings(STAPEL_NOTIFICATIONS=conf):
            assert web_link("https://other.example:8443/x")
            assert web_link("https://other.example/x") is None


def test_deliverable_drops_an_empty_token(user):
    DevicePushToken.objects.create(user_id=user.id, token="", platform="ios")
    good = DevicePushToken.objects.create(user_id=user.id, token="tok", platform="ios")
    assert list(DevicePushToken.objects.deliverable()) == [good]


def test_prune_reports_the_total_over_batches(user):
    for i in range(5):
        row = DevicePushToken.objects.create(user_id=user.id, token=f"old-{i}", platform="ios")
        DevicePushToken.objects.filter(pk=row.pk).update(
            updated_at=timezone.now() - dt.timedelta(days=90))
    out = io.StringIO()
    call_command("prune_push_devices", "--commit", "--batch-size", "2", stdout=out)
    assert "deleted 5 " in out.getvalue()
    assert not DevicePushToken.objects.exists()


# ── sender-id mismatch, bounded ─────────────────────────────────────────


@pytest.fixture
def fcm(monkeypatch):
    messaging = pytest.importorskip("firebase_admin.messaging")
    refused = set()
    sent = []

    def send(message):
        if message.token in refused:
            raise messaging.SenderIdMismatchError("SenderId mismatch")
        sent.append(message.token)
        return "projects/p/messages/1"

    monkeypatch.setattr(push_channel, "_ensure_firebase", lambda: True)
    monkeypatch.setattr(messaging, "send", send)
    return refused, sent


def _push(user):
    return push_channel._FCMPushProvider().deliver(str(user.id), "T", "B", {})


def _age_run(row, hours):
    DevicePushToken.objects.filter(pk=row.pk).update(
        sender_mismatch_since=timezone.now() - dt.timedelta(hours=hours))


def _fleet_delivers():
    NotificationLog.objects.create(
        user_id=uuid.uuid4(), notification_type="t", channel="push", status="sent",
        recipient="x", device_count=1)


class TestBoundedSenderMismatch:
    def test_a_lone_foreign_token_is_deactivated_after_the_limit(self, user, fcm, caplog):
        refused, _ = fcm
        row = DevicePushToken.objects.create(user_id=user.id, token="tok-foreign", platform="ios")
        refused.add("tok-foreign")
        _fleet_delivers()
        with caplog.at_level(logging.ERROR):
            for _ in range(4):
                _push(user)
            row.refresh_from_db()
            assert row.is_active and row.sender_mismatch_count == 4
            _age_run(row, 25)
            report = _push(user)
        row.refresh_from_db()
        assert row.is_active is False
        assert [o["outcome"] for o in report.outcomes] == ["deactivated"]

    def test_the_limit_alone_is_not_enough_inside_the_window(self, user, fcm):
        refused, _ = fcm
        row = DevicePushToken.objects.create(user_id=user.id, token="tok-foreign", platform="ios")
        refused.add("tok-foreign")
        _fleet_delivers()
        for _ in range(8):
            _push(user)
        row.refresh_from_db()
        assert row.is_active and row.sender_mismatch_count == 8

    def test_the_window_alone_is_not_enough_below_the_limit(self, user, fcm):
        refused, _ = fcm
        row = DevicePushToken.objects.create(user_id=user.id, token="tok-foreign", platform="ios")
        refused.add("tok-foreign")
        _fleet_delivers()
        _push(user)
        _age_run(row, 48)
        _push(user)
        row.refresh_from_db()
        assert row.is_active and row.sender_mismatch_count == 2

    def test_a_wrong_fleet_credential_never_deactivates(self, user, fcm):
        refused, _ = fcm
        row = DevicePushToken.objects.create(user_id=user.id, token="tok-foreign", platform="ios")
        refused.add("tok-foreign")
        _push(user)
        _age_run(row, 48)
        for _ in range(6):
            _push(user)
        row.refresh_from_db()
        assert row.is_active and row.sender_mismatch_count == 7

    def test_a_delivery_resets_the_run(self, user, fcm):
        refused, _ = fcm
        row = DevicePushToken.objects.create(user_id=user.id, token="tok-a", platform="ios")
        refused.add("tok-a")
        for _ in range(3):
            _push(user)
        refused.clear()
        _push(user)
        row.refresh_from_db()
        assert (row.sender_mismatch_count, row.sender_mismatch_since) == (0, None)

    def test_limit_zero_never_deactivates(self, user, fcm):
        refused, _ = fcm
        row = DevicePushToken.objects.create(user_id=user.id, token="tok-a", platform="ios")
        refused.add("tok-a")
        _fleet_delivers()
        _push(user)
        _age_run(row, 48)
        with override_settings(STAPEL_NOTIFICATIONS={"PUSH_SENDER_MISMATCH_LIMIT": 0}):
            for _ in range(7):
                _push(user)
        row.refresh_from_db()
        assert row.is_active
