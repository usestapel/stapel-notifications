"""
All notification translation keys with English defaults.

These are exposed via GET /notifications/api/notification-keys/ for the
translate service collector. The translate service syncs them as
TranslationEntry records with source='backend:notifications'.
"""

NOTIFICATION_KEYS: dict[str, str] = {
    # ── OTP Code (A1) ───────────────────────────────────────────
    "notification.otp_code.subject": "Your {company_name} verification code: {code}",
    "notification.otp_code.heading": "Your verification code",
    "notification.otp_code.body": "Use the code below to verify your identity:",
    "notification.otp_code.warning": "Don't share this code with anyone. If you didn't request this, you can safely ignore this email.",
    "notification.otp_code.expiry": "This code expires in {expiry_minutes} minutes.",
    "notification.otp_code.sms": "Your {company_name} code: {code}. Expires in {expiry_minutes} min.",
    # ── Auth Change Requested (A2) ──────────────────────────────
    "notification.auth_change_requested.subject": "Authenticator change requested",
    "notification.auth_change_requested.heading": "Change requested",
    "notification.auth_change_requested.body": "Your {change_type} change has been requested. New {change_type}: {masked_new_value}. Change will complete on: {scheduled_date}.",
    "notification.auth_change_requested.warning": "If you did not request this change, please contact support immediately.",
    "notification.auth_change_requested.sms": "{company_name}: Your {change_type} change has been requested. Completes {scheduled_date}. Contact support if unexpected.",
    "notification.auth_change_requested.push_title": "Authenticator change requested",
    "notification.auth_change_requested.push_body": "Your {change_type} change will complete on {scheduled_date}.",
    # ── Auth Change Reminder (A3) ───────────────────────────────
    "notification.auth_change_reminder.subject": "Reminder: {change_type} change in {days_remaining} days",
    "notification.auth_change_reminder.heading": "Change reminder",
    "notification.auth_change_reminder.body": "Your {change_type} will be changed to {masked_new_value} in {days_remaining} days.",
    "notification.auth_change_reminder.warning": "If you did not request this, please contact support.",
    "notification.auth_change_reminder.sms": "{company_name}: Your {change_type} changes in {days_remaining} days to {masked_new_value}. Contact support if unexpected.",
    "notification.auth_change_reminder.push_title": "{change_type} change in {days_remaining} days",
    "notification.auth_change_reminder.push_body": "Your {change_type} will be changed to {masked_new_value}.",
    # ── Auth Change Urgent (A4) ─────────────────────────────────
    "notification.auth_change_urgent.subject": "URGENT: {change_type} change tomorrow",
    "notification.auth_change_urgent.heading": "Change tomorrow",
    "notification.auth_change_urgent.body": "Your {change_type} will be changed TOMORROW ({scheduled_date}). This is your last chance to cancel.",
    "notification.auth_change_urgent.warning": "After this change, you will need the new {change_type} to log in.",
    "notification.auth_change_urgent.sms": "URGENT: {company_name} {change_type} changes tomorrow ({scheduled_date}). Last chance to cancel!",
    "notification.auth_change_urgent.push_title": "URGENT: {change_type} change tomorrow",
    "notification.auth_change_urgent.push_body": "Last chance to cancel your {change_type} change.",
    # ── Auth Change Completed (A5) ──────────────────────────────
    "notification.auth_change_completed.subject": "{change_type} successfully changed",
    "notification.auth_change_completed.heading": "Change completed",
    "notification.auth_change_completed.body": "Your account {change_type} has been successfully changed.",
    "notification.auth_change_completed.warning": "If you did not authorize this change, contact support immediately.",
    "notification.auth_change_completed.sms": "{company_name}: Your {change_type} has been changed. Contact support if unexpected.",
    "notification.auth_change_completed.push_title": "{change_type} changed",
    "notification.auth_change_completed.push_body": "Your account {change_type} has been updated.",
    # ── Contact change rejected / contact released ──
    "notification.auth_change_rejected.subject": "Contact change not applied",
    "notification.auth_change_rejected.heading": "Contact change not applied",
    "notification.auth_change_rejected.body": "Your request to change your phone number or email address was not applied. You can start again from settings.",
    "notification.auth_change_rejected.sms": "{company_name}: Your request to change your phone number or email address was not applied.",
    "notification.auth_change_rejected.push_title": "Contact change not applied",
    "notification.auth_change_rejected.push_body": "Your request to change your phone number or email address was not applied. You can start again from settings.",
    "notification.auth_contact_released.subject": "Contact removed from your account",
    "notification.auth_contact_released.heading": "Contact removed from your account",
    "notification.auth_contact_released.body": "Your phone number or email address was removed from this account. Add it again to confirm it.",
    "notification.auth_contact_released.sms": "{company_name}: Your phone number or email address was removed from this account. Add it again to confirm it.",
    "notification.auth_contact_released.push_title": "Contact removed from your account",
    "notification.auth_contact_released.push_body": "Your phone number or email address was removed from this account. Add it again to confirm it.",
    # ── GDPR / account lifecycle ────────────────────────────────
    "notification.gdpr.export_ready.subject": "Your data export is ready",
    "notification.gdpr.export_ready.heading": "Your data export is ready",
    "notification.gdpr.export_ready.body": "The copy of your personal data you requested is ready to download. The download link is valid for a limited time.",
    "notification.gdpr.export_ready.cta": "Download my data",
    "notification.gdpr.export_ready.warning": "If you did not request this export, please contact support immediately.",
    "notification.gdpr.inactivity_warning.subject": "Your account will be closed in {days_remaining} days",
    "notification.gdpr.inactivity_warning.heading": "We miss you",
    "notification.gdpr.inactivity_warning.body": "Your account has been inactive for a long time. It will be closed and your data deleted in {days_remaining} days unless you sign in again.",
    "notification.gdpr.inactivity_warning.warning": "Signing in once is enough to keep your account active.",
    "notification.gdpr.inactivity_closed.subject": "Your account has been closed",
    "notification.gdpr.inactivity_closed.heading": "Your account has been closed",
    "notification.gdpr.inactivity_closed.body": "Your account was closed due to prolonged inactivity and your personal data has been deleted, as required by our data retention policy.",
    "notification.gdpr.inactivity_closed.warning": "If you believe this was a mistake, please contact our support team.",
    "notification.gdpr.dsar.received.subject": "We received your privacy request",
    "notification.gdpr.dsar.received.heading": "We received your privacy request",
    "notification.gdpr.dsar.received.body": "We have recorded your request about your personal data and will answer it by {resolve_due_date}.",
    "notification.gdpr.dsar.received.reference_line": "Your reference: {reference}",
    "notification.gdpr.dsar.received.warning": "If you did not send this request, please contact our support team.",
    "notification.gdpr.dsar.opened.subject": "New privacy request ({kind})",
    "notification.gdpr.dsar.opened.heading": "A privacy request arrived",
    "notification.gdpr.dsar.opened.body": "A {kind} request from {subject_email} arrived via {channel}. It must be resolved by {resolve_due_date}.",
    "notification.gdpr.dsar.opened.reference_line": "Reference: {reference}",
    # ── New Message (B1) ────────────────────────────────────────
    "notification.workspace.invitation.subject": "You are invited to {workspace_name}",
    "notification.workspace.invitation.heading": "Workspace invitation",
    "notification.workspace.invitation.body": "{inviter_name} invited you to join the workspace \u201c{workspace_name}\u201d.",
    "notification.workspace.invitation.cta": "Accept invitation",
    # Additive: only rendered when the caller passes a "role_name" variable
    # (see workspace_invitation.html {% if role_name %}); omitting it keeps
    # subject/heading/body/cta byte-identical to before this key existed.
    "notification.workspace.invitation.role_line": "You're invited to join as {role_name}.",
    # ── Workspace invitation — unregistered recipient (§F) ──
    # Same flow as "workspace.invitation" but the acceptance link both
    # creates the account and joins the workspace — a separate type (not
    # an override) so routing/templates can diverge cleanly per §F.
    "notification.workspace.invitation.new_user.subject": "You are invited to {workspace_name}",
    "notification.workspace.invitation.new_user.heading": "Workspace invitation",
    "notification.workspace.invitation.new_user.body": "{inviter_name} invited you to join the workspace \u201c{workspace_name}\u201d. You don't have an account yet — the button below creates one and joins you to the workspace.",
    "notification.workspace.invitation.new_user.cta": "Create account & join",
    "notification.workspace.invitation.new_user.role_line": "You're invited to join as {role_name}.",
    "notification.workspace.invitation.new_user.warning": "This link is personal — don't forward it. If you weren't expecting this invitation, you can safely ignore this email.",
    # ── Workspace invitation reminder (admin resend, #109) ──
    # Re-delivery of a still-pending invitation: the workspaces side rotates
    # the token and restarts the TTL, so the letter says "reminder + fresh
    # link", and the old link is honestly declared dead.
    "notification.workspace.invitation.reminder.subject": "Reminder: your invitation to {workspace_name}",
    "notification.workspace.invitation.reminder.heading": "Invitation reminder",
    "notification.workspace.invitation.reminder.body": "{inviter_name} invited you to join the workspace “{workspace_name}”, and the invitation is still waiting for you. The button below carries a fresh link; the link from the earlier email no longer works.",
    "notification.workspace.invitation.reminder.cta": "Accept invitation",
    "notification.workspace.invitation.reminder.role_line": "You're invited to join as {role_name}.",
    "notification.workspace.invitation.reminder.warning": "If you don't want to join, you can simply ignore this email.",
    # ── Invitation declined — the receipt, to the invited address ──
    # Declining takes no account and creates none, so this letter says both:
    # the invitation is closed, and nothing was created in order to close it.
    # No link: there is nothing left to act on.
    "notification.workspace.invitation.decline_confirmed.subject": "You declined the invitation to {workspace_name}",
    "notification.workspace.invitation.decline_confirmed.heading": "Invitation declined",
    "notification.workspace.invitation.decline_confirmed.body": "You declined the invitation to join the workspace “{workspace_name}”. No account was created for you, and the invitation link no longer works.",
    "notification.workspace.invitation.decline_confirmed.warning": "If you didn't do this, no action is needed — the invitation is closed and cannot be used by anyone. Ask whoever invited you to send a new one.",
    # ── Invitation declined — the answer, to the inviter ──
    # The inviter learns the outcome and the address they themselves typed.
    # Nothing else about the person who declined belongs in this letter.
    "notification.workspace.invitation.declined.subject": "Your invitation to {workspace_name} was declined",
    "notification.workspace.invitation.declined.heading": "Invitation declined",
    "notification.workspace.invitation.declined.body": "{invitee_email} declined your invitation to the workspace “{workspace_name}”. Nobody was added, and that invitation can no longer be used.",
    "notification.workspace.invitation.declined.warning": "If this was a mistake, you can invite the same address again.",
    # ── Org-provisioned account (§F) ──
    "notification.workspace.provisioned_account.subject": "Your {workspace_name} account is ready",
    "notification.workspace.provisioned_account.heading": "Your account is ready",
    "notification.workspace.provisioned_account.body": "An account has been created for you in the workspace \u201c{workspace_name}\u201d. Use the credentials below to sign in.",
    "notification.workspace.provisioned_account.username_label": "Username",
    "notification.workspace.provisioned_account.password_label": "Temporary password",
    "notification.workspace.provisioned_account.cta": "Sign in",
    "notification.workspace.provisioned_account.warning": "For your security, you'll be asked to change this password or set up two-factor authentication the first time you sign in.",
    # ── Org security: MFA-required suspension / restore (§F) ──
    "notification.workspace.mfa_suspension.subject": "Your access to {workspace_name} has been suspended",
    "notification.workspace.mfa_suspension.heading": "Access suspended — two-factor authentication required",
    "notification.workspace.mfa_suspension.body": "Your access to the workspace \u201c{workspace_name}\u201d has been suspended because it now requires two-factor authentication (2FA) and your account doesn't have it enabled yet.",
    "notification.workspace.mfa_suspension.cta": "Enable two-factor authentication",
    "notification.workspace.mfa_suspension.warning": "Your access will be restored automatically once you enable 2FA — no need to contact anyone.",
    "notification.workspace.mfa_restored.subject": "Your access to {workspace_name} has been restored",
    "notification.workspace.mfa_restored.heading": "Access restored",
    "notification.workspace.mfa_restored.body": "Two-factor authentication is now enabled on your account, and your access to the workspace \u201c{workspace_name}\u201d has been restored.",
    "notification.workspace.mfa_restored.cta": "Go to workspace",
    # ── Org admin reset a member's password (#110) ──
    # Auth-class security signal: names the workspace and the admin, never
    # carries the password (the admin hands it over out of band), and says
    # what actually happened to live sessions.
    "notification.workspace.member_password_reset.subject": "Your {workspace_name} password was reset",
    "notification.workspace.member_password_reset.heading": "Your password was reset",
    "notification.workspace.member_password_reset.body": "Your password for the workspace “{workspace_name}” was reset by {actor_name}, and your active sessions have been signed out. Your new password is not in this email — {actor_name} will give it to you directly.",
    "notification.workspace.member_password_reset.cta": "Go to sign in",
    "notification.workspace.member_password_reset.warning": "If you weren't expecting this, contact {actor_name} or your workspace administrator immediately — a password reset you didn't ask for can mean someone is trying to take over your account.",
    "notification.new_message.subject": "New message from {sender_name}",
    "notification.new_message.heading": "New message from {sender_name}",
    "notification.new_message.body": "You have a new message about \u201c{listing_title}\u201d.",
    "notification.new_message.cta": "Open Chat",
    "notification.new_message.push_title": "New message from {sender_name}",
    "notification.new_message.push_body": "{sender_name}: {message_preview}",
    # ── Report Reviewed (C1) ────────────────────────────────────
    "notification.report_reviewed.subject": "Your report has been reviewed",
    "notification.report_reviewed.heading": "Your report has been reviewed",
    "notification.report_reviewed.body": "You reported a listing. After checking it, we have taken action.",
    "notification.report_reviewed.cta": "View Details",
    "notification.report_reviewed.push_title": "Report reviewed",
    "notification.report_reviewed.push_body": "Your report has been reviewed and action was taken.",
    # ── Listing Expiring (C2) ───────────────────────────────────
    "notification.listing_expiring.subject": "Your listing will expire soon",
    "notification.listing_expiring.heading": "Your listing is expiring",
    "notification.listing_expiring.body": "Your listing \u201c{listing_title}\u201d will be unpublished in {days_remaining} days. You can turn on auto-republish to keep it active.",
    "notification.listing_expiring.cta": "View Listing",
    "notification.listing_expiring.push_title": "Listing expiring",
    "notification.listing_expiring.push_body": "\u201c{listing_title}\u201d expires in {days_remaining} days.",
    # ── Listing Blocked (C3) ────────────────────────────────────
    "notification.listing_blocked.subject": "Your listing has been blocked",
    "notification.listing_blocked.heading": "Your listing has been blocked",
    "notification.listing_blocked.body": "Your listing \u201c{listing_title}\u201d has been blocked for violating {company_name} guidelines.",
    # Statement of reasons (DSA Art. 17): additive, only rendered when the
    # caller passes "reason_label" (see listing_blocked.html
    # {% if reason_label %}) — omitting it keeps subject/heading/body/cta
    # byte-identical to before this key existed, same rule as
    # workspace.invitation's role_line.
    "notification.listing_blocked.reason_line": "Reason: {reason_label}.",
    "notification.listing_blocked.cta": "Learn More",
    "notification.listing_blocked.warning": "If you believe this was a mistake, please contact our support team.",
    # Appeal path (DSA Art. 17): additive, only rendered when the caller
    # passes "appeal_url" (see listing_blocked.html {% if appeal_url %}).
    "notification.listing_blocked.appeal_cta": "Appeal this decision",
    "notification.listing_blocked.push_title": "Listing blocked",
    "notification.listing_blocked.push_body": "\u201c{listing_title}\u201d was blocked for guideline violations.",
    # ── Moderation: report received (stapel-moderation upstream) ────────
    # Receipt to the person who filed a report (DSA Art. 16(4)) — not the
    # verdict, which arrives later as report_reviewed.
    "notification.moderation.report_received.subject": "Your report has been received",
    "notification.moderation.report_received.heading": "Your report has been received",
    "notification.moderation.report_received.body": "We received your report about \u201c{target_label}\u201d (ref. {case_ref}). We'll let you know once it has been reviewed.",
    "notification.moderation.report_received.cta": "View Details",
    "notification.moderation.report_received.push_title": "Report received",
    "notification.moderation.report_received.push_body": "We received your report about \u201c{target_label}\u201d.",
    # ── Moderation: sanction issued (stapel-moderation upstream) ────────
    # The decision that acted on an account (DSA Art. 17 statement of
    # reasons + appeal path). "expiry_line" is additive like
    # listing_blocked's "reason_line": only rendered when the caller passes
    # "expires_label" (a sanction with no expiry is indefinite).
    "notification.moderation.sanction_issued.subject": "Action has been taken on your account",
    "notification.moderation.sanction_issued.heading": "Action has been taken on your account",
    "notification.moderation.sanction_issued.body": "Your account has received a {sanction_kind}. Reason: {reason_label}.",
    "notification.moderation.sanction_issued.expiry_line": "This restriction lasts until {expires_label}.",
    "notification.moderation.sanction_issued.warning": "If you believe this is a mistake, you can appeal this decision.",
    "notification.moderation.sanction_issued.cta": "Appeal this decision",
    "notification.moderation.sanction_issued.push_title": "Account action taken",
    "notification.moderation.sanction_issued.push_body": "Your account has received a {sanction_kind}.",
    # ── Moderation: appeal resolved (stapel-moderation upstream) ────────
    # DSA Art. 20: the appellant learns the outcome and the reasoning
    # behind it. No link — the caller passes no notifications_chat_url for
    # this type (moderation-design.md §6.3), so this letter is informational
    # only, same shape as workspace.invitation.decline_confirmed.
    "notification.moderation.appeal_resolved.subject": "Your appeal has been resolved",
    "notification.moderation.appeal_resolved.heading": "Your appeal has been resolved",
    "notification.moderation.appeal_resolved.body": "Your appeal has been reviewed. Outcome: {outcome_label}.",
    "notification.moderation.appeal_resolved.note_line": "{appeal_note}",
    # ── Feed (stapel-feed upstream, registry-only) ─────────────────────
    # Activity on the recipient's own posts. The CTA renders only when the
    # caller passes "post_url" (POST_URL_TEMPLATE on the feed side).
    "notification.feed.comment_received.subject": "New comment on your post",
    "notification.feed.comment_received.heading": "Someone commented on your post",
    "notification.feed.comment_received.body": "There is a new comment under your post.",
    "notification.feed.comment_received.cta": "View post",
    "notification.feed.comment_received.push_title": "New comment",
    "notification.feed.comment_received.push_body": "Someone commented on your post.",
    "notification.feed.reaction_received.push_title": "New reaction",
    "notification.feed.reaction_received.push_body": "Someone reacted to your post.",
    "notification.feed.new_post_from_followed.push_title": "New post",
    "notification.feed.new_post_from_followed.push_body": "Someone you follow posted an update.",
    # ── Orders (stapel-orders upstream, registry-only) ─────────────────
    # Receipts to the buyer. The CTA renders only when the caller passes
    # "order_url" (ORDER_URL_TEMPLATE on the orders side; empty = no link).
    "notification.orders.placed.subject": "Order {order_number} received",
    "notification.orders.placed.heading": "Thank you for your order",
    "notification.orders.placed.body": "We received your order {order_number} for {total} {currency}. We'll let you know when its status changes.",
    "notification.orders.placed.cta": "View order",
    "notification.orders.placed.push_title": "Order received",
    "notification.orders.placed.push_body": "Order {order_number} for {total} {currency} was received.",
    "notification.orders.status_changed.subject": "Order {order_number}: {status}",
    "notification.orders.status_changed.heading": "Your order has been updated",
    "notification.orders.status_changed.body": "Your order {order_number} is now {status}.",
    "notification.orders.status_changed.cta": "View order",
    "notification.orders.status_changed.push_title": "Order updated",
    "notification.orders.status_changed.push_body": "Order {order_number} is now {status}.",
    # A staff refund of a paid order, in full (orders.order.refunded).
    "notification.orders.refunded.subject": "Order {order_number} refunded",
    "notification.orders.refunded.heading": "Your order has been refunded",
    "notification.orders.refunded.body": "We refunded {total} {currency} for your order {order_number}.",
    "notification.orders.refunded.cta": "View order",
    "notification.orders.refunded.push_title": "Order refunded",
    "notification.orders.refunded.push_body": "Order {order_number}: {total} {currency} refunded.",
    # ── Reservations (stapel-reservations upstream, registry-only) ─────
    # The CTA renders only when the caller passes "reservation_url"
    # (RESERVATION_URL_TEMPLATE on the reservations side; empty = no link).
    "notification.reservations.booked.subject": "Booking {reservation_number} confirmed: {title}",
    "notification.reservations.booked.heading": "Your booking is in",
    "notification.reservations.booked.body": "You booked {title} for {start_local} ({timezone}). Booking number {reservation_number}.",
    "notification.reservations.booked.cta": "View booking",
    "notification.reservations.booked.push_title": "Booking received",
    "notification.reservations.booked.push_body": "{title}, {start_local}.",
    "notification.reservations.status_changed.subject": "Booking {reservation_number}: {status}",
    "notification.reservations.status_changed.heading": "Your booking has been updated",
    "notification.reservations.status_changed.body": "Your booking of {title} for {start_local} ({timezone}) is now {status}.",
    "notification.reservations.status_changed.cta": "View booking",
    "notification.reservations.status_changed.push_title": "Booking updated",
    "notification.reservations.status_changed.push_body": "{title}, {start_local}: {status}.",
    "notification.reservations.reminder.subject": "Reminder: {title} at {start_local}",
    "notification.reservations.reminder.heading": "Your booking is coming up",
    "notification.reservations.reminder.body": "A reminder: {title} at {start_local} ({timezone}). Booking number {reservation_number}.",
    "notification.reservations.reminder.cta": "View booking",
    "notification.reservations.reminder.push_title": "Upcoming booking",
    "notification.reservations.reminder.push_body": "{title} at {start_local}.",
    "notification.reservations.new_for_provider.subject": "New booking {reservation_number}: {title}",
    "notification.reservations.new_for_provider.heading": "You have a new booking",
    "notification.reservations.new_for_provider.body": "{title} was booked for {start_local} ({timezone}). Booking number {reservation_number}.",
    "notification.reservations.new_for_provider.cta": "Open the agenda",
    "notification.reservations.new_for_provider.push_title": "New booking",
    "notification.reservations.new_for_provider.push_body": "{title}, {start_local}.",
    # ── Delivery (stapel-delivery upstream, registry-only) ─────────────
    # To the buyer when a shipment moves. The CTA renders only with
    # "shipment_url", the tracking line only with "tracking_number",
    # the tracking link only with "tracking_url".
    "notification.delivery.shipment_status_changed.subject": "Shipment {shipment_number}: {status}",
    "notification.delivery.shipment_status_changed.heading": "Your delivery has been updated",
    "notification.delivery.shipment_status_changed.body": "New status of your shipment {shipment_number}: {status}.",
    "notification.delivery.shipment_status_changed.tracking_line": "Tracking number: {tracking_number}",
    "notification.delivery.shipment_status_changed.tracking_cta": "Track the parcel",
    "notification.delivery.shipment_status_changed.cta": "View shipment",
    "notification.delivery.shipment_status_changed.push_title": "Delivery updated",
    "notification.delivery.shipment_status_changed.push_body": "Shipment {shipment_number}: {status}.",
    # ── Courses (stapel-courses upstream, registry-only) ───────────────
    # To the learner. The CTA renders only with "course_url"
    # (certificate_issued: "certificate_url").
    "notification.courses.enrollment_activated.subject": "You're enrolled in {course_title}",
    "notification.courses.enrollment_activated.heading": "Welcome to the course",
    "notification.courses.enrollment_activated.body": "Your enrollment in {course_title} is active. You can start learning now.",
    "notification.courses.enrollment_activated.cta": "Open the course",
    "notification.courses.enrollment_activated.push_title": "Enrollment active",
    "notification.courses.enrollment_activated.push_body": "You can start {course_title} now.",
    "notification.courses.completed.subject": "You completed {course_title}",
    "notification.courses.completed.heading": "Congratulations!",
    "notification.courses.completed.body": "You have completed {course_title}. Well done!",
    "notification.courses.completed.cta": "Open the course",
    "notification.courses.completed.push_title": "Course completed",
    "notification.courses.completed.push_body": "You completed {course_title}.",
    "notification.courses.certificate_issued.subject": "Your certificate for {course_title}",
    "notification.courses.certificate_issued.heading": "Your certificate is ready",
    "notification.courses.certificate_issued.body": "Certificate {certificate_number} for {course_title} has been issued to you.",
    "notification.courses.certificate_issued.cta": "View certificate",
    "notification.courses.certificate_issued.push_title": "Certificate issued",
    "notification.courses.certificate_issued.push_body": "Your certificate for {course_title} is ready.",
    # ── Referrals (stapel-referrals upstream, registry-only) ───────────
    # To the rewarded user. The credits line renders only for
    # unit == "credits", the code line only with "grant_ref".
    "notification.referrals.reward_granted.subject": "You've earned a referral reward",
    "notification.referrals.reward_granted.heading": "Thanks for spreading the word",
    "notification.referrals.reward_granted.body": "Your referral reward has been granted.",
    "notification.referrals.reward_granted.credits_line": "{value} credits have been added to your balance.",
    "notification.referrals.reward_granted.code_line": "Your promo code: {grant_ref}",
    "notification.referrals.reward_granted.push_title": "Referral reward",
    "notification.referrals.reward_granted.push_body": "Your referral reward has been granted.",
    # ── Promotions (stapel-promotions upstream, registry-only) ─────────
    # To staff. The CTA renders only with "promotion_url".
    "notification.promotions.promotion_exhausted.subject": "Promotion {promotion_key} has reached its usage limit",
    "notification.promotions.promotion_exhausted.heading": "A promotion has run out",
    "notification.promotions.promotion_exhausted.body": "Promotion {promotion_key} has been used {used} times and reached its limit of {usage_limit_total}. It no longer applies.",
    "notification.promotions.promotion_exhausted.cta": "Review the promotion",
    "notification.promotions.promotion_exhausted.push_title": "Promotion exhausted",
    "notification.promotions.promotion_exhausted.push_body": "{promotion_key} has reached its usage limit.",
    # ── Inventory (stapel-inventory upstream, registry-only) ───────────
    # To staff. The CTA renders only with "stock_url".
    "notification.inventory.stock_low.subject": "Low stock: {purchasable_key}",
    "notification.inventory.stock_low.heading": "Stock is running low",
    "notification.inventory.stock_low.body": "{purchasable_key} at {location} is down to {available} available (threshold {threshold}).",
    "notification.inventory.stock_low.cta": "Review stock",
    "notification.inventory.stock_low.push_title": "Low stock",
    "notification.inventory.stock_low.push_body": "{purchasable_key} at {location}: {available} left.",
    "notification.inventory.stock_out.subject": "Out of stock: {purchasable_key}",
    "notification.inventory.stock_out.heading": "An item is out of stock",
    "notification.inventory.stock_out.body": "{purchasable_key} at {location} has no units available.",
    "notification.inventory.stock_out.cta": "Review stock",
    "notification.inventory.stock_out.push_title": "Out of stock",
    "notification.inventory.stock_out.push_body": "{purchasable_key} at {location} is out of stock.",
    # ── Magic Link Login (A6) ───────────────────────────────────
    "notification.magic_link_login.subject": "Your {company_name} sign-in link",
    "notification.magic_link_login.heading": "Sign in to {company_name}",
    "notification.magic_link_login.body": "Click the button below to sign in. This link expires in 15 minutes and can only be used once.",
    "notification.magic_link_login.cta": "Sign in",
    "notification.magic_link_login.warning": "If you didn't request this, you can safely ignore this email.",
    # ── New Device Login (A7) ───────────────────────────────────
    "notification.new_device_login.subject": "New sign-in to your account",
    "notification.new_device_login.heading": "New sign-in detected",
    "notification.new_device_login.body": "Your account was signed in from a new device.\n\nDevice: {device_name}\nIP: {ip_address}",
    "notification.new_device_login.cta": "Secure my account",
    "notification.new_device_login.warning": "If this was you, no action is needed. If you don't recognise this sign-in, secure your account immediately.",
    # ── Suspicious Login (A8) ───────────────────────────────────
    "notification.suspicious_login.subject": "Suspicious sign-in detected",
    # Header banner. Used to be hardcoded as an English literal in the
    # template, so Russian recipients got an English banner over a Russian
    # body (2026-08-08). Everything visible in an email must go through
    # the key registry — templates aren't the place for copy.
    "notification.suspicious_login.badge": "Security alert",
    "notification.suspicious_login.heading": "Suspicious sign-in detected",
    "notification.suspicious_login.body": "A sign-in from an unrecognised location was detected on your account.\n\nDevice: {device_name}\nIP: {ip_address}",
    "notification.suspicious_login.cta": "This wasn't me — revoke all sessions",
    "notification.suspicious_login.warning": "If this was you, no action is needed. If not, click the button above immediately to revoke all sessions.",
    # ── All Sessions Revoked (A9) ───────────────────────────────
    "notification.all_sessions_revoked.subject": "All sessions revoked",
    "notification.all_sessions_revoked.heading": "All sessions have been revoked",
    "notification.all_sessions_revoked.body": "All active sessions on your account have been revoked. You have been signed out of all devices.",
    "notification.all_sessions_revoked.warning": "If you did not initiate this action, please reset your password immediately.",
    # ── Billing (B1–B4) ─────────────────────────────────────────
    # Upstream for stapel-billing 0.14.0. Every slot below is copy, not
    # data: the amount, the item, the dates and the links arrive as caller
    # variables, so none of these strings has to be re-authored to add a
    # plan or a currency. The variable NAMES dodge the short-key collision
    # (`item_name`, not `body`; `decline_reason`, not `warning`) — a caller
    # variable that shares a name with a slot is silently dropped by the
    # merge in services.process_notification.
    "notification.billing.payment_succeeded.subject": "Payment received: {amount}",
    "notification.billing.payment_succeeded.heading": "Thank you — your payment went through",
    "notification.billing.payment_succeeded.body": "We received your payment of {amount} for {item_name}.",
    "notification.billing.payment_succeeded.period": "This covers the period from {period_start} to {period_end}.",
    "notification.billing.payment_succeeded.cta": "View your invoice",
    "notification.billing.payment_succeeded.note": "Keep this email for your records. If you do not recognise this payment, contact support and we will look into it.",
    "notification.billing.payment_failed.subject": "Your payment of {amount} did not go through",
    "notification.billing.payment_failed.heading": "We could not take your payment",
    "notification.billing.payment_failed.body": "We tried to charge {amount} for {item_name}, and the payment was declined.",
    "notification.billing.payment_failed.reason": "Reason given by your bank: {decline_reason}",
    "notification.billing.payment_failed.cta": "Update your payment method",
    "notification.billing.payment_failed.note": "Nothing has been charged and nothing has been lost. We will try again automatically, or you can update your card using the button above.",
    # The attempt after which the provider stops retrying: the note above
    # would promise a try that will not happen.
    "notification.billing.payment_failed.final_note": "This was our last automatic attempt — we will not try to take this payment again. To keep your plan, update your payment method using the button above.",
    "notification.billing.subscription_ending.subject": "Your {item_name} subscription ends on {period_end}",
    "notification.billing.subscription_ending.heading": "Your subscription will not renew",
    "notification.billing.subscription_ending.body": "Your {item_name} subscription is set to end and will not renew. You will not be charged again.",
    "notification.billing.subscription_ending.period": "You keep full access until {period_end}.",
    "notification.billing.subscription_ending.cta": "Keep my subscription",
    "notification.billing.subscription_ending.note": "If you changed your mind, use the button above before the date shown and nothing will be interrupted.",
    # `kept` and `not_renewing` render only when the caller names the plan,
    # so `body` must read whole without them. The letter leaves at commit,
    # before the renewal is turned off at the provider, and the subscription
    # runs to its period end: the copy says "will not renew", never
    # "cancelled", and claims nothing about credits.
    "notification.billing.duplicate_subscription.subject": "An extra subscription on your account",
    "notification.billing.duplicate_subscription.heading": "An extra subscription on your account",
    "notification.billing.duplicate_subscription.body": "We found an extra paid subscription on your account and are turning off its renewal, so it will not renew.",
    "notification.billing.duplicate_subscription.kept": "Your subscription that continues: {kept_item_name}",
    "notification.billing.duplicate_subscription.not_renewing": "Will not renew: {loser_item_name}",
    "notification.billing.duplicate_subscription.cta": "Manage your subscription",
    "notification.billing.duplicate_subscription.note": "If you were charged for the extra subscription, contact support and we will look into a refund.",
    # ── Phone invitation (SMS) ──────────────────────────────────
    "notification.workspace.invitation.phone.sms": "You are invited to join {workspace_name}: {accept_url}",
    # ── Quiet-hours digest (push) ───────────────────────────────
    "notification.notifications.digest.push_title": "You have new notifications",
    "notification.notifications.digest.push_body": "New notifications: {count}",
    # ── Calls (push; declared by call_types.CALL_TYPES) ─────────
    "notification.call.incoming.push_title": "Incoming call",
    "notification.call.incoming.push_body": "{sender_label}",
    "notification.call.missed.push_title": "Missed call",
    "notification.call.missed.push_body": "{sender_label}",
    "notification.call.cancelled.push_title": "Call ended",
    # ── Labels (labels.py: {sender_label}, {message_label}) ─────
    "notification.label.someone": "Someone",
    "notification.label.message": "New message",
    "notification.label.photo": "Photo",
    "notification.label.photos": "Photos: {count}",
    "notification.label.attachment": "Attachment",
    "notification.label.attachments": "Attachments: {count}",
    # ── Footer / Shared ─────────────────────────────────────────
    "notification.footer.legal": "\u00a9 {company_year} {company_name}",
    "notification.footer.address": "{company_address}",
    "notification.footer.consent": "You received this email because you agreed to receive messages from {company_name}.",
    "notification.footer.unsubscribe": "Unsubscribe",
    "notification.footer.manage": "Manage notifications",
}

#: Prefix of the keys every letter gets regardless of its type.
FOOTER_PREFIX = "notification.footer."


def keys_for_type(
    notification_type: str,
    known_types=(),
    extra_keys=(),
) -> list[str]:
    """Translation keys that make up one notification type's copy.

    The single source of truth for the ``notification.<type>.<slot>``
    convention, shared by the runtime (``services._get_keys_for_type``) and by
    the ``docs/templates.json`` emitter — a contract derived from a *second*
    implementation of the naming rule would be a contract of something else.

    ``known_types`` excludes the keys of a LONGER registered type that merely
    starts with this one. ``workspace.invitation`` is a prefix of
    ``workspace.invitation.new_user``, so a plain prefix match handed the
    plain invitation a variable literally named ``new_user.subject`` — a name
    with a dot in it, which Django resolves as an attribute lookup and can
    therefore never render. Harmless output, but it made every invitation pay
    for six extra translation lookups and report them as untranslated.

    ``extra_keys`` folds in a host's own copy registry
    (``STAPEL_NOTIFICATIONS["TEXT"]``) so a host-registered type — which has
    no entry in ``NOTIFICATION_KEYS`` at all — can have copy for the first
    time, not just a template.
    """
    prefix = f"notification.{notification_type}."
    longer = tuple(
        f"notification.{t}."
        for t in known_types
        if t != notification_type and t.startswith(f"{notification_type}.")
    )
    universe = list(NOTIFICATION_KEYS) + [k for k in extra_keys if k not in NOTIFICATION_KEYS]
    keys = [k for k in universe if k.startswith(prefix) and not (longer and k.startswith(longer))]
    keys.extend(k for k in universe if k.startswith(FOOTER_PREFIX))
    return keys
