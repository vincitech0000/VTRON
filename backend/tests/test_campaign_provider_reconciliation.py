from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.campaign_dispatch import DispatchBlocked
from app.campaign_provider_reconciliation import (
    ManualReconciliationInput,
    create_meta_correlation_token,
    verify_meta_correlation_token,
    list_dispatch_attempts,
    list_reconciliation_audit,
)


def test_meta_correlation_token_binds_tenant_dispatch_and_attempt():
    tenant, dispatch = uuid4(), uuid4()
    token = create_meta_correlation_token(tenant, dispatch, 3, "x" * 48)
    identity = verify_meta_correlation_token(token, tenant, "x" * 48)
    assert identity.dispatch_id == dispatch
    assert identity.attempt_number == 3
    assert identity.provider == "meta"
    with pytest.raises(DispatchBlocked):
        verify_meta_correlation_token(token, uuid4(), "x" * 48)
    with pytest.raises(DispatchBlocked):
        verify_meta_correlation_token(token[:-1] + ("0" if token[-1] != "0" else "1"), tenant, "x" * 48)


def test_meta_correlation_token_rejects_weak_secret_and_bad_attempt():
    with pytest.raises(DispatchBlocked):
        create_meta_correlation_token(uuid4(), uuid4(), 0, "short")


def test_manual_reconciliation_requires_evidence_and_message_id_for_acceptance():
    common = {
        "decision_id": str(uuid4()),
        "evidence_type": "provider_dashboard",
        "evidence_reference": "Meta Business Manager event details",
        "evidence_note": "Provider dashboard confirms this WAMID was accepted.",
    }
    accepted = ManualReconciliationInput(
        **common, decision="accepted", provider_message_id="wamid.abc123"
    )
    assert accepted.provider_message_id == "wamid.abc123"
    with pytest.raises(ValueError):
        ManualReconciliationInput(**common, decision="accepted")
    with pytest.raises(ValueError):
        ManualReconciliationInput(
            **common, decision="not_accepted", provider_message_id="wamid.abc123"
        )


def test_list_dispatch_attempts_remains_tenant_scoped_and_redacts_idempotency_key():
    tenant, dispatch = uuid4(), uuid4()
    row = SimpleNamespace(
        attempt_number=2, provider="meta", state="unknown",
        started_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        finished_at=None, provider_message_id=None, error_code="TimeoutError",
        idempotency_key="must-not-leak",
    )
    class Session:
        def execute(self, query, params):
            self.query, self.params = query, params
            return [row]
    session = Session()
    result = list_dispatch_attempts(session, tenant, dispatch, 25)
    assert "WHERE tenant_id=%s AND dispatch_id=%s LIMIT %s" in session.query
    assert session.params == (tenant, dispatch, 25)
    assert "idempotency_key" not in result["items"][0]


def test_audit_listing_is_tenant_scoped_and_includes_evidence_reference():
    tenant, dispatch = uuid4(), uuid4()
    row = SimpleNamespace(
        audit_id=uuid4(), attempt_number=1, actor_user_id=uuid4(),
        action="operator_reconciliation", before_state="unknown",
        after_state="accepted", provider="meta", provider_message_id="wamid.1",
        evidence_type="provider_dashboard", evidence_reference="case-123",
        evidence_note="Confirmed in provider console", provider_event_id=None,
        created_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    class Session:
        def execute(self, query, params):
            self.query, self.params = query, params
            return [row]
    session = Session()
    result = list_reconciliation_audit(session, tenant, dispatch)
    assert "WHERE tenant_id=%s AND dispatch_id=%s LIMIT %s" in session.query
    assert result["items"][0]["evidence_reference"] == "case-123"
