import pytest
from fastapi import HTTPException
from app.ai import _ollama_endpoint

def test_ollama_endpoint_defaults_to_local_host(monkeypatch):
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    assert _ollama_endpoint() == "http://host.docker.internal:11434/api/chat"

def test_ollama_rejects_remote_model_hosts(monkeypatch):
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://api.example.com")
    with pytest.raises(HTTPException) as exc:
        _ollama_endpoint()
    assert exc.value.status_code == 503

def test_ollama_rejects_non_allowlisted_http_hosts(monkeypatch):
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://10.0.0.8:11434")
    with pytest.raises(HTTPException):
        _ollama_endpoint()
