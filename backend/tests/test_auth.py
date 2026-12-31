import os
import pytest
from app.auth import _hash, _check, _token, _decode

def test_password_hash_is_salted_and_verifiable():
    first = _hash("correct horse battery staple")
    second = _hash("correct horse battery staple")
    assert first != second
    assert _check("correct horse battery staple", first)
    assert not _check("wrong password", first)

def test_signed_token_round_trip(monkeypatch):
    monkeypatch.setenv("VYTRON_TOKEN_SECRET", "x" * 48)
    token = _token({"tid": "tenant", "uid": "user", "role": "owner", "email": "owner@example.com", "exp": 4102444800})
    assert _decode(token)["role"] == "owner"

def test_tampered_token_is_rejected(monkeypatch):
    monkeypatch.setenv("VYTRON_TOKEN_SECRET", "x" * 48)
    token = _token({"tid": "tenant", "uid": "user", "role": "owner", "email": "owner@example.com", "exp": 4102444800})
    with pytest.raises(Exception):
        _decode(token + "tampered")


class FakeAuthSMTP:
    def __init__(self, host, port, **kwargs):
        self.host, self.port, self.kwargs = host, port, kwargs
        self.tls = False
        self.login_args = None
        self.message = None
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def starttls(self, **kwargs): self.tls = True
    def login(self, username, password): self.login_args = (username, password)
    def send_message(self, message): self.message = message


def test_send_otp_uses_stalwart_implicit_tls_and_auth(monkeypatch):
    from app import auth
    instances = []
    def factory(host, port, **kwargs):
        item = FakeAuthSMTP(host, port, **kwargs)
        instances.append(item)
        return item
    monkeypatch.setenv("SMTP_HOST", "stalwart")
    monkeypatch.setenv("SMTP_PORT", "465")
    monkeypatch.setenv("SMTP_USE_SSL", "true")
    monkeypatch.setenv("SMTP_STARTTLS", "false")
    monkeypatch.setenv("SMTP_USERNAME", "otp@vtron.example")
    monkeypatch.setenv("SMTP_PASSWORD", "test-secret")
    monkeypatch.setenv("SMTP_FROM", "otp@vtron.example")
    monkeypatch.setattr(auth.smtplib, "SMTP_SSL", factory)
    auth._send_otp("user@example.test", "123456")
    assert instances[0].host == "stalwart"
    assert instances[0].port == 465
    assert instances[0].kwargs["context"] is not None
    assert instances[0].login_args == ("otp@vtron.example", "test-secret")
    assert instances[0].message["To"] == "user@example.test"
    assert "123456" in instances[0].message.get_content()


def test_send_otp_supports_starttls_submission(monkeypatch):
    from app import auth
    instances = []
    def factory(host, port, **kwargs):
        item = FakeAuthSMTP(host, port, **kwargs)
        instances.append(item)
        return item
    monkeypatch.setenv("SMTP_HOST", "stalwart")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USE_SSL", "false")
    monkeypatch.setenv("SMTP_STARTTLS", "true")
    monkeypatch.delenv("SMTP_USERNAME", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    monkeypatch.setattr(auth.smtplib, "SMTP", factory)
    auth._send_otp("user@example.test", "654321")
    assert instances[0].tls is True


def test_send_otp_rejects_conflicting_tls_modes(monkeypatch):
    from fastapi import HTTPException
    from app import auth
    monkeypatch.setenv("SMTP_HOST", "stalwart")
    monkeypatch.setenv("SMTP_USE_SSL", "true")
    monkeypatch.setenv("SMTP_STARTTLS", "true")
    with pytest.raises(HTTPException, match="cannot both"):
        auth._send_otp("user@example.test", "123456")


def test_send_otp_requires_username_and_password_together(monkeypatch):
    from fastapi import HTTPException
    from app import auth
    monkeypatch.setenv("SMTP_HOST", "stalwart")
    monkeypatch.setenv("SMTP_USE_SSL", "false")
    monkeypatch.setenv("SMTP_STARTTLS", "true")
    monkeypatch.setenv("SMTP_USERNAME", "otp-user")
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    with pytest.raises(HTTPException, match="configured together"):
        auth._send_otp("user@example.test", "123456")


def test_route_aware_rbac_limits_agent_writes_to_customer_work():
    from app.auth import role_can_access
    assert role_can_access("agent", "GET", "/v1/inbox/conversations")
    assert role_can_access("agent", "POST", "/v1/inbox/conversations/abc/messages")
    assert role_can_access("agent", "PATCH", "/v1/tasks/abc")
    assert not role_can_access("agent", "DELETE", "/v1/tasks/abc")
    assert not role_can_access("agent", "POST", "/v1/campaigns/abc/launch")
    assert not role_can_access("agent", "POST", "/v1/team/invitations")


def test_read_only_roles_can_end_their_own_session_and_change_password():
    from app.auth import role_can_access
    for role in ("agent", "viewer"):
        assert role_can_access(role, "POST", "/v1/auth/logout")
        assert role_can_access(role, "POST", "/v1/auth/password")


def test_manager_cannot_manage_workspace_access_or_provider_secrets():
    from app.auth import role_can_access
    assert role_can_access("manager", "POST", "/v1/tasks")
    assert not role_can_access("manager", "PATCH", "/v1/team/members/abc/role")
    assert not role_can_access("manager", "PUT", "/v1/campaign-providers/email")


def test_issue_stores_refresh_token_in_httponly_cookie(monkeypatch):
    from fastapi import Response
    from uuid import uuid4
    from app.auth import _issue
    monkeypatch.setenv("VYTRON_TOKEN_SECRET", "z" * 64)
    monkeypatch.setenv("VYTRON_MAIL_COOKIE_SECURE", "true")
    session = type("Session", (), {"execute": lambda self, query, params: None})()
    response = Response()
    result = _issue({
        "tenant_id": uuid4(), "user_id": uuid4(),
        "email": "user@example.test", "role": "owner",
    }, session, response)
    assert result["access_token"]
    assert "refresh_token" not in result
    cookie = response.headers["set-cookie"].lower()
    assert "vytron_refresh=" in cookie
    assert "httponly" in cookie
    assert "secure" in cookie
    assert "samesite=strict" in cookie


def test_refresh_origin_rejects_unapproved_frontend(monkeypatch):
    from fastapi import HTTPException
    from types import SimpleNamespace
    from app.auth import _validate_refresh_origin
    monkeypatch.setenv("VYTRON_CORS_ORIGINS", "https://app.example.com")
    with pytest.raises(HTTPException) as exc:
        _validate_refresh_origin(SimpleNamespace(headers={"origin":"https://evil.example"}))
    assert exc.value.status_code == 403


def test_remaining_refresh_session_ttl_is_bounded(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.auth import REFRESH_TOKEN_SECONDS, _remaining_session_ttl
    now=datetime(2026,12,31,tzinfo=timezone.utc)
    assert _remaining_session_ttl(now+timedelta(days=2),now) == 2*24*60*60
    assert _remaining_session_ttl(now-timedelta(seconds=1),now) == 0
    assert _remaining_session_ttl(now+timedelta(days=60),now) == REFRESH_TOKEN_SECONDS
