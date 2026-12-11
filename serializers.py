"""Serializers for notifications API."""
from stapel_core.django.api.serializers import StapelDataclassSerializer
from .dto import (
    DeviceListItemResponse,
    DeviceTokenRequest,
    DeviceTokenResponse,
    DeviceUnregisterRequest,
    FeedItemResponse,
    FeedReadRequest,
    FeedReadResponse,
    InboxItemResponse,
    InboxReadRequest,
    InboxUnreadCountResponse,
    NotificationCapabilities,
    PreferencesResponse,
    PreferencesUpdateRequest,
)


class DeviceTokenRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = DeviceTokenRequest


class DeviceTokenResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = DeviceTokenResponse


class DeviceListItemResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = DeviceListItemResponse


class DeviceUnregisterRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = DeviceUnregisterRequest


class FeedItemResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = FeedItemResponse


class FeedReadRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = FeedReadRequest


class FeedReadResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = FeedReadResponse


class InboxItemResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = InboxItemResponse

class InboxReadRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = InboxReadRequest

class InboxUnreadCountResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = InboxUnreadCountResponse

class PreferencesResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = PreferencesResponse

class PreferencesUpdateRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = PreferencesUpdateRequest

class NotificationCapabilitiesSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = NotificationCapabilities
