from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.campaign_dispatch import DispatchBlocked
from app import campaign_provider_reconciliation as reconciliation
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
    altered = token[:-1] + ("0" if token[-1] != "0" else "1")
    with pytest.raises(DispatchBlocked):
        verify_meta_correlation_token(altered, tenant, "x" * 48)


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


def test_manual_reconciliation_records_operator_evidence_and_never_retries(monkeypatch):
    tenant, dispatch, actor = uuid4(), uuid4(), uuid4()
    body = ManualReconciliationInput(
        decision_id=uuid4(), decision="not_accepted",
        evidence_type="provider_support_case",
        evidence_reference="SUPPORT-CASE-142",
        evidence_note="Provider support confirmed no message was accepted.",
    )
    transitions, projections, audits = [], [], []
    monkeypatch.setattr(reconciliation, "_get_attempt_provider", lambda *args: "meta")
    monkeypatch.setattr(
        reconciliation, "_transition_attempt",
        lambda *args: ("unknown", True),
    )
    monkeypatch.setattr(
        reconciliation, "_apply_dispatch_projection",
        lambda *args, **kwargs: projections.append((args, kwargs)),
    )
    monkeypatch.setattr(
        reconciliation, "_insert_audit",
        lambda session, **kwargs: audits.append(kwargs) or True,
    )
    result = reconciliation.reconcile_attempt_manually(
        object(), tenant, dispatch, 1, actor, body,
        datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    assert result["decision"] == "not_accepted"
    assert result["automatic_retry"] is False
    assert audits[0]["actor_user_id"] == actor
    assert audits[0]["evidence_reference"] == "SUPPORT-CASE-142"
    assert audits[0]["after_state"] == "not_accepted"
    assert projections[0][0][3] == "failed"


def test_manual_acceptance_requires_and_registers_provider_message_id(monkeypatch):
    tenant, dispatch, actor = uuid4(), uuid4(), uuid4()
    body = ManualReconciliationInput(
        decision_id=uuid4(), decision="accepted", provider_message_id="wamid.manual.1",
        evidence_type="provider_dashboard", evidence_reference="META-EVENT-1",
        evidence_note="Confirmed accepted in the provider delivery console.",
    )
    registrations, audits = [], []
    monkeypatch.setattr(reconciliation, "_get_attempt_provider", lambda *args: "meta")
    monkeypatch.setattr(reconciliation, "_transition_attempt", lambda *args: ("unknown", True))
    monkeypatch.setattr(reconciliation, "register_provider_message", lambda *args: registrations.append(args))
    monkeypatch.setattr(reconciliation, "_apply_dispatch_projection", lambda *args, **kwargs: None)
    monkeypatch.setattr(reconciliation, "_insert_audit", lambda session, **kwargs: audits.append(kwargs) or True)
    result = reconciliation.reconcile_attempt_manually(object(), tenant, dispatch, 1, actor, body)
    assert result["decision"] == "accepted"
    assert registrations[0][3] == "wamid.manual.1"
    assert audits[0]["evidence_type"] == "provider_dashboard"


def test_meta_status_callback_correlates_only_signed_dispatch_attempt(monkeypatch):
    tenant, dispatch = uuid4(), uuid4()
    token = create_meta_correlation_token(tenant, dispatch, 2, "s" * 48)
    event = SimpleNamespace(
        provider_event_id="event-1",
        provider_message_id="wamid.status.1",
        event_type="delivered",
        raw_payload={"status": {"biz_opaque_callback_data": token}},
    )
    transitions, registrations, projections, audits = [], [], [], []
    monkeypatch.setattr(reconciliation, "_get_attempt_provider", lambda *args: "meta")
    monkeypatch.setattr(
        reconciliation, "_transition_attempt",
        lambda *args, **kwargs: transitions.append((args, kwargs)) or ("unknown", True),
    )
    monkeypatch.setattr(
        reconciliation, "register_provider_message",
        lambda *args: registrations.append(args),
    )
    monkeypatch.setattr(
        reconciliation, "_apply_dispatch_projection",
        lambda *args, **kwargs: projections.append((args, kwargs)),
    )
    monkeypatch.setattr(
        reconciliation, "_insert_audit",
        lambda session, **kwargs: audits.append(kwargs) or True,
    )
    result = reconciliation.correlate_meta_delivery_event(
        object(), tenant, event, "s" * 48,
        datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    assert result["correlated"] is True
    assert result["dispatch_id"] == str(dispatch)
    assert result["attempt_number"] == 2
    assert registrations[0][3] == "wamid.status.1"
    assert projections[0][0][3] == "delivered"
    assert projections[0][1]["allow_verified_callback_correction"] is True
    assert audits[0]["evidence_type"] == "signed_meta_status_callback"


def test_meta_callback_without_opaque_token_is_not_guessed_or_correlated():
    event = SimpleNamespace(
        provider_event_id="event-2", provider_message_id="wamid.no-token",
        event_type="sent", raw_payload={"status": {"id": "wamid.no-token"}},
    )
    result = reconciliation.correlate_meta_delivery_event(
        object(), uuid4(), event, "s" * 48
    )
    assert result == {"correlated": False, "reason": "missing_correlation_token"}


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


def test_manual_reconciliation_rejects_padded_provider_message_id():
    with pytest.raises(ValueError):
        ManualReconciliationInput(
            decision_id=uuid4(),
            decision="accepted",
            evidence_type="provider_dashboard",
            evidence_reference="META-123",
            evidence_note="Provider confirmed this message was accepted.",
            provider_message_id=" wamid.padded ",
        )


def test_verified_meta_callback_can_correct_prior_operator_rejection(monkeypatch):
    tenant, dispatch = uuid4(), uuid4()
    token = create_meta_correlation_token(tenant, dispatch, 1, "z" * 48)
    event = SimpleNamespace(
        provider_event_id="event-correction",
        provider_message_id="wamid.corrected",
        event_type="sent",
        raw_payload={"status": {"biz_opaque_callback_data": token}},
    )
    transitions, registrations, projections, audits = [], [], [], []
    monkeypatch.setattr(reconciliation, "_get_attempt_provider", lambda *args: "meta-whatsapp")
    monkeypatch.setattr(
        reconciliation, "_transition_attempt",
        lambda *args, **kwargs: transitions.append((args, kwargs)) or ("rejected", True),
    )
    monkeypatch.setattr(
        reconciliation, "register_provider_message",
        lambda *args: registrations.append(args),
    )
    monkeypatch.setattr(
        reconciliation, "_apply_dispatch_projection",
        lambda *args, **kwargs: projections.append((args, kwargs)),
    )
    monkeypatch.setattr(
        reconciliation, "_insert_audit",
        lambda session, **kwargs: audits.append(kwargs) or True,
    )
    result = reconciliation.correlate_meta_delivery_event(
        object(), tenant, event, "z" * 48,
        datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    assert result["projection_status"] == "sent"
    assert transitions[0][1]["allow_verified_provider_correction"] is True
    assert registrations[0][2] == "meta-whatsapp"
    assert registrations[0][3] == "wamid.corrected"
    assert projections[0][1]["allow_verified_callback_correction"] is True
    assert audits[0]["before_state"] == "rejected"
    assert audits[0]["action"] == "meta_callback_corrected_operator_rejection"
    assert audits[0]["provider"] == "meta-whatsapp"


def test_manual_operator_path_cannot_override_a_rejected_attempt():
    class Session:
        def execute(self, query, params):
            return SimpleNamespace(one=lambda: SimpleNamespace(
                provider="meta", state="rejected", provider_message_id=None
            ))
    with pytest.raises(DispatchBlocked, match="Only started or unknown"):
        reconciliation._transition_attempt(
            Session(), uuid4(), uuid4(), 1, "meta", "accepted", "wamid.1",
            datetime(2027, 1, 1, tzinfo=timezone.utc),
        )
