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
