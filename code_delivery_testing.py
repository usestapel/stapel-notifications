"""Scripted code providers, one per mode, for tests here and in callers.

Point ``FLASH_CALL_PROVIDER`` at one of them::

    STAPEL_NOTIFICATIONS = {
        "FLASH_CALL_PROVIDER":
            "stapel_notifications.code_delivery_testing.ProviderCodeTestProvider",
    }

State is class-level (the facade instantiates a provider per call); call
``reset_test_providers()`` between tests. Nothing here talks to a network.
"""
from __future__ import annotations

from typing import Optional

from .code_delivery import (
    ACCEPTED,
    CHECK_EXPIRED,
    CHECK_MISMATCH,
    CHECK_OK,
    MODE_CALLER,
    MODE_PROVIDER_CODE,
    MODE_PROVIDER_VERIFY,
    CodeDelivery,
    CodeDeliveryError,
)


class _Scripted:
    mode = MODE_CALLER
    code_length: Optional[int] = None

    #: Every request handed to ``deliver``, oldest first.
    calls: list = []
    #: Every ``report_outcome`` call as ``(provider_ref, verified)``.
    outcomes: list = []
    #: When set, ``deliver`` raises it instead of answering.
    fail_with: Optional[BaseException] = None

    @classmethod
    def reset(cls):
        cls.calls = []
        cls.outcomes = []
        cls.fail_with = None

    def _record(self, request):
        type(self).calls.append(request)
        if type(self).fail_with is not None:
            raise type(self).fail_with

    def report_outcome(self, provider_ref, verified):
        type(self).outcomes.append((provider_ref, verified))


class CallerTestProvider(_Scripted):
    """``caller`` mode: delivers the code it was given."""

    mode = MODE_CALLER

    def deliver(self, request):
        self._record(request)
        return CodeDelivery(status=ACCEPTED, code_length=len(request.code),
                            provider_ref=f"caller-{len(type(self).calls)}")


class ProviderCodeTestProvider(_Scripted):
    """``provider_code`` mode: picks the next code from ``codes`` (cycling).

    The default codes start with a zero on purpose: a provider's code is a
    string, and a caller that stores it as a number loses the digit.
    """

    mode = MODE_PROVIDER_CODE
    code_length = 4
    codes = ("0427", "9310")

    def deliver(self, request):
        self._record(request)
        codes = type(self).codes
        code = codes[(len(type(self).calls) - 1) % len(codes)]
        return CodeDelivery(status=ACCEPTED, code=code, code_length=len(code),
                            provider_ref=f"code-{len(type(self).calls)}")


class ProviderVerifyTestProvider(_Scripted):
    """``provider_verify`` mode: keeps the code and compares it on ``check``."""

    mode = MODE_PROVIDER_VERIFY
    code_length = 4
    code = "5081"
    #: provider_ref -> code still checkable.
    issued: dict = {}

    @classmethod
    def reset(cls):
        super().reset()
        cls.issued = {}

    @classmethod
    def expire(cls, provider_ref):
        cls.issued.pop(provider_ref, None)

    def deliver(self, request):
        self._record(request)
        ref = f"verify-{len(type(self).calls)}"
        type(self).issued[ref] = type(self).code
        return CodeDelivery(status=ACCEPTED, code_length=len(type(self).code), provider_ref=ref)

    def check(self, provider_ref, code, timeout_seconds=10.0):
        issued = type(self).issued
        if provider_ref not in issued:
            return CHECK_EXPIRED
        if issued[provider_ref] != code:
            return CHECK_MISMATCH
        del issued[provider_ref]
        return CHECK_OK


class FailingTestProvider(_Scripted):
    """Raises ``CodeDeliveryError(status, reason)`` from ``failure``."""

    mode = MODE_CALLER
    failure = ("rejected", "insufficient_funds")

    def deliver(self, request):
        self._record(request)
        raise CodeDeliveryError(*type(self).failure)


def reset_test_providers():
    for cls in (CallerTestProvider, ProviderCodeTestProvider,
                ProviderVerifyTestProvider, FailingTestProvider):
        cls.reset()


__all__ = [
    "CallerTestProvider",
    "ProviderCodeTestProvider",
    "ProviderVerifyTestProvider",
    "FailingTestProvider",
    "reset_test_providers",
]
