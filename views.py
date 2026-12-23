"""Views for stapel-notifications service.

Guest (anonymous session) stance
--------------------------------
With ``AUTH_ANONYMOUS`` on, a guest session is ``is_authenticated``, so a bare
``IsAuthenticated`` says nothing about whether guests belong on a view
(``stapel_core.adoption`` E001/W002). Every view here answers, along this
line:

    **a guest may read its own notification feed — which is empty — and may
    not touch the device-token registry.**

The registry is the sharp half. A device token identifies one *physical
device* and is a bearer value, so ``DeviceTokenView`` never moves a token
that is live for another account (409): the hand-over path is the previous
account's own unregister. A guest session is kept off both register and
unregister for the same reason — an anonymous session has no durable
identity worth notifying, and must not hold a device's routing.

The feed is the opposite case. It reads ``NotificationLog`` filtered by
``request.user.id``, so a guest's answer is an empty page — which is the
truth, and cheaper for a caller (a bell that renders for every session) than
a 403 it would have to special-case.
"""

import logging

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import ErrorDetail, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.views import APIView
from stapel_core.django.api.errors import (
    StapelErrorResponse,
    StapelErrorSerializer,
    StapelResponse,
)
from stapel_core.django.api.errors import ERR_403_FORBIDDEN, ERR_409_CONFLICT
from stapel_core.django.openapi.contract import raises
from stapel_core.django.api.pagination import CreatedAtAnchorPagination
from stapel_core.django.api.permissions import (
    ANONYMOUS_ALLOWED,
    IsNotAnonymousUser,
    IsServiceRequest,
    IsStaffUser,
)

from .openapi import PAGE_DIRECTION_REF
from .presenters import get_inbox_presenter, get_preferences_presenter
from .dto import (
    DeviceListItemResponse,
    DeviceTokenResponse,
    FeedItemResponse,
    FeedReadResponse,
)
from .device_binding import normalize_locale, resolve_session, valid_device_id
from .errors import (
    ERR_400_CATEGORY_MANDATORY,
    ERR_400_INVALID_QUIET_HOURS,
    ERR_400_INVALID_QUIET_HOURS_MODE,
    ERR_400_INVALID_TIMEZONE,
    ERR_400_UNKNOWN_CATEGORY,
    ERR_400_UNKNOWN_CATEGORY_CHANNEL,
    ERR_400_DEVICE_TARGET_REQUIRED,
    ERR_400_INVALID_DEVICE_ID,
    ERR_400_INVALID_LOCALE,
    ERR_400_INVALID_PLATFORM,
    ERR_400_READ_TARGET_REQUIRED,
    ERR_400_TOO_MANY_IDS,
    ERR_404_DEVICE_NOT_FOUND,
    ERR_404_TOKEN_NOT_FOUND,
)
from .models import DevicePushToken
from .quiet_hours import (
    DEFAULT_END,
    DEFAULT_START,
    USER_MODES,
    choice_types,
    valid_timezone,
)
from . import feed as feed_rows
from .realtime import broadcast_feed_read
from .telemetry import client_data
from .serializers import (
    DeviceListItemResponseSerializer,
    DeviceTokenRequestSerializer,
    DeviceTokenResponseSerializer,
    DeviceUnregisterRequestSerializer,
    FeedItemResponseSerializer,
    FeedReadRequestSerializer,
    FeedReadResponseSerializer,
    InboxItemResponseSerializer,
    InboxReadRequestSerializer,
    InboxUnreadCountResponseSerializer,
    NotificationCapabilitiesSerializer,
    PreferencesResponseSerializer,
    PreferencesUpdateRequestSerializer,
)
from .translation_keys import NOTIFICATION_KEYS

logger = logging.getLogger(__name__)

VALID_PLATFORMS = {"ios", "android", "web"}


class SerializerSeamMixin:
    """Overridable serializer seam for every notifications APIView.

    Host projects can swap the request/response serializer of any view by
    subclassing and setting ``request_serializer_class`` /
    ``response_serializer_class`` (or overriding the getters for
    per-request decisions) — no need to rewrite the HTTP method bodies.
    """

    request_serializer_class = None
    response_serializer_class = None

    def get_request_serializer_class(self):
        return self.request_serializer_class

    def get_response_serializer_class(self):
        return self.response_serializer_class


def _device_dto(device: DevicePushToken) -> DeviceListItemResponse:
    """One row of the device list. The raw token never leaves this service.

    ``last_seen`` is the row's ``updated_at``: the last time this token was
    registered. Clients re-register on launch (FCM rotates tokens), so it
    reads as "when this device last announced itself" — not "when we last
    pushed to it", which this table does not record.
    """
    return DeviceListItemResponse(
        id=device.pk,
        token_fingerprint=device.token_fingerprint or "",
        platform=device.platform,
        is_active=device.is_active,
        created_at=device.created_at.isoformat(),
        last_seen=device.updated_at.isoformat(),
        device_id=device.device_id,
        session_bound=bool(device.session_id),
        permission=device.permission,
        timezone=device.timezone,
        locale=device.locale,
        app_version=device.app_version,
    )


@extend_schema(tags=["Devices"])
@raises(ERR_403_FORBIDDEN)  # a guest session (IsNotAnonymousUser)
class DeviceTokenView(SerializerSeamMixin, APIView):
    """List the caller's push devices, or register one."""

    # A token is a physical device. A guest session must not be able to
    # hold a device's notification routing — see the module header.
    permission_classes = [IsNotAnonymousUser]
    request_serializer_class = DeviceTokenRequestSerializer
    response_serializer_class = DeviceTokenResponseSerializer
    #: Own seam for GET: the list item is a different DTO from the register
    #: response, so one ``response_serializer_class`` cannot serve both.
    list_serializer_class = DeviceListItemResponseSerializer

    def get_list_serializer_class(self):
        return self.list_serializer_class

    @extend_schema(
        operation_id="list_device_tokens",
        summary="List registered push devices",
        description=(
            "The caller's own push devices, most recently registered first. "
            "The raw token is never returned: a client identifies its own "
            "device by hashing the token it holds (SHA-256, hex) and matching "
            "`token_fingerprint`. Rows with `is_active: false` are still "
            "registered but the push provider has rejected the token, so "
            "nothing is delivered to them."
        ),
        responses={
            200: DeviceListItemResponseSerializer(many=True),
            403: StapelErrorSerializer,
        },
    )
    def get(self, request):  # noqa: R007
        # Inactive rows are included on purpose. A toggle that reads this
        # endpoint must be able to say "registered, but the provider dropped
        # the token" — hiding those rows would make the switch render ON for
        # a device that receives nothing, which is the same lie as rendering
        # OFF for one that does.
        devices = DevicePushToken.objects.filter(
            user_id=request.user.id,
        ).order_by("-updated_at", "-id")

        response_cls = self.get_list_serializer_class()
        return StapelResponse(
            response_cls([_device_dto(d) for d in devices], many=True)
        )

    @extend_schema(
        operation_id="register_device_token",
        summary="Register push token",
        description=(
            "Register this installation's push token, or refresh it. Call it "
            "after every sign-in and on every token refresh. The row is bound "
            "to the caller's session, which is deleted with it when the "
            "session is revoked or expires: the session the access token "
            "names (`sid`), or — only for a token that names none — "
            "`session_id`. With `device_id` the row is also bound to the "
            "installation: a new token from the "
            "same installation replaces the old one in the same row, and the "
            "installation's rows under other accounts are removed. A token "
            "still live for another account answers 409 unless that row "
            "carries the same `device_id` (the same installation switching "
            "accounts), in which case it is handed over."
        ),
        request=DeviceTokenRequestSerializer,
        responses={
            201: DeviceTokenResponseSerializer,
            400: StapelErrorSerializer,
            403: StapelErrorSerializer,
            409: StapelErrorSerializer,
        },
    )
    def post(self, request):  # noqa: R007
        serializer = self.get_request_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)

        # validated_data is a DeviceTokenRequest dataclass instance
        data = serializer.validated_data
        token = data.token or None
        platform = data.platform
        device_id = data.device_id or None
        permission = data.permission

        if platform not in VALID_PLATFORMS:
            return StapelErrorResponse(400, ERR_400_INVALID_PLATFORM)
        if not valid_device_id(device_id):
            return StapelErrorResponse(400, ERR_400_INVALID_DEVICE_ID)
        if token is None and not (
            permission == DevicePushToken.PERMISSION_DENIED and device_id
        ):
            # The same answer a missing required field always got: only a
            # denied report from a named installation may come without one.
            raise ValidationError(
                {"token": [ErrorDetail("This field is required.", code="required")]}
            )
        if data.timezone is not None and not valid_timezone(data.timezone):
            return StapelErrorResponse(
                400, ERR_400_INVALID_TIMEZONE, params={"timezone": data.timezone},
            )
        locale = None
        if data.locale is not None:
            locale = normalize_locale(data.locale)
            if locale is None:
                return StapelErrorResponse(
                    400, ERR_400_INVALID_LOCALE, params={"locale": data.locale},
                )
        # A field the client left out keeps the value it reported before.
        state = {
            name: value for name, value in (
                ("permission", permission),
                ("timezone", data.timezone),
                ("locale", locale),
                ("app_version", data.app_version),
            ) if value is not None
        }

        session_id = resolve_session(request, data.session_id)
        me = request.user.id

        # Two registrations of the same installation racing each other both
        # find no row and both insert; the loser hits a unique constraint
        # (the token's, or the tokenless row's per installation) and runs
        # again, now finding the winner's row.
        for attempt in range(2):
            try:
                with transaction.atomic():
                    if token is None:
                        row = self._report_without_token(me, device_id, platform, state, session_id)
                    else:
                        row = self._register_token(me, token, device_id, platform, state, session_id)
                break
            except IntegrityError:
                if attempt:
                    raise
        if row is None:
            return StapelErrorResponse(409, ERR_409_CONFLICT)

        dto = DeviceTokenResponse(
            # Only ever the token this request carried: a stored token is a
            # bearer value and is never read back out.
            token=token or "",
            platform=platform,
            device_id=row.device_id,
            session_bound=bool(row.session_id),
        )
        response_cls = self.get_response_serializer_class()
        return StapelResponse(response_cls(dto), status=status.HTTP_201_CREATED)

    @staticmethod
    def _mine_to_take(me, device_id, session_id):
        """The caller's rows of this installation a registration may rewrite.

        A row bound to another session of the same account is not this
        request's to rewrite: the installation id is listed by
        ``GET devices/`` to every session of the account, so taking such a
        row on the strength of ``device_id`` alone would let one session
        silence or re-bind another's device. Unbound rows (clients that
        never named a session) and rows of this very session are taken.
        """
        rows = DevicePushToken.objects.filter(user_id=me, device_id=device_id)
        unbound = Q(session_id__isnull=True) | Q(session_id="")
        if session_id:
            return rows.filter(unbound | Q(session_id=session_id))
        return rows.filter(unbound)

    @classmethod
    def _register_token(cls, me, token, device_id, platform, state, session_id):
        """The row for ``token`` under ``me``, or None when another account holds it."""
        # A device token identifies one physical device, and it is a
        # bearer value: whoever learns it can present it. A token that is
        # LIVE for another account stays there — moving it on request
        # would let anybody who saw the token take that account's push
        # routing. Two exits: the previous account's own unregister, or
        # the same installation (equal device_id) announcing that it now
        # belongs to this account. A binding the provider already
        # rejected (is_active=False) routes nothing, so it moves freely.
        holder = (
            DevicePushToken.objects.select_for_update()
            .filter(token=token)
            .exclude(user_id=me)
            .first()
        )
        if holder is not None and holder.is_active and not (
            device_id and holder.device_id == device_id
        ):
            logger.warning(
                "push token rebinding refused: token %s... is live for "
                "user %s, requested by user %s",
                token[:20],
                holder.user_id,
                me,
            )
            return None
        if holder is not None:
            logger.warning(
                "push token rebinding: token %s... moves from user %s "
                "to user %s (platform=%s, same installation=%s)",
                token[:20],
                holder.user_id,
                me,
                platform,
                bool(device_id and holder.device_id == device_id),
            )
            holder.delete()

        row = DevicePushToken.objects.filter(token=token, user_id=me).first()
        if device_id:
            # One installation, one account: its rows under any other
            # account belong to a previous sign-in on this handset.
            DevicePushToken.objects.filter(device_id=device_id).exclude(
                user_id=me
            ).delete()
            # Token rotation (or the first token after a tokenless denied
            # report): the installation's newest row this request may take
            # receives the new token; the other takeable rows are dropped.
            rotated = (
                cls._mine_to_take(me, device_id, session_id)
                .exclude(token=token)
                .order_by("-updated_at", "-pk")
            )
            if row is None:
                row = rotated.first()
                rotated = rotated.exclude(pk=row.pk) if row else rotated
            rotated.delete()

        if row is None:
            row = DevicePushToken(token=token, user_id=me)
        row.token = token
        row.platform = platform
        # A row the account-closure grace period paused stays paused until
        # user.deletion_cancelled revives it.
        if row.closure_paused_at is None:
            row.is_active = True
        if device_id:
            row.device_id = device_id
        if session_id:
            row.session_id = session_id
        for name, value in state.items():
            setattr(row, name, value)
        row.save()
        return row

    @classmethod
    def _report_without_token(cls, me, device_id, platform, state, session_id):
        """A denied installation with no token.

        * A token-holding row of this installation that this request may
          take (``_mine_to_take``) records the report: its state fields are
          updated, its token, platform, session and activity are left as
          they are (nothing is sent to a denied row; a later grant needs no
          new token). Tokenless rows of the installation are then dropped.
        * Otherwise the installation's one tokenless row is written,
          ``is_active=False`` (a pre-0.35 process sends only to active rows,
          so it never meets a row without a token). Token rows this request
          may not take are left untouched.

        Another account's tokenless rows of the installation are dropped
        (one installation, one account); its token rows are not — a report
        without a token proves nothing about them.
        """
        DevicePushToken.objects.filter(
            device_id=device_id, token__isnull=True,
        ).exclude(user_id=me).delete()
        tokenless = DevicePushToken.objects.filter(
            user_id=me, device_id=device_id, token__isnull=True,
        )
        holder = (
            cls._mine_to_take(me, device_id, session_id)
            .filter(token__isnull=False)
            .order_by("-updated_at", "-pk")
            .first()
        )
        if holder is not None:
            tokenless.delete()
            for name, value in state.items():
                setattr(holder, name, value)
            holder.save()
            return holder

        row = tokenless.order_by("-updated_at", "-pk").first()
        if row is None:
            row = DevicePushToken(user_id=me, device_id=device_id, token=None)
        else:
            tokenless.exclude(pk=row.pk).delete()
        row.platform = platform
        row.is_active = False
        if session_id:
            row.session_id = session_id
        for name, value in state.items():
            setattr(row, name, value)
        row.save()
        return row


@extend_schema(tags=["Devices"])
@raises(ERR_403_FORBIDDEN)  # a guest session (IsNotAnonymousUser)
class DeviceTokenDeleteView(SerializerSeamMixin, APIView):
    """Unregister a push notification token named in the URL.

    Deprecated: the token is a bearer value and a URL path lands in access
    logs and traces. ``POST devices/unregister/`` takes it in the body.
    """

    # Mirror of DeviceTokenView: a session that cannot register a device has
    # no binding of its own to remove (this deletes only rows already owned by
    # the caller, so a guest could only ever have got a 404 here).
    permission_classes = [IsNotAnonymousUser]

    @extend_schema(
        operation_id="unregister_device_token",
        summary="Unregister push token (deprecated: token in the URL)",
        description=(
            "Deprecated — use `POST devices/unregister/`, which carries the "
            "token in the body instead of the URL path."
        ),
        deprecated=True,
        parameters=[
            OpenApiParameter(
                "token",
                str,
                OpenApiParameter.PATH,
                description="The device token to remove (URL-encoded).",
            ),
        ],
        responses={
            204: None,
            403: StapelErrorSerializer,
            404: StapelErrorSerializer,
        },
    )
    def delete(self, request, token):  # noqa: R007
        deleted, _ = DevicePushToken.objects.filter(
            token=token,
            user_id=request.user.id,
        ).delete()

        if not deleted:
            return StapelErrorResponse(404, ERR_404_TOKEN_NOT_FOUND)

        return StapelResponse(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Devices"])
@raises(ERR_403_FORBIDDEN)  # a guest session (IsNotAnonymousUser)
class DeviceUnregisterBodyView(SerializerSeamMixin, APIView):
    """Unregister this installation's push device by token or installation id.

    The token-in-body form of ``DELETE devices/{token}/``: a bearer value
    does not belong in a URL. ``device_id`` removes every row the caller's
    account holds for that installation, which is what a sign-out wants when
    the current token is not at hand.
    """

    permission_classes = [IsNotAnonymousUser]
    request_serializer_class = DeviceUnregisterRequestSerializer

    @extend_schema(
        operation_id="unregister_push_device",
        summary="Unregister this device (token or device_id in the body)",
        description=(
            "Call it on sign-out, before the session ends, and when the person "
            "switches push off. Send exactly one of `token` or `device_id`. "
            "Only the caller's own rows are removed."
        ),
        request=DeviceUnregisterRequestSerializer,
        responses={
            204: None,
            400: StapelErrorSerializer,
            403: StapelErrorSerializer,
            404: StapelErrorSerializer,
        },
    )
    def post(self, request):  # noqa: R007
        serializer = self.get_request_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)
        token = serializer.validated_data.token or None
        device_id = serializer.validated_data.device_id or None
        if bool(token) == bool(device_id):
            return StapelErrorResponse(400, ERR_400_DEVICE_TARGET_REQUIRED)

        mine = DevicePushToken.objects.filter(user_id=request.user.id)
        if token:
            deleted, _ = mine.filter(token=token).delete()
            if not deleted:
                return StapelErrorResponse(404, ERR_404_TOKEN_NOT_FOUND)
        else:
            deleted, _ = mine.filter(device_id=device_id).delete()
            if not deleted:
                return StapelErrorResponse(404, ERR_404_DEVICE_NOT_FOUND)
        return StapelResponse(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Devices"])
@raises(ERR_403_FORBIDDEN)  # a guest session (IsNotAnonymousUser)
class DeviceUnregisterView(SerializerSeamMixin, APIView):
    """Unregister a push device by the id ``GET /devices/`` handed out.

    The token-keyed sibling above stays: a client that has just minted a token
    and wants it gone does not need a round trip through the list. This one is
    for the other direction — a device row read from the list, unregistered by
    the identifier the list gave, without the caller ever holding the token
    (a second device in the list is not one this client can produce a token
    for at all).
    """

    # Same stance as the register/unregister pair: the device registry is not
    # a guest surface.
    permission_classes = [IsNotAnonymousUser]

    @extend_schema(
        operation_id="unregister_device",
        summary="Unregister a push device by id",
        parameters=[
            OpenApiParameter(
                "device_id",
                int,
                OpenApiParameter.PATH,
                description="The device registration id, as listed by the devices list.",
            ),
        ],
        responses={
            204: None,
            403: StapelErrorSerializer,
            404: StapelErrorSerializer,
        },
    )
    def delete(self, request, device_id):  # noqa: R007
        # Scoped by the caller: an id belonging to somebody else answers 404,
        # the same as an id that never existed. There is nothing to learn here
        # by counting up.
        deleted, _ = DevicePushToken.objects.filter(
            pk=device_id,
            user_id=request.user.id,
        ).delete()

        if not deleted:
            return StapelErrorResponse(404, ERR_404_DEVICE_NOT_FOUND)

        return StapelResponse(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Translation Keys"])
class NotificationKeysView(SerializerSeamMixin, APIView):
    """Expose notification translation keys for the translate service collector."""

    permission_classes = [IsStaffUser | IsServiceRequest]

    @extend_schema(
        operation_id="get_notification_keys",
        summary="Get notification translation keys",
        description="Returns all notification translation keys with English defaults. Used by translate service to sync.",
        responses={
            200: {
                "type": "object",
                "additionalProperties": {},
                "description": (
                    "Translation key -> English default text, for every key "
                    "this library registers."
                ),
            }
        },
    )
    def get(self, request):  # noqa: R007
        return StapelResponse(NOTIFICATION_KEYS)


#: Upper bound on ``ids`` in one mark-as-read call. Ten pages' worth at the
#: feed's own maximum page size — generous for "clear what I just scrolled",
#: and a ceiling on the ``IN (...)`` this endpoint can be made to build.
#: A client with more than this to clear means ``all: true``.
MAX_READ_IDS = 500


def feed_queryset(user_id):
    """The rows the feed IS — ``feed.feed_queryset``.

    One definition, three readers — the page, the unread count and the
    mark-as-read write. When these drifted apart is exactly when a badge
    would count rows the list does not show.
    """
    return feed_rows.feed_queryset(user_id)


def unread_count(user_id) -> int:
    """Unread rows in this recipient's whole feed — not just a page (muted
    rows excepted while ``FEED_INCLUDE_UNDELIVERED`` is on)."""
    return feed_rows.unread_count(user_id)


def feed_item(entry, response_cls=None) -> dict:
    """One feed row as ``GET feed/`` (and the socket frame) carries it.
    ``delivery_state`` only while ``FEED_INCLUDE_UNDELIVERED`` is on: a host
    that has not switched it on reads the 0.35 item, key for key."""
    from .serializers import FeedItemResponseSerializer

    item = dict((response_cls or FeedItemResponseSerializer)(
        FeedItemResponse(
            id=entry.id,
            notification_type=entry.notification_type,
            title=entry.title,
            body=entry.body,
            data=client_data(entry.data),
            created_at=entry.created_at.isoformat(),
            read_at=entry.read_at.isoformat() if entry.read_at else None,
            delivery_state=feed_rows.delivery_state(entry),
        )
    ).data)
    if not feed_rows.include_undelivered():
        item.pop("delivery_state", None)
    return item


class FeedPagination(CreatedAtAnchorPagination):
    """The feed page, plus the one number a bell needs off every page.

    ``unread_count`` rides on the envelope rather than on a second endpoint
    because a client that renders the feed ALWAYS wants it, and a badge fed
    by a separate request is a badge that disagrees with the list under it
    for one round trip — including the round trip right after marking
    something read.
    """

    page_size = 20
    max_page_size = 50
    #: Set by the view before the envelope is built; the class default keeps
    #: a paginator used outside that view honest rather than exploding.
    unread_count = 0

    def get_paginated_response(self, data):
        response = super().get_paginated_response(data)
        response.data["unread_count"] = self.unread_count
        return response

    def get_schema_operation_parameters(self, auto_schema=None):
        parameters = super().get_schema_operation_parameters(auto_schema)
        for parameter in parameters:
            if parameter["name"] != self.direction_param:
                continue
            parameter["description"] = (
                "Which way to page from `anchor`: `next` returns the items "
                "after it (older ones, the list is newest first), `prev` the "
                "items before it (newer ones), `center` a page around it. "
                "Without an anchor the list starts at its newest item."
            )
            # One named, documented enum rather than an inline one; the
            # component itself is added by stapel_notifications.openapi.
            parameter["schema"] = {"$ref": PAGE_DIRECTION_REF}
        return parameters

    def get_paginated_response_schema(self, schema):
        envelope = super().get_paginated_response_schema(schema)
        envelope["properties"]["unread_count"] = {
            "type": "integer",
            "description": (
                "Unread rows in the caller's whole feed — not just this page."
            ),
            # Every envelope property carries an example, or an item example
            # cannot be wrapped into the page (stapel-core 0.99.2).
            "example": 0,
        }
        envelope["required"] = [*envelope["required"], "unread_count"]
        return envelope


@extend_schema(tags=["Feed"])
class NotificationFeedView(SerializerSeamMixin, APIView):
    """User's notification feed (push notifications log)."""

    permission_classes = [IsAuthenticated]
    # Own log only (`user_id=request.user.id`); for a guest the page is
    # necessarily empty, and an empty feed is the truth. A bell icon rendered
    # for every session gets an answer instead of an error to special-case.
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    pagination_class = FeedPagination
    response_serializer_class = FeedItemResponseSerializer

    @extend_schema(
        operation_id="get_notification_feed",
        summary="Get notification feed",
        description=(
            "Returns push notification log entries for the authenticated user, "
            "ordered by created_at desc. Each row carries `read_at` — null while "
            "unread — and the page envelope carries `unread_count`, the number of "
            "unread rows in the WHOLE feed, so a bell badge is answered by the "
            "same request that fills the list. With FEED_INCLUDE_UNDELIVERED on "
            "the feed also lists pushes that were muted, held by quiet hours or "
            "summarized by a digest, each with `delivery_state`; muted rows are "
            "not counted in `unread_count`."
        ),
        responses={200: FeedItemResponseSerializer(many=True)},
    )
    def get(self, request):  # noqa: R007
        queryset = feed_queryset(request.user.id)

        paginator = FeedPagination()
        page = paginator.paginate_queryset(queryset, request)
        paginator.unread_count = unread_count(request.user.id)

        response_cls = self.get_response_serializer_class()
        items = [feed_item(entry, response_cls) for entry in page]

        return paginator.get_paginated_response(items)


@extend_schema(tags=["Feed"])
class NotificationFeedReadView(SerializerSeamMixin, APIView):
    """Mark feed rows read — some of them, or all of them.

    Idempotent by construction: the write is
    ``filter(read_at__isnull=True).update(read_at=now)``, so re-sending the
    same ids marks nothing a second time and reports ``marked: 0``. That
    number is the honest one for a client to trust — it is what CHANGED, not
    what was asked for — and the ``unread_count`` beside it is the badge
    value after the write, so the caller never has to re-read the feed to
    find out what its bell should say.

    Scoped to the caller's own rows, and an id that belongs to somebody else
    is indistinguishable from an id that never existed: both are simply not
    matched. There is no 404 here on purpose — a per-id answer would turn
    this endpoint into an oracle for "does this notification id exist", and
    the recovery for a stale id is the same either way (re-read the feed).
    """

    permission_classes = [IsAuthenticated]
    # Same stance as the feed itself: a guest's feed is empty, so this is a
    # write that matches nothing and answers `{"marked": 0, "unread_count": 0}`.
    # A bell rendered for every session marks read without a special case.
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    request_serializer_class = FeedReadRequestSerializer
    response_serializer_class = FeedReadResponseSerializer

    @extend_schema(
        operation_id="mark_notification_feed_read",
        summary="Mark feed items read",
        description=(
            "Send exactly one of `ids` (feed item ids from `GET feed/`, at most "
            f"{MAX_READ_IDS}) or `all: true`. Idempotent: `marked` counts the rows "
            "this call moved from unread to read, so a repeat returns 0. "
            "`unread_count` is the caller's remaining unread total after the "
            "write. Only the caller's own rows are touched; unknown or foreign "
            "ids are ignored rather than reported, and when anything changed a "
            "`notification.read` signal goes out on `notifications:user:<id>` so "
            "the caller's other open screens correct their badge."
        ),
        request=FeedReadRequestSerializer,
        responses={
            200: FeedReadResponseSerializer,
            400: StapelErrorSerializer,
        },
    )
    def post(self, request):  # noqa: R007
        serializer = self.get_request_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)

        ids = list(serializer.validated_data.ids or [])
        mark_all = bool(serializer.validated_data.all)

        # "Mark everything" and "mark these" are different intents with
        # different blast radius. A request carrying both has not decided
        # which it meant, and a request carrying neither has not said
        # anything at all — answering 200/0 to either would let a broken
        # "mark all read" button look like an already-empty feed.
        if mark_all == bool(ids):
            return StapelErrorResponse(400, ERR_400_READ_TARGET_REQUIRED)

        if len(ids) > MAX_READ_IDS:
            return StapelErrorResponse(
                400, ERR_400_TOO_MANY_IDS,
                params={"requested": len(ids), "limit": MAX_READ_IDS},
            )

        unread = feed_queryset(request.user.id).filter(read_at__isnull=True)
        if not mark_all:
            # By id — and a summary push's id reads what it summarised.
            unread = feed_rows.read_queryset(request.user.id, ids)

        with transaction.atomic():
            # Read the ids BEFORE the update: after it they no longer match
            # the filter, and the signal has to name what it moved. Skipped
            # when marking everything — the frame carries `all` instead of a
            # list the size of the recipient's history.
            marked_ids = [] if mark_all else list(unread.values_list("id", flat=True))
            marked = unread.update(read_at=timezone.now())

        remaining = unread_count(request.user.id)

        # Nothing changed → nothing to announce. A frame for a no-op read is
        # how two tabs end up talking to each other in a loop.
        if marked:
            broadcast_feed_read(request.user.id, marked_ids, mark_all, remaining)

        dto = FeedReadResponse(marked=marked, unread_count=remaining)
        response_cls = self.get_response_serializer_class()
        return StapelResponse(response_cls(dto))



# ── Inbox ────────────────────────────────────────────────────────────────


class InboxPagination(FeedPagination):
    """The inbox page, with the same ``unread_count`` envelope as the feed.

    ``unread_count`` counts the caller's whole inbox (in the scope, when the
    request names one) — not the filtered page.
    """

    def get_paginated_response_schema(self, schema):
        envelope = super().get_paginated_response_schema(schema)
        envelope["properties"]["unread_count"]["description"] = (
            "Unread items in the caller's inbox (in `scope_key` when given) — "
            "not just this page and not narrowed by `category`."
        )
        return envelope


def _query_text(request, name: str):
    value = request.query_params.get(name)
    return value if value not in (None, "") else None


@extend_schema(tags=["Inbox"])
class InboxView(SerializerSeamMixin, APIView):
    """The caller's inbox: every notification of an inbox-enabled type."""

    permission_classes = [IsAuthenticated]
    # Own rows only; a guest's inbox is empty, and empty is the truth.
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    pagination_class = InboxPagination
    response_serializer_class = InboxItemResponseSerializer

    @extend_schema(
        operation_id="get_notification_inbox",
        summary="Get the notification inbox",
        description=(
            "The caller's inbox, newest first, anchor-paginated. Every "
            "notification of an inbox-enabled type is here whether or not a "
            "push, e-mail or SMS went out (muted category, quiet hours, no "
            "device). Filters: `category`, `scope_key`, `unread=true`. The "
            "envelope's `unread_count` is the badge."
        ),
        parameters=[
            OpenApiParameter("category", str, description="Only this category."),
            OpenApiParameter("scope_key", str, description="Only this scope."),
            OpenApiParameter("unread", bool, description="Only unread items."),
        ],
        responses={200: InboxItemResponseSerializer(many=True)},
    )
    def get(self, request):  # noqa: R007
        from . import inbox

        scope_key = _query_text(request, "scope_key")
        rows = inbox.queryset(
            request.user.id,
            category=request.query_params.get("category"),
            scope_key=scope_key,
            unread=request.query_params.get("unread") in ("1", "true", "True"),
        )
        paginator = InboxPagination()
        page = paginator.paginate_queryset(rows, request)
        paginator.unread_count = inbox.unread_count(request.user.id, scope_key=scope_key)
        response_cls = self.get_response_serializer_class()
        return paginator.get_paginated_response(
            [response_cls(dto).data for dto in get_inbox_presenter()().present_many(page)]
        )


@extend_schema(tags=["Inbox"])
class InboxUnreadCountView(SerializerSeamMixin, APIView):
    """Unread inbox items, total and per category."""

    permission_classes = [IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    response_serializer_class = InboxUnreadCountResponseSerializer

    @extend_schema(
        operation_id="get_notification_inbox_unread_count",
        summary="Count unread inbox items",
        description=(
            "The badge without a page: unread items in the caller's inbox, "
            "total and per category, optionally in one `scope_key`."
        ),
        parameters=[OpenApiParameter("scope_key", str, description="Only this scope.")],
        responses={200: InboxUnreadCountResponseSerializer},
    )
    def get(self, request):  # noqa: R007
        from . import inbox

        scope_key = _query_text(request, "scope_key")
        dto = get_inbox_presenter()().present_unread(
            inbox.unread_count(request.user.id, scope_key=scope_key),
            inbox.unread_by_category(request.user.id, scope_key=scope_key),
        )
        return StapelResponse(self.get_response_serializer_class()(dto))


@extend_schema(tags=["Inbox"])
class InboxReadView(SerializerSeamMixin, APIView):
    """Mark inbox items read — some, or all (optionally one category/scope)."""

    permission_classes = [IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    request_serializer_class = InboxReadRequestSerializer
    response_serializer_class = FeedReadResponseSerializer

    @extend_schema(
        operation_id="mark_notification_inbox_read",
        summary="Mark inbox items read",
        description=(
            "Send exactly one of `ids` (at most 500) or `all: true` (narrowed by "
            "`category` / `scope_key` when given). Idempotent: `marked` counts "
            "what this call changed. `unread_count` is the caller's whole-inbox "
            "unread total after the write. Foreign or unknown ids are ignored. "
            "When something changed, `inbox.read` goes out on "
            "`notifications:user:<id>`."
        ),
        request=InboxReadRequestSerializer,
        responses={200: FeedReadResponseSerializer, 400: StapelErrorSerializer},
    )
    def post(self, request):  # noqa: R007
        from . import inbox

        serializer = self.get_request_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)
        ids = list(serializer.validated_data.ids or [])
        mark_all = bool(serializer.validated_data.all)
        if mark_all == bool(ids):
            return StapelErrorResponse(400, ERR_400_READ_TARGET_REQUIRED)
        if len(ids) > inbox.MAX_READ_IDS:
            return StapelErrorResponse(
                400, ERR_400_TOO_MANY_IDS,
                params={"requested": len(ids), "limit": inbox.MAX_READ_IDS},
            )
        marked, remaining = inbox.mark_read(
            request.user.id,
            ids=ids,
            all_items=mark_all,
            category=serializer.validated_data.category if mark_all else None,
            scope_key=serializer.validated_data.scope_key if mark_all else None,
        )
        dto = get_inbox_presenter()().present_read(marked, remaining)
        return StapelResponse(self.get_response_serializer_class()(dto))


# ── Preferences ──────────────────────────────────────────────────────────


def _hhmm(value):
    import datetime as dt

    if not isinstance(value, str):
        return None
    try:
        return dt.datetime.strptime(value.strip(), "%H:%M").time()
    except ValueError:
        return None


@extend_schema(tags=["Preferences"])
@raises(ERR_403_FORBIDDEN)  # a guest session (IsNotAnonymousUser)
class PreferencesView(SerializerSeamMixin, APIView):
    """The caller's category switches and quiet hours."""

    # Preferences belong to an account; a guest has nothing durable to keep
    # them on.
    permission_classes = [IsNotAnonymousUser]
    request_serializer_class = PreferencesUpdateRequestSerializer
    response_serializer_class = PreferencesResponseSerializer

    @extend_schema(
        operation_id="get_notification_preferences",
        summary="Get notification preferences",
        description=(
            "Every declared category with one switch per channel its "
            "notifications use (`enabled` is the caller's effective answer, "
            "`default` the server's), the quiet-hours window and, for each "
            "type that offers the choice, what the window does to it. With "
            "`scope_key` the switches are the ones that apply inside that scope."
        ),
        parameters=[OpenApiParameter("scope_key", str, description="Read the switches for this scope.")],
        responses={200: PreferencesResponseSerializer, 403: StapelErrorSerializer},
    )
    def get(self, request):  # noqa: R007
        dto = get_preferences_presenter()().present(
            request.user.id, _query_text(request, "scope_key"),
        )
        return self._answer(dto)

    @extend_schema(
        operation_id="update_notification_preferences",
        summary="Change notification preferences",
        description=(
            "Set switches (`enabled: null` returns a switch to its default — "
            "or, with `scope_key`, to the caller's general answer) and/or the "
            "quiet-hours window and/or modes; what is omitted stays. "
            "All-or-nothing: one invalid value changes "
            "nothing. A mandatory category cannot be switched. Answers the "
            "preferences as they now are."
        ),
        request=PreferencesUpdateRequestSerializer,
        responses={
            200: PreferencesResponseSerializer,
            400: StapelErrorSerializer,
            403: StapelErrorSerializer,
        },
    )
    @raises(
        ERR_400_UNKNOWN_CATEGORY,
        ERR_400_CATEGORY_MANDATORY,
        ERR_400_UNKNOWN_CATEGORY_CHANNEL,
        ERR_400_INVALID_QUIET_HOURS,
        ERR_400_INVALID_QUIET_HOURS_MODE,
        ERR_400_INVALID_TIMEZONE,
    )
    def patch(self, request):  # noqa: R007
        from . import categories as cats
        from .models import CategoryPreference, QuietHours

        serializer = self.get_request_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        scope_key = (data.scope_key or "")[:255]
        me = request.user.id

        declared = cats.categories()
        for switch in data.switches or []:
            if switch.category not in declared:
                return StapelErrorResponse(
                    400, ERR_400_UNKNOWN_CATEGORY, params={"category": switch.category},
                )
            if cats.is_mandatory(switch.category):
                return StapelErrorResponse(
                    400, ERR_400_CATEGORY_MANDATORY, params={"category": switch.category},
                )
            if switch.channel not in cats.category_channels(switch.category):
                return StapelErrorResponse(
                    400, ERR_400_UNKNOWN_CATEGORY_CHANNEL,
                    params={"category": switch.category, "channel": switch.channel},
                )
        quiet = data.quiet_hours
        if quiet is not None:
            start, end = _hhmm(quiet.start), _hhmm(quiet.end)
            if start is None or end is None:
                return StapelErrorResponse(400, ERR_400_INVALID_QUIET_HOURS)
            if quiet.timezone and not valid_timezone(quiet.timezone):
                return StapelErrorResponse(
                    400, ERR_400_INVALID_TIMEZONE, params={"timezone": quiet.timezone},
                )

        choices = data.quiet_hours_modes or []
        offered = choice_types() if choices else ()
        for choice in choices:
            if choice.notification_type not in offered or (
                choice.mode is not None and choice.mode not in USER_MODES
            ):
                return StapelErrorResponse(
                    400, ERR_400_INVALID_QUIET_HOURS_MODE,
                    params={"type": choice.notification_type},
                )

        with transaction.atomic():
            for switch in data.switches or []:
                where = dict(
                    user_id=me, scope_key=scope_key,
                    category=switch.category, channel=switch.channel,
                )
                if switch.enabled is None:
                    CategoryPreference.objects.filter(**where).delete()
                else:
                    CategoryPreference.objects.update_or_create(
                        **where, defaults={"enabled": bool(switch.enabled)},
                    )
            if quiet is not None:
                QuietHours.objects.update_or_create(
                    user_id=me,
                    defaults={
                        "enabled": bool(quiet.enabled),
                        "start": start,
                        "end": end,
                        "timezone": quiet.timezone or "",
                    },
                )
            if choices:
                QuietHours.objects.get_or_create(user_id=me, defaults={
                    "enabled": False, "start": DEFAULT_START, "end": DEFAULT_END,
                })
                row = QuietHours.objects.select_for_update().get(user_id=me)
                modes = dict(row.modes or {})
                for choice in choices:
                    modes.pop(choice.notification_type, None)
                    if choice.mode is not None:
                        modes[choice.notification_type] = choice.mode
                row.modes = modes
                row.save(update_fields=["modes", "updated_at"])
        dto = get_preferences_presenter()().present(me, scope_key or None)
        return self._answer(dto)

    def _answer(self, dto):
        """``quiet_hours_modes`` only where a type offers the choice: any other
        host reads the answer it always had."""
        body = dict(self.get_response_serializer_class()(dto).data)
        if body.get("quiet_hours_modes") is None:
            body.pop("quiet_hours_modes", None)
        return StapelResponse(body)


@extend_schema(tags=["Capabilities"])
class NotificationCapabilitiesView(SerializerSeamMixin, APIView):
    """Which notification blocks this deployment mounts. Public, always on."""

    permission_classes = [AllowAny]
    authentication_classes = []
    response_serializer_class = NotificationCapabilitiesSerializer

    @extend_schema(
        operation_id="get_notification_capabilities",
        summary="Which notification screens exist here",
        description=(
            "One boolean per route block — push devices, feed, inbox, "
            "preferences. Every key is always present; false means the "
            "block's routes are not mounted on this deployment (404, absent "
            "from the schema). Plus what a client renders by, such as the "
            "types with a quiet-hours choice. Read it before rendering a bell, "
            "an inbox or a settings screen."
        ),
        responses={200: NotificationCapabilitiesSerializer},
    )
    def get(self, request):  # noqa: R007
        from .capabilities import NotificationCapabilitiesService

        caps = NotificationCapabilitiesService.get_capabilities()
        return StapelResponse(self.get_response_serializer_class()(caps))
