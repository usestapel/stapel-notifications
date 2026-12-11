"""stapel-notifications capabilities.json emitter — thin shim over stapel_tools.capabilities.

The axis rules are module-level so ``tests/test_contract.py`` imports them
instead of keeping a second copy.
"""
from pathlib import Path

from stapel_tools.capabilities import axis_group_rules, run_capabilities_cli

# The route axes (which blocks of the HTTP surface are mounted).
from stapel_notifications.conf import SURFACE_AXES

#: The channel-backend selectors (provider choice per channel). Credentials,
#: branding, template variables and LANGUAGES are tuning; TYPES /
#: EMAIL_TEMPLATES are merge-registry extension points (curated in
#: docs/capabilities.meta.json), not axes.
PROVIDER_AXES = ("EMAIL_PROVIDER", "SMS_PROVIDER", "PUSH_PROVIDER", "TELEGRAM_PROVIDER",
                 "FLASH_CALL_PROVIDER")


def IS_AXIS(key):  # noqa: N802 - a rule, exported under the name it is used by
    return key in PROVIDER_AXES or key in SURFACE_AXES


#: Axis -> capability group.
AXIS_GROUP = axis_group_rules(
    exact={
        "NOTIFICATIONS_PUSH_DEVICES": "notifications.devices",
        "NOTIFICATIONS_FEED": "notifications.feed",
        "NOTIFICATIONS_INBOX": "notifications.inbox",
        "NOTIFICATIONS_PREFERENCES": "notifications.preferences",
    },
    suffix={"_PROVIDER": "notifications.providers"},
)


def main(argv=None):
    from stapel_notifications._codegen import _configure

    _configure()
    from stapel_notifications.conf import DEFAULTS
    from stapel_notifications.urls import GATE_REGISTRY

    return run_capabilities_cli(
        argv,
        repo=Path(__file__).resolve().parent,
        canonical_prefix="/notifications/api/v1",
        defaults=DEFAULTS,
        registry=GATE_REGISTRY,
        is_axis=IS_AXIS,
        axis_group=AXIS_GROUP,
        prog="stapel-notifications-capabilities",
    )


if __name__ == "__main__":
    raise SystemExit(main())
