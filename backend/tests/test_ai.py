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


from types import SimpleNamespace
from uuid import uuid4

from app.ai import (
    ModelSettingsInput,
    _installed_models,
    _tenant_model,
    list_local_ollama_models,
    update_ai_settings,
)


def test_ollama_models_are_only_the_locally_installed_tags(monkeypatch):
    monkeypatch.setattr(
        "app.ai._ollama_request",
        lambda path, **kwargs: {
            "models": [
                {"name": "qwen2.5:7b"},
                {"name": "llama3.2:3b"},
                {"name": "qwen2.5:7b"},
                {"name": ""},
                None,
            ]
        },
    )
    assert _installed_models() == ["llama3.2:3b", "qwen2.5:7b"]


def test_tenant_selected_model_overrides_environment_default(monkeypatch):
    tenant_id = uuid4()
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5:7b")

    class Session:
        def execute(self, query, params):
            assert "ai_preferences_by_tenant" in query
            assert params == (tenant_id,)
            return SimpleNamespace(one=lambda: SimpleNamespace(model="llama3.2:3b"))

    assert _tenant_model(Session(), tenant_id) == "llama3.2:3b"


def test_workspace_model_setting_requires_preinstalled_local_model(monkeypatch):
    tenant_id, actor_id = uuid4(), uuid4()

    class Session:
        def __init__(self):
            self.calls = []

        def execute(self, query, params):
            self.calls.append((query, params))
            return None

    session = Session()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    monkeypatch.setattr("app.ai._installed_models", lambda: ["qwen2.5:7b"])
    with pytest.raises(HTTPException) as exc:
        update_ai_settings(
            ModelSettingsInput(model="mistral:latest"),
            request,
            user={"tenant_id": str(tenant_id), "user_id": str(actor_id), "role": "owner"},
        )
    assert exc.value.status_code == 422
    assert session.calls == []


def test_workspace_model_setting_is_owner_admin_only(monkeypatch):
    tenant_id, actor_id = uuid4(), uuid4()
    session = SimpleNamespace(execute=lambda *args, **kwargs: pytest.fail("must not write"))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cassandra_session=session)))
    with pytest.raises(HTTPException) as exc:
        update_ai_settings(
            ModelSettingsInput(model="qwen2.5:7b"),
            request,
            user={"tenant_id": str(tenant_id), "user_id": str(actor_id), "role": "agent"},
        )
    assert exc.value.status_code == 403
