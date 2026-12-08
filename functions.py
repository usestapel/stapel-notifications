"""The code facade as comm functions (``code_delivery.py`` holds the logic).

In a monolith ``stapel_core.comm.call`` runs these in process; in a split
deployment the caller routes ``notifications.`` to this service, which mounts
``stapel_core.comm.http.get_function_urls()``. Registered on import from
``apps.ready``; inert until something calls them.
"""
import json
from pathlib import Path

from stapel_core.comm import function

from . import code_delivery

_SCHEMAS = Path(__file__).resolve().parent / "schemas" / "functions"


def _schema(name: str) -> dict:
    return json.loads((_SCHEMAS / f"{name}.json").read_text())


@function("notifications.deliver_code", schema=_schema("notifications.deliver_code"))
def deliver_code(payload: dict) -> dict:
    return code_delivery.deliver_code(code_delivery.request_from_payload(payload))


@function("notifications.check_code", schema=_schema("notifications.check_code"))
def check_code(payload: dict) -> dict:
    from .conf import notifications_settings

    return code_delivery.check_code(
        payload["channel"], payload["provider_ref"], payload["code"],
        timeout_seconds=float(notifications_settings.CODE_DELIVERY_TIMEOUT),
    )


@function("notifications.report_code_outcome", schema=_schema("notifications.report_code_outcome"))
def report_code_outcome(payload: dict) -> None:
    return code_delivery.report_code_outcome(
        payload["channel"], payload["provider_ref"], payload["verified"]
    )
