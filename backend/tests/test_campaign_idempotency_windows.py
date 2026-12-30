from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.campaign_dispatch import DispatchBlocked
from app.campaign_idempotency_windows import (
    IdempotencyWindowExpired,
    reserve_provider_idempotency_window,
)


class Session:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.calls = []

    def execute(self, query, params=None):
        self.calls.append((query, params))
        return SimpleNamespace(one=lambda: next(self.rows, None))


def test_first_provider_attempt_persists_idempotency_window():
    tenant, dispatch = uuid4(), uuid4()
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    session = Session([SimpleNamespace(applied=True)])
    window = reserve_provider_idempotency_window(
        session, tenant, dispatch, "resend", "stable-key", 86400, now
    )
    assert window.created is True
    assert window.first_attempt_at == now
    assert window.expires_at == now + timedelta(hours=24)
    assert "IF NOT EXISTS" in session.calls[0][0]
    assert session.calls[0][1][0:4] == (tenant, dispatch, "resend", "stable-key")


def test_retry_reuses_original_provider_window_and_key():
    tenant, dispatch = uuid4(), uuid4()
    first = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    retry = first + timedelta(hours=3)
    session = Session([
        SimpleNamespace(applied=False),
        SimpleNamespace(
            provider="resend", idempotency_key="stable-key",
            first_attempt_at=first, window_seconds=86400,
        ),
    ])
    window = reserve_provider_idempotency_window(
        session, tenant, dispatch, "resend", "stable-key", 86400, retry
    )
    assert window.created is False
    assert window.first_attempt_at == first
    assert window.expires_at == first + timedelta(hours=24)
    assert len(session.calls) == 2


def test_retry_after_provider_window_expiry_is_blocked():
    tenant, dispatch = uuid4(), uuid4()
    first = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
    now = first + timedelta(hours=24)
    session = Session([
        SimpleNamespace(applied=False),
        SimpleNamespace(
            provider="resend", idempotency_key="stable-key",
            first_attempt_at=first, window_seconds=86400,
        ),
    ])
    with pytest.raises(IdempotencyWindowExpired, match="manual reconciliation"):
        reserve_provider_idempotency_window(
            session, tenant, dispatch, "resend", "stable-key", 86400, now
        )


@pytest.mark.parametrize(
    "provider,key,window",
    [
        ("", "stable-key", 86400),
        ("resend", "", 86400),
        ("resend", "stable-key", 0),
        ("resend", "stable-key", 8 * 24 * 60 * 60),
    ],
)
def test_invalid_provider_idempotency_contract_is_rejected(provider, key, window):
    with pytest.raises(DispatchBlocked):
        reserve_provider_idempotency_window(
            Session([]), uuid4(), uuid4(), provider, key, window
        )


def test_provider_or_key_change_is_blocked():
    tenant, dispatch = uuid4(), uuid4()
    first = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    session = Session([
        SimpleNamespace(applied=False),
        SimpleNamespace(
            provider="resend", idempotency_key="old-key",
            first_attempt_at=first, window_seconds=86400,
        ),
    ])
    with pytest.raises(DispatchBlocked, match="identity changed"):
        reserve_provider_idempotency_window(
            session, tenant, dispatch, "another-provider", "new-key", 86400, first
        )
