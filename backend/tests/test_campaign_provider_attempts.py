from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.campaign_dispatch import DispatchBlocked
from app.campaign_provider_attempts import (
    begin_provider_send_attempt,
    finish_provider_send_attempt,
)


class Session:
    def __init__(self, rows):
        self.rows = list(rows)
        self.calls = []

    def execute(self, query, params):
        self.calls.append((query, params))
        return SimpleNamespace(one=lambda: self.rows.pop(0))


def test_begin_attempt_persists_before_provider_call():
    tenant, dispatch = uuid4(), uuid4()
    session = Session([SimpleNamespace(applied=True)])
    attempt = begin_provider_send_attempt(
        session, tenant, dispatch, 1, "meta", "stable-key",
        datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    assert attempt.attempt_number == 1
    assert "INSERT INTO campaign_dispatch_attempts_by_dispatch" in session.calls[0][0]
    assert session.calls[0][1][5] == "started"


def test_existing_unknown_attempt_blocks_unsafe_retry():
    tenant, dispatch = uuid4(), uuid4()
    session = Session([
        SimpleNamespace(applied=False),
        SimpleNamespace(provider="telegram", idempotency_key="stable-key",
                        state="unknown", started_at=datetime.now(timezone.utc)),
    ])
    with pytest.raises(DispatchBlocked, match="reconciliation required"):
        begin_provider_send_attempt(session, tenant, dispatch, 1, "telegram", "stable-key")


def test_attempt_number_cannot_be_reused_with_different_provider_key():
    tenant, dispatch = uuid4(), uuid4()
    session = Session([
        SimpleNamespace(applied=False),
        SimpleNamespace(provider="meta", idempotency_key="other-key",
                        state="accepted", started_at=datetime.now(timezone.utc)),
    ])
    with pytest.raises(DispatchBlocked, match="Conflicting"):
        begin_provider_send_attempt(session, tenant, dispatch, 1, "meta", "stable-key")


def test_finish_attempt_is_compare_and_set_from_started_only():
    tenant, dispatch = uuid4(), uuid4()
    session = Session([SimpleNamespace(applied=True)])
    attempt = begin_provider_send_attempt(
        Session([SimpleNamespace(applied=True)]), tenant, dispatch, 2, "meta", "key"
    )
    assert finish_provider_send_attempt(
        session, attempt, "accepted", provider_message_id="wamid.123"
    )
    query, params = session.calls[0]
    assert "IF state=%s" in query
    assert params[-1] == "started"

def test_finish_attempt_accepts_same_wamid_when_meta_callback_won_race():
    tenant, dispatch = uuid4(), uuid4()
    attempt = begin_provider_send_attempt(
        Session([SimpleNamespace(applied=True)]), tenant, dispatch, 1, "meta", "key"
    )
    session = Session([
        SimpleNamespace(applied=False),
        SimpleNamespace(state="accepted", provider_message_id="wamid.race-1"),
    ])
    assert finish_provider_send_attempt(
        session, attempt, "accepted", provider_message_id="wamid.race-1"
    )
    assert len(session.calls) == 2
