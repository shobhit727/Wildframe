"""Notification service business logic."""

import json
import logging
from uuid import UUID

from app.channels import (
    CHANNELS,
    ChannelUnavailable,
    DeliveryError,
    deliver_with_retry,
    EmailQuotaTracker,
)
from app.core.settings import settings

# The truncation limits are imported from ``app.models``, not redeclared here:
# they are the same two numbers as the ``VARCHAR`` widths they have to fit into,
# and the columns are now built from these constants, so the two cannot drift
# apart. They used to be literals in both files with nothing tying them
# together -- raising these tenfold kept all 302 tests green and would have made
# every long title a ``StringDataRightTruncation`` 500 on send, which is exactly
# what the sanitiser's truncation exists to prevent.
from app.models import (
    MESSAGE_MAX_LENGTH,
    TITLE_MAX_LENGTH,
    NotificationPreference,
    utcnow_naive,
)
from app.repositories import NotificationRepository
from app.templates import sanitize_text

logger = logging.getLogger(__name__)

_EMAIL_QUOTA = EmailQuotaTracker(settings.EMAIL_DAILY_QUOTA)

_CHANNEL_PREF_ATTR = {
    "in-app": "in_app_enabled",
    "email": "email_enabled",
    "push": "push_enabled",
    "sms": "sms_enabled",
}


class NotificationService:
    """Business logic for notifications.

    Creates and sends them through the channels, retries failed channels, lists and marks them
    as read, deletes them (soft delete) and manages the user's channel preferences.
    Methods that change data commit the session themselves.
    """

    def __init__(
        self,
        notif_repo: NotificationRepository,
        quota_tracker: EmailQuotaTracker | None = None,
    ):
        """Takes the repository and an optional quota tracker. The shared module-level tracker is
        used when none is given.
        """
        self.notif_repo = notif_repo
        self._quota_tracker = quota_tracker if quota_tracker is not None else _EMAIL_QUOTA

    async def send_notification(
        self,
        user_id: UUID,
        title: str,
        message: str,
        channel: str = "in-app",
        event_id: UUID | None = None,
        channels: list[str] | None = None,
        email_address: str | None = None,
        template: str = "generic",
    ) -> dict:
        """Create and deliver a notification.

        Idempotent under duplicate domain events: re-sending with the same
        event_id returns the existing row without re-delivering. Preferences
        are enforced server-side: disabled channels are skipped. Channels are
        dispatched independently — one failing channel never drops the rest.
        """
        # Clean the title and the message first (unsafe content removed, length cut to the database
        # column size).
        title = sanitize_text(title, max_length=TITLE_MAX_LENGTH)
        message = sanitize_text(message, max_length=MESSAGE_MAX_LENGTH)
        requested = channels if channels else [channel]
        pref = await self.notif_repo.get_preference(user_id)
        # Keep only the channels the user has switched on.
        enabled = [name for name in requested if self._preference_allows(pref, name)]
        skipped = [name for name in requested if name not in enabled]
        primary_channel = enabled[0] if enabled else channel

        # If this event was already handled, return the old result instead of sending again.
        if event_id is not None:
            existing = await self.notif_repo.get_by_event_id(event_id)
            if existing is not None:
                return {"status": existing.delivery_status}

        # Nothing is allowed for this user, so there is nothing to send.
        if not enabled:
            return {"status": "skipped"}

        # Store the notification row first, so that a failed send can still be seen and retried.
        notif, created = await self.notif_repo.create(
            user_id, title, message, primary_channel, event_id
        )
        if not created:
            return {"status": notif.delivery_status}
        # Send through every allowed channel, then write down what happened to each one.
        outcomes = await self._dispatch(
            notif, enabled, email_address=email_address, template=template
        )
        outcomes.update({name: "skipped: preference disabled" for name in skipped})
        self._record_outcomes(notif, outcomes)
        # Commit the notification and its results together.
        await self.notif_repo.session.commit()

        return {"status": notif.delivery_status}

    async def retry_delivery(self, notification_id: UUID, user_id: UUID) -> dict | None:
        """Re-dispatch only the channels that previously failed.

        Returns None when the notification does not exist or belongs to
        another user. Never creates a duplicate row (idempotency key).
        """
        notif = await self.notif_repo.get_by_id(notification_id, user_id=user_id)
        if notif is None:
            return None
        if notif.delivery_status not in ("failed", "partial"):
            return {"status": notif.delivery_status}

        outcomes = self.notif_repo.parse_delivery_errors(notif)
        failed = [name for name, outcome in outcomes.items() if outcome.startswith("failed")]
        if not failed:
            return {"status": notif.delivery_status}

        pref = await self.notif_repo.get_preference(user_id)
        retryable = []
        for name in failed:
            if name == "email":
                # Recipient/template are not persisted; never silently retry a
                # different message or convert a failed email into a skip.
                continue
            if self._preference_allows(pref, name):
                retryable.append(name)
            else:
                outcomes[name] = "skipped: preference disabled"

        if retryable:
            new_outcomes = await self._dispatch(
                notif, retryable, email_address=None, template="generic"
            )
            outcomes.update(new_outcomes)

        self._record_outcomes(notif, outcomes)
        await self.notif_repo.session.commit()
        return {"status": notif.delivery_status}

    async def _dispatch(
        self,
        notif,
        channels: list[str],
        email_address: str | None,
        template: str,
    ) -> dict[str, str]:
        """Deliver to each channel, isolating failures per channel."""
        outcomes: dict[str, str] = {}
        for name in channels:
            chan = CHANNELS.get(name)
            if chan is None:
                outcomes[name] = "failed: unknown channel"
                continue

            # Email quota check (#319)
            if name == "email":
                provider = "smtp"  # Could be configurable per channel
                allowed, remaining, limit = self._quota_tracker.check_and_increment(provider)
                if not allowed:
                    outcomes[name] = f"failed: daily quota exceeded ({limit})"
                    logger.warning(
                        "email quota exceeded for provider %s (limit=%d)", provider, limit
                    )
                    continue

            recipient = email_address if name == "email" else None
            try:
                await deliver_with_retry(chan, notif, recipient=recipient, template=template)
                outcomes[name] = "sent"
            except ChannelUnavailable as exc:
                outcomes[name] = f"skipped: {exc}"
            except DeliveryError as exc:
                outcomes[name] = f"failed: {exc}"
                logger.warning(
                    "delivery to channel %s failed for notification %s: %s",
                    name,
                    notif.id,
                    exc,
                )
        return outcomes

    @staticmethod
    def _record_outcomes(notif, outcomes: dict[str, str]) -> None:
        """Writes the per-channel results as JSON into delivery_errors and sets the overall status:
        sent (all channels worked), partial (some worked), failed (none worked and one failed) or
        skipped.
        delivered_at is set the first time something is sent and cleared when nothing was.
        """
        notif.delivery_errors = json.dumps(outcomes)
        sent = sum(outcome == "sent" for outcome in outcomes.values())
        failed = any(outcome.startswith("failed") for outcome in outcomes.values())
        if sent:
            notif.delivery_status = "sent" if sent == len(outcomes) else "partial"
            if notif.delivered_at is None:
                notif.delivered_at = utcnow_naive()
        else:
            notif.delivery_status = "failed" if failed else "skipped"
            notif.delivered_at = None

    async def get_unread(self, user_id: UUID, limit: int | None = None, offset: int = 0):
        """Return unread notifications belonging to the user."""
        kwargs: dict = {}
        if limit is not None:
            kwargs["limit"] = limit
        if offset:
            kwargs["offset"] = offset
        return await self.notif_repo.get_unread(user_id, **kwargs)

    async def get_unread_count(self, user_id: UUID) -> int:
        """Return the number of unread notifications for the user."""
        return await self.notif_repo.count_unread(user_id)

    async def mark_as_read(self, notification_id: UUID, user_id: UUID) -> bool:
        """Mark one of the user's notifications as read."""
        marked = await self.notif_repo.mark_as_read(notification_id, user_id)
        if marked:
            await self.notif_repo.session.commit()
        return marked

    async def delete_notification(self, notification_id: UUID, user_id: UUID) -> bool:
        """Soft-delete one of the user's notifications."""
        deleted = await self.notif_repo.soft_delete(notification_id, user_id)
        if deleted:
            await self.notif_repo.session.commit()
        return deleted

    async def get_preferences(self, user_id: UUID) -> dict:
        pref = await self.notif_repo.get_preference(user_id)
        return self._pref_dict(pref)

    async def update_preferences(self, user_id: UUID, flags: dict) -> dict:
        pref = await self.notif_repo.update_preference(user_id, **flags)
        await self.notif_repo.session.commit()
        return self._pref_dict(pref)

    @staticmethod
    def _preference_allows(pref: NotificationPreference, channel: str) -> bool:
        attr = _CHANNEL_PREF_ATTR.get(channel)
        if attr is None:
            return True  # unknown channels fall through to dispatch validation
        return bool(getattr(pref, attr))

    @staticmethod
    def _pref_dict(pref: NotificationPreference) -> dict:
        """Turns a preference row into a plain dict with the four on/off switches."""
        return {
            "in_app_enabled": pref.in_app_enabled,
            "email_enabled": pref.email_enabled,
            "push_enabled": pref.push_enabled,
            "sms_enabled": pref.sms_enabled,
        }
