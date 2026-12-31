"""A failed Stripe lookup during a refund must leave a trace in the log."""

import asyncio
import logging
from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from app.services import BillingService, StripeClient


def test_failed_stripe_lookups_are_logged(caplog) -> None:
    service = BillingService.__new__(BillingService)
    service._logger = logging.getLogger("app.services")
    service.commit = AsyncMock()
    service.refund_repo = AsyncMock()
    stored = object()
    service.refund_repo.get_by_refund_id.side_effect = [None, stored]

    with (
        patch.object(StripeClient, "retrieve_refund", side_effect=RuntimeError("down")),
        patch.object(StripeClient, "retrieve_charge", side_effect=RuntimeError("down")),
    ):
        result = asyncio.run(
            service.process_refund(
                refund_id="re_1",
                charge_id="ch_1",
                amount=Decimal("1.00"),
                currency="USD",
                user_id=uuid4(),
                reason="test",
            )
        )

    assert result is stored
    assert "Refund re_1: Stripe lookup failed" in caplog.messages
    assert "Refund re_1: charge lookup failed" in caplog.messages
