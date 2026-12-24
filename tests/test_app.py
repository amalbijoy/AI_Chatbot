import importlib
import json
import subprocess
import sys
import types
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent

LLM_ENV_VARS = (
    "LLM_PROVIDER",
    "LLM_MODEL",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "EMERGENT_LLM_KEY",
)


class FakeDeleteResult:
    def __init__(self, deleted_count: int):
        self.deleted_count = deleted_count


class FakeCursor:
    def __init__(self, docs, projection=None):
        self._docs = [deepcopy(d) for d in docs]
        self._projection = projection
        self._sort_spec = None

    def sort(self, key_or_list, direction=None):
        if isinstance(key_or_list, str):
            self._sort_spec = [(key_or_list, direction or 1)]
        else:
            self._sort_spec = list(key_or_list)
        return self

    async def to_list(self, length):
        docs = list(self._docs)
        if self._sort_spec:
            for field, direction in reversed(self._sort_spec):
                docs.sort(key=lambda d: d.get(field, ""), reverse=(direction < 0))
        if length is not None:
            docs = docs[:length]
        if self._projection and self._projection.get("_id") == 0:
            for doc in docs:
                doc.pop("_id", None)
        return docs


class FakeCollection:
    def __init__(self):
        self.docs = []
        self._next_id = 1

    async def insert_one(self, doc):
        stored = deepcopy(doc)
        if "_id" not in stored:
            stored["_id"] = self._next_id
            self._next_id += 1
        self.docs.append(stored)
        return stored

    async def find_one(self, query, projection=None):
        for doc in self.docs:
            if all(doc.get(k) == v for k, v in query.items()):
                result = deepcopy(doc)
                if projection and projection.get("_id") == 0:
                    result.pop("_id", None)
                return result
        return None

    def find(self, query, projection=None):
        matches = [
            doc for doc in self.docs if all(doc.get(k) == v for k, v in query.items())
        ]
        return FakeCursor(matches, projection)

    async def update_one(self, query, update):
        for doc in self.docs:
            if all(doc.get(k) == v for k, v in query.items()):
                if "$set" in update:
                    doc.update(deepcopy(update["$set"]))
                return True
        return False

    async def delete_one(self, query):
        for idx, doc in enumerate(self.docs):
            if all(doc.get(k) == v for k, v in query.items()):
                del self.docs[idx]
                return FakeDeleteResult(1)
        return FakeDeleteResult(0)

    async def delete_many(self, query):
        before = len(self.docs)
        self.docs = [
            doc
            for doc in self.docs
            if not all(doc.get(k) == v for k, v in query.items())
        ]
        return FakeDeleteResult(before - len(self.docs))


class FakeDB:
    def __init__(self):
        self.status_checks = FakeCollection()
        self.chat_sessions = FakeCollection()
        self.chat_messages = FakeCollection()


def _clear_llm_env(monkeypatch):
    for var in LLM_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def _block_module(monkeypatch, *module_names):
    for name in module_names:
        monkeypatch.setitem(sys.modules, name, None)


def _install_fake_emergent(monkeypatch, responder):
    pkg = types.ModuleType("emergentintegrations")
    llm_pkg = types.ModuleType("emergentintegrations.llm")
    chat_mod = types.ModuleType("emergentintegrations.llm.chat")

    class FakeUserMessage:
        def __init__(self, text):
            self.text = text

    class FakeLlmChat:
        def __init__(self, api_key, session_id, system_message):
            self.api_key = api_key
            self.session_id = session_id
            self.system_message = system_message
            self.provider = None
            self.model = None

        def with_model(self, provider, model):
            self.provider = provider
            self.model = model
            return self

        async def send_message(self, user_message):
            return responder(self, user_message)

    chat_mod.LlmChat = FakeLlmChat
    chat_mod.UserMessage = FakeUserMessage
    monkeypatch.setitem(sys.modules, "emergentintegrations", pkg)
    monkeypatch.setitem(sys.modules, "emergentintegrations.llm", llm_pkg)
    monkeypatch.setitem(sys.modules, "emergentintegrations.llm.chat", chat_mod)


def _install_fake_anthropic(monkeypatch, responder):
    calls = []
    fake_mod = types.ModuleType("anthropic")

    class FakeMessagesAPI:
        def __init__(self, owner):
            self._owner = owner

        async def create(self, **kwargs):
            record = {
                "api_key": self._owner.api_key,
                "timeout": self._owner.timeout,
                "kwargs": deepcopy(kwargs),
                "closed": False,
            }
            calls.append(record)
            self._owner._record = record
            return responder(record)

    class FakeAsyncAnthropic:
        def __init__(self, api_key, timeout=None):
            self.api_key = api_key
            self.timeout = timeout
            self._record = None
            self.messages = FakeMessagesAPI(self)

        async def close(self):
            if self._record is not None:
                self._record["closed"] = True

    fake_mod.AsyncAnthropic = FakeAsyncAnthropic
    monkeypatch.setitem(sys.modules, "anthropic", fake_mod)
    return calls


def _install_fake_openai_httpx(monkeypatch, response_factory):
    calls = []

    class FakeAsyncClient:
        def __init__(self, timeout=None):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, headers=None, json=None):
            record = {
                "url": url,
                "headers": dict(headers or {}),
                "json": deepcopy(json),
                "timeout": self.timeout,
            }
            calls.append(record)
            return response_factory(record)

    import backend.llm_client as llm_client

    monkeypatch.setattr(llm_client.httpx, "AsyncClient", FakeAsyncClient)
    return calls


def _load_backend(
    monkeypatch,
    cors_origins="http://localhost:8501",
    *,
    llm_provider=None,
    llm_model=None,
    anthropic_key=None,
    openai_key=None,
    openai_base_url=None,
    emergent_key="test-emergent-key",
    install_emergent=True,
    emergent_responder=None,
):
    calls = []

    def default_responder(chat_obj, user_message):
        calls.append(
            {
                "api_key": chat_obj.api_key,
                "session_id": chat_obj.session_id,
                "provider": chat_obj.provider,
                "model": chat_obj.model,
                "system_message": chat_obj.system_message,
                "prompt": user_message.text,
            }
        )
        return "Mocked reply"

    if install_emergent:
        _install_fake_emergent(monkeypatch, emergent_responder or default_responder)
    else:
        _block_module(
            monkeypatch,
            "emergentintegrations",
            "emergentintegrations.llm",
            "emergentintegrations.llm.chat",
        )

    _clear_llm_env(monkeypatch)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *_, **__: False)
    monkeypatch.setenv("MONGO_URL", "mongodb://localhost:27017")
    monkeypatch.setenv("DB_NAME", "ai_chatbot_test")
    monkeypatch.setenv("CORS_ORIGINS", cors_origins)

    if llm_provider is not None:
        monkeypatch.setenv("LLM_PROVIDER", llm_provider)
    if llm_model is not None:
        monkeypatch.setenv("LLM_MODEL", llm_model)
    if anthropic_key is not None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", anthropic_key)
    if openai_key is not None:
        monkeypatch.setenv("OPENAI_API_KEY", openai_key)
    if openai_base_url is not None:
        monkeypatch.setenv("OPENAI_BASE_URL", openai_base_url)
    if emergent_key is not None:
        monkeypatch.setenv("EMERGENT_LLM_KEY", emergent_key)

    sys.modules.pop("backend.server", None)
    server = importlib.import_module("backend.server")
    fake_db = FakeDB()
    fake_client = MagicMock()
    monkeypatch.setattr(server, "db", fake_db)
    monkeypatch.setattr(server, "client", fake_client)
    return server, fake_db, fake_client, calls


# ---------------------------------------------------------------------------
# Backend startup, CORS, health, and status checks
# ---------------------------------------------------------------------------


def test_backend_imports_without_emergentintegrations(monkeypatch):
    server, _, _, _ = _load_backend(
        monkeypatch,
        emergent_key=None,
        anthropic_key="test-anthropic-key",
        install_emergent=False,
    )
    with TestClient(server.app) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        assert resp.json() == {
            "status": "ok",
            "provider": "anthropic",
            "model": "claude-sonnet-4-5-20250929",
        }


def test_backend_requires_mongo_env_vars(monkeypatch):
    _block_module(
        monkeypatch,
        "emergentintegrations",
        "emergentintegrations.llm",
        "emergentintegrations.llm.chat",
    )
    _clear_llm_env(monkeypatch)
    monkeypatch.delenv("MONGO_URL", raising=False)
    monkeypatch.delenv("DB_NAME", raising=False)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *_, **__: False)
    sys.modules.pop("backend.server", None)

    with pytest.raises(RuntimeError, match="MONGO_URL and DB_NAME"):
        importlib.import_module("backend.server")


def test_cors_wildcard_disables_credentials(monkeypatch):
    server, _, _, _ = _load_backend(monkeypatch, cors_origins=" * , ")
    cors_mw = next(
        m for m in server.app.user_middleware if "CORSMiddleware" in str(m.cls)
    )
    assert cors_mw.kwargs["allow_origins"] == ["*"]
    assert cors_mw.kwargs["allow_credentials"] is False

    with TestClient(server.app) as client:
        resp = client.options(
            "/api/chat",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert resp.headers.get("access-control-allow-credentials") != "true"


def test_lifespan_closes_db_client(monkeypatch):
    server, _, fake_client, _ = _load_backend(monkeypatch)
    with TestClient(server.app) as client:
        resp = client.get("/api/")
        assert resp.status_code == 200
        assert resp.json() == {"message": "Hello World"}
        fake_client.close.assert_not_called()
    fake_client.close.assert_called_once()


def test_health_endpoint_reports_active_provider_and_leaks_zero_secrets(monkeypatch):
    server, _, _, _ = _load_backend(
        monkeypatch,
        emergent_key=None,
        install_emergent=False,
    )
    monkeypatch.setenv("MONGO_URL", "mongodb://admin:super-secret-db-pass@db.internal/app")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://private-gateway.internal/v1")

    with TestClient(server.app) as client:
        # Unconfigured auto mode
        unconfigured = client.get("/api/health")
        assert unconfigured.status_code == 200
        assert unconfigured.json() == {"status": "ok", "provider": None, "model": None}

        # Anthropic key present in auto mode
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-secret-anthropic-token-999")
        monkeypatch.setenv("OPENAI_API_KEY", "test-secret-openai-token-888")
        monkeypatch.setenv("EMERGENT_LLM_KEY", "test-secret-emergent-token-777")
        anth = client.get("/api/health")
        assert anth.status_code == 200
        assert set(anth.json().keys()) == {"status", "provider", "model"}
        assert anth.json() == {
            "status": "ok",
            "provider": "anthropic",
            "model": "claude-sonnet-4-5-20250929",
        }
        for secret in (
            "test-secret-anthropic-token-999",
            "test-secret-openai-token-888",
            "test-secret-emergent-token-777",
            "super-secret-db-pass",
            "private-gateway.internal",
            "mongodb://",
        ):
            assert secret not in anth.text

        # Explicit provider + custom model override
        monkeypatch.setenv("LLM_PROVIDER", "openai")
        monkeypatch.setenv("LLM_MODEL", "gpt-4.1-mini")
        oai = client.get("/api/health")
        assert oai.status_code == 200
        assert oai.json() == {
            "status": "ok",
            "provider": "openai",
            "model": "gpt-4.1-mini",
        }

        # Unsupported provider returns None provider without crashing
        monkeypatch.setenv("LLM_PROVIDER", "unsupported-vendor")
        monkeypatch.delenv("LLM_MODEL", raising=False)
        bad = client.get("/api/health")
        assert bad.status_code == 200
        assert bad.json() == {"status": "ok", "provider": None, "model": None}


def test_status_validation_z_timestamps_and_newest_first_ordering(monkeypatch):
    server, fake_db, _, _ = _load_backend(monkeypatch)
    fake_db.status_checks.docs.extend(
        [
            {
                "_id": 1,
                "id": "s-oldest",
                "client_name": "oldest",
                "timestamp": "2026-01-01T10:00:00Z",
            },
            {
                "_id": 2,
                "id": "s-middle",
                "client_name": "middle",
                "timestamp": "2026-02-05T16:30:00Z",
            },
        ]
    )
    with TestClient(server.app) as client:
        assert client.post("/api/status", json={"client_name": "   "}).status_code == 422
        assert (
            client.post("/api/status", json={"client_name": "x" * 201}).status_code == 422
        )
        created = client.post("/api/status", json={"client_name": "  alice  "})
        assert created.status_code == 200
        assert created.json()["client_name"] == "alice"

        listed = client.get("/api/status")
        assert listed.status_code == 200
        items = listed.json()
        assert len(items) == 3
        assert [item["client_name"] for item in items] == ["alice", "middle", "oldest"]


# ---------------------------------------------------------------------------
# Multi-provider LLM client & config resolution
# ---------------------------------------------------------------------------


def test_llm_config_auto_priority_and_repr_hides_api_key(monkeypatch):
    import backend.llm_client as llm_client

    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-anth")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-openai")
    monkeypatch.setenv("EMERGENT_LLM_KEY", "test-key-emergent")

    cfg1 = llm_client.resolve_llm_config()
    assert cfg1.provider == "anthropic"
    assert cfg1.model == "claude-sonnet-4-5-20250929"
    assert "test-key-anth" not in repr(cfg1)

    monkeypatch.delenv("ANTHROPIC_API_KEY")
    cfg2 = llm_client.resolve_llm_config()
    assert cfg2.provider == "openai"
    assert cfg2.model == "gpt-4o-mini"
    assert cfg2.openai_base_url == "https://api.openai.com/v1"
    assert "test-key-openai" not in repr(cfg2)

    monkeypatch.delenv("OPENAI_API_KEY")
    cfg3 = llm_client.resolve_llm_config()
    assert cfg3.provider == "emergent"
    assert cfg3.model == "claude-sonnet-4-5-20250929"
    assert "test-key-emergent" not in repr(cfg3)

    monkeypatch.setenv("LLM_MODEL", "custom-model-v1")
    cfg4 = llm_client.resolve_llm_config()
    assert cfg4.model == "custom-model-v1"


def test_anthropic_provider_structured_messages_normalization_and_close(monkeypatch):
    server, fake_db, _, _ = _load_backend(
        monkeypatch,
        llm_provider="anthropic",
        llm_model="claude-custom-model",
        anthropic_key="test-anthropic-secret",
        emergent_key=None,
        install_emergent=False,
    )

    def responder(_record):
        return types.SimpleNamespace(
            content=[
                types.SimpleNamespace(type="thinking", text="ignored"),
                types.SimpleNamespace(type="text", text="Hello "),
                {"type": "text", "text": "from Anthropic!"},
            ]
        )

    anth_calls = _install_fake_anthropic(monkeypatch, responder)

    with TestClient(server.app) as client:
        session = client.post("/api/chat/sessions").json()
        sid = session["session_id"]
        # Seed awkward history: leading assistant turn + consecutive user turns + blank item
        fake_db.chat_messages.docs.extend(
            [
                {
                    "_id": 1,
                    "id": "m1",
                    "session_id": sid,
                    "role": "assistant",
                    "content": "leading assistant should drop",
                    "timestamp": "2026-01-01T00:00:01+00:00",
                },
                {
                    "_id": 2,
                    "id": "m2",
                    "session_id": sid,
                    "role": "user",
                    "content": "first user",
                    "timestamp": "2026-01-01T00:00:02+00:00",
                },
                {
                    "_id": 3,
                    "id": "m3",
                    "session_id": sid,
                    "role": "user",
                    "content": "second user",
                    "timestamp": "2026-01-01T00:00:03+00:00",
                },
                {
                    "_id": 4,
                    "id": "m4",
                    "session_id": sid,
                    "role": "assistant",
                    "content": "   ",
                    "timestamp": "2026-01-01T00:00:04+00:00",
                },
                {
                    "_id": 5,
                    "id": "m5",
                    "session_id": sid,
                    "role": "assistant",
                    "content": "assistant reply",
                    "timestamp": "2026-01-01T00:00:05+00:00",
                },
            ]
        )
        fake_db.chat_messages._next_id = 6

        resp = client.post("/api/chat", json={"message": "latest turn", "session_id": sid})
        assert resp.status_code == 200
        assert resp.json()["assistant_message"] == "Hello from Anthropic!"

        assert len(anth_calls) == 1
        call = anth_calls[0]
        assert call["api_key"] == "test-anthropic-secret"
        assert call["closed"] is True
        assert call["kwargs"]["model"] == "claude-custom-model"
        assert call["kwargs"]["system"]
        assert call["kwargs"]["messages"] == [
            {"role": "user", "content": "first user\n\nsecond user"},
            {"role": "assistant", "content": "assistant reply"},
            {"role": "user", "content": "latest turn"},
        ]


def test_anthropic_blank_reply_and_missing_package_leave_no_db_writes(monkeypatch):
    # Blank text block reply from Anthropic -> 500 without DB writes
    server, fake_db, _, _ = _load_backend(
        monkeypatch,
        llm_provider="anthropic",
        anthropic_key="test-anthropic-secret",
        emergent_key=None,
        install_emergent=False,
    )
    _install_fake_anthropic(
        monkeypatch,
        lambda _rec: types.SimpleNamespace(
            content=[types.SimpleNamespace(type="text", text="   \n  ")]
        ),
    )
    with TestClient(server.app) as client:
        resp = client.post("/api/chat", json={"message": "hello"})
        assert resp.status_code == 500
        assert resp.json()["detail"] == "Internal server error"
        assert fake_db.chat_sessions.docs == []
        assert fake_db.chat_messages.docs == []

    # Missing anthropic package -> clean config error without DB writes
    _block_module(monkeypatch, "anthropic")
    with TestClient(server.app) as client:
        resp2 = client.post("/api/chat", json={"message": "hello"})
        assert resp2.status_code == 500
        assert "anthropic" in resp2.json()["detail"].lower()
        assert "test-anthropic-secret" not in resp2.text
        assert fake_db.chat_sessions.docs == []
        assert fake_db.chat_messages.docs == []


def test_openai_provider_with_custom_base_url_and_multipart_content(monkeypatch):
    server, fake_db, _, _ = _load_backend(
        monkeypatch,
        llm_provider="openai",
        llm_model="llama-3.3-70b",
        openai_key="test-openai-secret",
        openai_base_url="https://compat.example.com/v1/",
        emergent_key=None,
        install_emergent=False,
    )

    class FakeHttpResponse:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    oai_calls = _install_fake_openai_httpx(
        monkeypatch,
        lambda _rec: FakeHttpResponse(
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": [
                                {"type": "text", "text": "OpenAI "},
                                {"type": "text", "text": "compatible reply"},
                            ],
                        }
                    }
                ]
            }
        ),
    )

    with TestClient(server.app) as client:
        resp = client.post("/api/chat", json={"message": "Explain decorators"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["assistant_message"] == "OpenAI compatible reply"

        assert len(oai_calls) == 1
        call = oai_calls[0]
        assert call["url"] == "https://compat.example.com/v1/chat/completions"
        assert call["headers"]["Authorization"] == "Bearer test-openai-secret"
        assert call["json"]["model"] == "llama-3.3-70b"
        assert call["json"]["messages"][0]["role"] == "system"
        assert call["json"]["messages"][-1] == {
            "role": "user",
            "content": "Explain decorators",
        }
        assert len(fake_db.chat_sessions.docs) == 1
        assert len(fake_db.chat_messages.docs) == 2


def test_openai_blank_or_missing_choices_leaves_no_partial_writes(monkeypatch):
    server, fake_db, _, _ = _load_backend(
        monkeypatch,
        llm_provider="openai",
        openai_key="test-openai-secret",
        emergent_key=None,
        install_emergent=False,
    )

    class FakeHttpResponse:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    for payload in (
        {"choices": []},
        {"choices": [{"message": {"role": "assistant", "content": "   "}}]},
    ):
        _install_fake_openai_httpx(
            monkeypatch, lambda _rec, p=payload: FakeHttpResponse(p)
        )
        with TestClient(server.app) as client:
            resp = client.post("/api/chat", json={"message": "hello"})
            assert resp.status_code == 500
            assert resp.json()["detail"] == "Internal server error"
            assert fake_db.chat_sessions.docs == []
            assert fake_db.chat_messages.docs == []


def test_openai_invalid_base_url_fails_before_db_writes(monkeypatch):
    server, fake_db, _, _ = _load_backend(
        monkeypatch,
        llm_provider="openai",
        openai_key="test-openai-secret",
        openai_base_url="ftp://bad-scheme.example",
        emergent_key=None,
        install_emergent=False,
    )
    with TestClient(server.app) as client:
        resp = client.post("/api/chat", json={"message": "hello"})
        assert resp.status_code == 500
        assert "OPENAI_BASE_URL" in resp.json()["detail"]
        assert fake_db.chat_sessions.docs == []
        assert fake_db.chat_messages.docs == []


def test_emergent_missing_package_returns_clean_error_without_db_writes(monkeypatch):
    server, fake_db, _, _ = _load_backend(
        monkeypatch,
        llm_provider="emergent",
        emergent_key="test-emergent-secret-do-not-leak",
        install_emergent=False,
    )
    with TestClient(server.app) as client:
        # New session request -> no orphan session or messages
        resp = client.post("/api/chat", json={"message": "hello emergent"})
        assert resp.status_code == 500
        assert "emergentintegrations" in resp.json()["detail"]
        assert "test-emergent-secret-do-not-leak" not in resp.text
        assert fake_db.chat_sessions.docs == []
        assert fake_db.chat_messages.docs == []

        # Existing session -> title unchanged, no orphan user message
        session = client.post("/api/chat/sessions").json()
        resp2 = client.post(
            "/api/chat",
            json={"message": "hello existing", "session_id": session["session_id"]},
        )
        assert resp2.status_code == 500
        assert "emergentintegrations" in resp2.json()["detail"]
        assert fake_db.chat_messages.docs == []
        assert fake_db.chat_sessions.docs[0]["title"] == "New Chat"


def test_missing_api_key_and_unsupported_provider_prevent_db_writes(monkeypatch):
    server, fake_db, _, calls = _load_backend(
        monkeypatch,
        emergent_key="   ",
        install_emergent=False,
    )
    with TestClient(server.app) as client:
        # Validation checks on POST /api/chat
        assert client.post("/api/chat", json={"message": "   "}).status_code == 422
        assert client.post("/api/chat", json={"message": "a" * 10001}).status_code == 422
        for bad_id in ["   ", "../evil", "a/b", "a?x=1", "bad.id", "a" * 101]:
            assert (
                client.post(
                    "/api/chat", json={"message": "hi", "session_id": bad_id}
                ).status_code
                == 422
            )

        # Auto mode with no keys
        resp = client.post("/api/chat", json={"message": "hi"})
        assert resp.status_code == 500
        assert resp.json()["detail"] == "API key not configured"
        assert fake_db.chat_sessions.docs == []
        assert fake_db.chat_messages.docs == []
        assert calls == []

        # Explicit anthropic without ANTHROPIC_API_KEY (even if OPENAI_API_KEY is set)
        monkeypatch.setenv("LLM_PROVIDER", "anthropic")
        monkeypatch.setenv("OPENAI_API_KEY", "test-openai-only")
        resp_anth = client.post("/api/chat", json={"message": "hi"})
        assert resp_anth.status_code == 500
        assert resp_anth.json()["detail"] == "API key not configured"

        # Unsupported provider
        monkeypatch.setenv("LLM_PROVIDER", "mystery")
        resp_bad = client.post("/api/chat", json={"message": "hi"})
        assert resp_bad.status_code == 500
        assert resp_bad.json()["detail"] == "Unsupported LLM provider configured"
        assert fake_db.chat_sessions.docs == []
        assert fake_db.chat_messages.docs == []


def test_chat_unknown_session_returns_404_without_orphans(monkeypatch):
    server, fake_db, _, calls = _load_backend(monkeypatch)
    with TestClient(server.app) as client:
        resp = client.post(
            "/api/chat", json={"message": "hello", "session_id": "missing-session_1"}
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Session not found"
        assert fake_db.chat_messages.docs == []
        assert calls == []


@pytest.mark.parametrize(
    "bad_reply",
    [None, "", "   \n\t  ", 12345],
)
def test_chat_blank_or_non_string_reply_leaves_no_partial_writes(monkeypatch, bad_reply):
    server, fake_db, _, _ = _load_backend(
        monkeypatch,
        emergent_responder=lambda *_: bad_reply,
    )
    with TestClient(server.app) as client:
        # Without session_id -> no session and no messages written
        resp = client.post("/api/chat", json={"message": "hello"})
        assert resp.status_code == 500
        assert resp.json()["detail"] == "Internal server error"
        assert fake_db.chat_sessions.docs == []
        assert fake_db.chat_messages.docs == []

        # Into existing "New Chat" session -> no messages written and title untouched
        session = client.post("/api/chat/sessions").json()
        resp2 = client.post(
            "/api/chat",
            json={"message": "first question", "session_id": session["session_id"]},
        )
        assert resp2.status_code == 500
        assert resp2.json()["detail"] == "Internal server error"
        assert fake_db.chat_messages.docs == []
        assert fake_db.chat_sessions.docs[0]["title"] == "New Chat"


def test_chat_llm_exception_sanitized_and_leaves_no_partial_writes(monkeypatch):
    def failing_responder(*_):
        raise RuntimeError("sensitive-provider-error")

    server, fake_db, _, _ = _load_backend(
        monkeypatch,
        emergent_responder=failing_responder,
    )
    with TestClient(server.app) as client:
        resp = client.post("/api/chat", json={"message": "hello"})
        assert resp.status_code == 500
        assert resp.json()["detail"] == "Internal server error"
        assert "sensitive-provider-error" not in resp.text
        assert fake_db.chat_sessions.docs == []
        assert fake_db.chat_messages.docs == []


# ---------------------------------------------------------------------------
# Session validation (422/404), auto-titling, and context window ordering
# ---------------------------------------------------------------------------


def test_session_endpoints_enforce_pattern_422_and_missing_404(monkeypatch):
    server, fake_db, _, _ = _load_backend(monkeypatch)
    # Even if an orphan message exists without a session doc, GET messages must 404
    fake_db.chat_messages.docs.append(
        {
            "_id": 1,
            "id": "orphan-1",
            "session_id": "orphan-only",
            "role": "user",
            "content": "orphan",
            "timestamp": "2026-02-05T16:30:00Z",
        }
    )

    with TestClient(server.app) as client:
        for bad_id in ["bad.id", "bad id", "bad$id", "bad!id", "x" * 101]:
            assert (
                client.get(f"/api/chat/sessions/{bad_id}/messages").status_code == 422
            )
            assert client.delete(f"/api/chat/sessions/{bad_id}").status_code == 422

        missing_msgs = client.get("/api/chat/sessions/does-not-exist_1/messages")
        assert missing_msgs.status_code == 404
        assert missing_msgs.json()["detail"] == "Session not found"

        orphan_msgs = client.get("/api/chat/sessions/orphan-only/messages")
        assert orphan_msgs.status_code == 404
        assert orphan_msgs.json()["detail"] == "Session not found"

        # Existing empty session returns 200 []
        created = client.post("/api/chat/sessions").json()
        empty_msgs = client.get(
            f"/api/chat/sessions/{created['session_id']}/messages"
        )
        assert empty_msgs.status_code == 200
        assert empty_msgs.json() == []


def test_generate_session_title_normalization_and_truncation(monkeypatch):
    server, _, _, _ = _load_backend(monkeypatch)

    assert server.generate_session_title("   ") == "New Chat"
    assert server.generate_session_title("  Hello\n\tworld   again  ") == (
        "Hello world again"
    )
    exact_60 = "a" * 60
    assert server.generate_session_title(exact_60) == exact_60

    long_words = "How do Python asyncio tasks handle cancellation and graceful shutdown cleanly?"
    titled = server.generate_session_title(long_words)
    assert len(titled) <= 60
    assert titled.endswith("...")
    assert not titled[:-3].endswith(" ")

    single_token = "x" * 80
    hard_truncated = server.generate_session_title(single_token)
    assert len(hard_truncated) == 60
    assert hard_truncated == f"{'x' * 57}..."


def test_auto_session_title_on_first_message_and_preserves_custom_titles(monkeypatch):
    server, fake_db, _, _ = _load_backend(monkeypatch)
    with TestClient(server.app) as client:
        # 1. POST /api/chat without session_id generates title automatically
        resp_new = client.post(
            "/api/chat",
            json={"message": "   Explain   FastAPI\nlifespan   hooks   "},
        )
        assert resp_new.status_code == 200
        sid_auto = resp_new.json()["session_id"]
        session_auto = next(
            s for s in fake_db.chat_sessions.docs if s["session_id"] == sid_auto
        )
        assert session_auto["title"] == "Explain FastAPI lifespan hooks"

        # 2. First message into a newly created "New Chat" session updates its title
        created = client.post("/api/chat/sessions").json()
        sid_first = created["session_id"]
        assert created["title"] == "New Chat"

        long_prompt = (
            "Please explain how MongoDB compound sort indexes optimize chat history queries in detail"
        )
        resp_first = client.post(
            "/api/chat", json={"message": long_prompt, "session_id": sid_first}
        )
        assert resp_first.status_code == 200
        session_first = next(
            s for s in fake_db.chat_sessions.docs if s["session_id"] == sid_first
        )
        expected_title = server.generate_session_title(long_prompt)
        assert session_first["title"] == expected_title
        assert len(session_first["title"]) <= 60
        assert session_first["title"].endswith("...")

        # Follow-up message does NOT overwrite the generated title
        resp_second = client.post(
            "/api/chat", json={"message": "Different follow-up", "session_id": sid_first}
        )
        assert resp_second.status_code == 200
        session_first_after = next(
            s for s in fake_db.chat_sessions.docs if s["session_id"] == sid_first
        )
        assert session_first_after["title"] == expected_title

        # 3. Existing session with a custom title preserves it even on first message
        fake_db.chat_sessions.docs.append(
            {
                "_id": 999,
                "session_id": "custom-title-session",
                "title": "My Custom Research",
                "created_at": "2026-02-05T16:30:00Z",
                "updated_at": "2026-02-05T16:30:00Z",
            }
        )
        resp_custom = client.post(
            "/api/chat",
            json={"message": "First question", "session_id": "custom-title-session"},
        )
        assert resp_custom.status_code == 200
        session_custom = next(
            s
            for s in fake_db.chat_sessions.docs
            if s["session_id"] == "custom-title-session"
        )
        assert session_custom["title"] == "My Custom Research"


def test_chat_uses_latest_ten_messages_beyond_1000_and_orders_timestamps(monkeypatch):
    server, fake_db, _, calls = _load_backend(monkeypatch)
    with TestClient(server.app) as client:
        session = client.post("/api/chat/sessions").json()
        sid = session["session_id"]

        # Seed 1050 messages so the old sort(1).to_list(1000)[-10:] bug would miss 1000-1049
        base = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
        for i in range(1050):
            ts = datetime.fromtimestamp(base + i, tz=timezone.utc).isoformat()
            fake_db.chat_messages.docs.append(
                {
                    "_id": i + 1,
                    "id": f"m-{i}",
                    "session_id": sid,
                    "role": "user" if i % 2 == 0 else "assistant",
                    "content": f"msg-{i}",
                    "timestamp": ts,
                }
            )
        fake_db.chat_messages._next_id = 1051

        resp = client.post("/api/chat", json={"message": "latest?", "session_id": sid})
        assert resp.status_code == 200
        data = resp.json()
        assert data["session_id"] == sid
        assert calls[-1]["provider"] == "anthropic"
        assert calls[-1]["model"] == "claude-sonnet-4-5-20250929"

        prompt = calls[-1]["prompt"]
        assert "msg-1040" in prompt
        assert "msg-1049" in prompt
        assert "msg-1039" not in prompt
        assert "msg-999" not in prompt
        assert prompt.index("msg-1040") < prompt.index("msg-1049")

        persisted_new = fake_db.chat_messages.docs[-2:]
        assert persisted_new[0]["role"] == "user"
        assert persisted_new[1]["role"] == "assistant"
        assert persisted_new[0]["timestamp"] < persisted_new[1]["timestamp"]
        assert server.parse_timestamp(data["timestamp"]) == server.parse_timestamp(
            persisted_new[1]["timestamp"]
        )


def test_chat_new_session_and_delete_404_and_z_timestamps(monkeypatch):
    server, fake_db, _, _ = _load_backend(monkeypatch)
    fake_db.chat_sessions.docs.append(
        {
            "_id": 1,
            "session_id": "legacy-z",
            "title": "Legacy",
            "created_at": "2026-02-05T16:30:00Z",
            "updated_at": "2026-02-05T16:35:00Z",
        }
    )
    fake_db.chat_messages.docs.append(
        {
            "_id": 1,
            "id": "lm-1",
            "session_id": "legacy-z",
            "role": "user",
            "content": "hello",
            "timestamp": "2026-02-05T16:30:00Z",
        }
    )
    with TestClient(server.app) as client:
        resp = client.post("/api/chat", json={"message": "first message"})
        assert resp.status_code == 200
        sid = resp.json()["session_id"]

        sessions = client.get("/api/chat/sessions")
        assert sessions.status_code == 200
        assert [s["session_id"] for s in sessions.json()] == [sid, "legacy-z"]

        legacy_msgs = client.get("/api/chat/sessions/legacy-z/messages")
        assert legacy_msgs.status_code == 200
        assert len(legacy_msgs.json()) == 1

        assert client.delete(f"/api/chat/sessions/{sid}").status_code == 200
        assert client.delete(f"/api/chat/sessions/{sid}").status_code == 404
        assert client.get(f"/api/chat/sessions/{'x' * 101}/messages").status_code == 422
        assert client.delete(f"/api/chat/sessions/{'x' * 101}").status_code == 422


# ---------------------------------------------------------------------------
# Frontend (streamlit_app.py) resilience and rendering tests
# ---------------------------------------------------------------------------


class _AttrDict(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value


class _FakeResponse:
    def __init__(self, status_code, json_data=None, text="", json_error=False):
        self.status_code = status_code
        self._json_data = json_data
        self.text = text
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._json_data


def _load_streamlit_app(
    monkeypatch,
    chat_prompt=None,
    session_state=None,
    requests_get=None,
    requests_post=None,
    requests_delete=None,
    app_model_label=None,
):
    errors = []
    rerun_called = []
    markdown_calls = []
    written = []

    fake_st = types.ModuleType("streamlit")
    fake_st.session_state = _AttrDict(session_state or {})
    fake_st.set_page_config = lambda **_: None
    fake_st.markdown = lambda body, **kwargs: markdown_calls.append((body, kwargs))
    fake_st.info = lambda *_, **__: None
    fake_st.success = lambda *_, **__: None
    fake_st.error = lambda msg: errors.append(msg)
    fake_st.write = lambda val, *_, **__: written.append(val)
    fake_st.caption = lambda *_, **__: None
    fake_st.button = lambda *_, **__: False
    fake_st.chat_input = lambda *_, **__: chat_prompt
    fake_st.rerun = lambda: rerun_called.append(True)

    @contextmanager
    def _noop_ctx(*_, **__):
        yield

    def _columns(spec):
        count = spec if isinstance(spec, int) else len(spec)
        return [_noop_ctx() for _ in range(count)]

    fake_st.sidebar = _noop_ctx()
    fake_st.columns = _columns
    fake_st.chat_message = _noop_ctx
    fake_st.spinner = _noop_ctx

    monkeypatch.setitem(sys.modules, "streamlit", fake_st)
    monkeypatch.setenv("BACKEND_URL", "http://localhost:8001/")
    if app_model_label is None:
        monkeypatch.delenv("APP_MODEL_LABEL", raising=False)
    else:
        monkeypatch.setenv("APP_MODEL_LABEL", app_model_label)

    import requests

    monkeypatch.setattr(
        requests,
        "get",
        requests_get or (lambda *_, **__: _FakeResponse(200, [])),
    )
    monkeypatch.setattr(
        requests,
        "post",
        requests_post or (lambda *_, **__: _FakeResponse(200, {})),
    )
    monkeypatch.setattr(
        requests,
        "delete",
        requests_delete or (lambda *_, **__: _FakeResponse(200, {})),
    )

    sys.modules.pop("streamlit_app", None)
    mod = importlib.import_module("streamlit_app")
    return mod, fake_st, errors, rerun_called, markdown_calls, written


def test_streamlit_helpers_timeouts_url_encoding_and_error_handling(monkeypatch):
    captured = []

    def fake_get(url, **kwargs):
        captured.append(("GET", url, kwargs))
        return _FakeResponse(200, [])

    def fake_post(url, **kwargs):
        captured.append(("POST", url, kwargs))
        return _FakeResponse(500, {"detail": "Backend boom"})

    def fake_delete(url, **kwargs):
        captured.append(("DELETE", url, kwargs))
        return _FakeResponse(404, {"detail": "Session not found"})

    mod, fake_st, errors, _, _, _ = _load_streamlit_app(
        monkeypatch,
        requests_get=fake_get,
        requests_post=fake_post,
        requests_delete=fake_delete,
    )

    assert mod.API_BASE == "http://localhost:8001/api"
    assert fake_st.session_state.sessions_loaded is True
    assert captured[0][2]["timeout"] == mod.REQUEST_TIMEOUT

    assert mod.load_messages("a/b?c=1") == []
    assert (
        captured[-1][1] == "http://localhost:8001/api/chat/sessions/a%2Fb%3Fc%3D1/messages"
    )
    assert captured[-1][2]["timeout"] == mod.REQUEST_TIMEOUT

    assert mod.send_message("hi", "s1") is None
    assert captured[-1][2]["timeout"] == mod.CHAT_TIMEOUT
    assert "Error: 500 - Backend boom" in errors

    raw_html_resp = _FakeResponse(
        502, text="<html>secret proxy traceback</html>", json_error=True
    )
    assert mod._format_api_error(raw_html_resp) == "Error: 502"

    assert mod.format_timestamp("2026-02-05T16:30:00Z") == "04:30 PM"
    assert mod.format_timestamp("not-a-timestamp") == ""
    assert mod.format_timestamp(None) == ""

    fake_st.session_state.current_session_id = "s/1"
    fake_st.session_state.messages = [
        {"role": "user", "content": "hi", "timestamp": "2026-02-05T16:30:00Z"}
    ]
    assert mod.delete_session("s/1") is False
    assert "http://localhost:8001/api/chat/sessions/s%2F1" in [
        c[1] for c in captured if c[0] == "DELETE"
    ]
    assert fake_st.session_state.current_session_id is None
    assert fake_st.session_state.messages == []


def test_streamlit_resilience_against_invalid_json_200_and_bad_shapes(monkeypatch):
    mod, fake_st, errors, _, _, _ = _load_streamlit_app(
        monkeypatch,
        session_state={
            "current_session_id": "s1",
            "messages": [{"role": "user", "content": "ok"}, "corrupt", {"role": ""}],
            "sessions": [{"session_id": "s1", "title": "Valid"}, {"bad": True}, "nope"],
            "sessions_loaded": True,
        },
        requests_get=lambda *_, **__: _FakeResponse(
            200, text="<html>proxy</html>", json_error=True
        ),
        requests_post=lambda *_, **__: _FakeResponse(
            200, text="<html>proxy</html>", json_error=True
        ),
        requests_delete=lambda *_, **__: _FakeResponse(
            200, text="<html>proxy</html>", json_error=True
        ),
    )

    # All 5 helpers survive invalid JSON 200 responses cleanly
    fake_st.session_state.sessions_loaded = False
    mod.load_sessions()
    assert fake_st.session_state.sessions_loaded is False
    assert mod.load_messages("s1") == []
    assert mod.create_new_session() is False
    assert mod.send_message("hello", "s1") is None
    assert mod.delete_session("s1") is False
    assert sum("invalid JSON response" in err for err in errors) == 5

    # Wrong shapes & missing keys
    errors.clear()
    import requests

    monkeypatch.setattr(
        requests, "get", lambda *_, **__: _FakeResponse(200, {"not": "a-list"})
    )
    monkeypatch.setattr(
        requests,
        "post",
        lambda *_, **__: _FakeResponse(200, {"assistant_message": "   "}),
    )
    monkeypatch.setattr(
        requests, "delete", lambda *_, **__: _FakeResponse(200, ["not-a-dict"])
    )

    mod.load_sessions()
    assert mod.load_messages("s1") == []
    assert mod.create_new_session() is False
    assert mod.send_message("hello", "s1") is None
    assert mod.delete_session("s1") is False
    assert sum("unexpected response format" in err for err in errors) == 5

    # Mixed valid/invalid items are filtered cleanly
    monkeypatch.setattr(
        requests,
        "get",
        lambda url, **_: _FakeResponse(
            200,
            [
                {"session_id": "valid-1", "title": "Chat 1"},
                {"session_id": "   "},
                "garbage",
            ]
            if url.endswith("/sessions")
            else [
                {"role": "user", "content": "hi"},
                {"role": "assistant"},
                {"role": "", "content": "bad"},
                123,
            ],
        ),
    )
    mod.load_sessions()
    assert fake_st.session_state.sessions == [
        {"session_id": "valid-1", "title": "Chat 1"}
    ]
    assert mod.load_messages("valid-1") == [{"role": "user", "content": "hi"}]


def test_streamlit_whitespace_prompt_rejected_client_side(monkeypatch):
    post_calls = []

    def fail_if_called(*args, **kwargs):
        post_calls.append((args, kwargs))
        return _FakeResponse(200, {})

    mod, fake_st, errors, rerun_called, _, _ = _load_streamlit_app(
        monkeypatch,
        chat_prompt="   \n\t  ",
        session_state={
            "current_session_id": "s1",
            "messages": [],
            "sessions": [],
            "sessions_loaded": True,
        },
        requests_post=fail_if_called,
    )

    assert post_calls == []
    assert fake_st.session_state.messages == []
    assert rerun_called == []
    assert any("enter a message" in err.lower() for err in errors)

    # Direct helper call also rejects whitespace without hitting backend
    assert mod.send_message("   ", "s1") is None
    assert post_calls == []


def test_streamlit_failed_send_does_not_append_unsent_message(monkeypatch):
    _, fake_st, errors, rerun_called, _, _ = _load_streamlit_app(
        monkeypatch,
        chat_prompt="unsent hello",
        session_state={
            "current_session_id": "s1",
            "messages": [],
            "sessions": [],
            "sessions_loaded": True,
        },
        requests_post=lambda *_, **__: _FakeResponse(
            500, {"detail": "Service unavailable"}
        ),
    )
    assert fake_st.session_state.messages == []
    assert rerun_called == []
    assert "Error: 500 - Service unavailable" in errors


def test_streamlit_successful_send_syncs_session_id_and_appends_utc(monkeypatch):
    sent_payloads = []

    def fake_post(url, **kwargs):
        sent_payloads.append((url, kwargs))
        return _FakeResponse(
            200,
            {
                "session_id": "s-canonical",
                "user_message": "hello",
                "assistant_message": "world",
                "timestamp": "2026-02-05T16:30:01+00:00",
            },
        )

    _, fake_st, errors, rerun_called, _, _ = _load_streamlit_app(
        monkeypatch,
        chat_prompt="  hello  ",
        session_state={
            "current_session_id": "s1",
            "messages": [],
            "sessions": [],
            "sessions_loaded": True,
        },
        requests_post=fake_post,
    )
    assert errors == []
    assert sent_payloads[0][1]["json"] == {"message": "hello", "session_id": "s1"}
    assert fake_st.session_state.current_session_id == "s-canonical"
    assert len(fake_st.session_state.messages) == 2
    assert fake_st.session_state.messages[0]["content"] == "hello"
    assert fake_st.session_state.messages[0]["timestamp"].endswith("+00:00")
    assert fake_st.session_state.messages[1]["content"] == "world"
    assert rerun_called == [True]


def test_streamlit_dynamic_label_and_html_escaping(monkeypatch):
    mod_default, _, _, _, md_default, _ = _load_streamlit_app(monkeypatch)
    assert mod_default.APP_MODEL_LABEL == "FastAPI · Streamlit · Configurable LLM"
    default_html = "\n".join(body for body, _ in md_default)
    assert "FastAPI · Streamlit · Configurable LLM" in default_html
    assert "Claude Sonnet 4.5" not in default_html

    mod_custom, _, _, _, md_custom, written = _load_streamlit_app(
        monkeypatch,
        app_model_label='Custom <script>alert("x")</script>',
        session_state={
            "current_session_id": "s1",
            "messages": [{"role": "user", "content": "<b>raw</b>"}],
            "sessions": [],
            "sessions_loaded": True,
        },
    )
    assert mod_custom.APP_MODEL_LABEL == 'Custom <script>alert("x")</script>'
    custom_html = "\n".join(body for body, _ in md_custom)
    assert "<script>" not in custom_html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in custom_html
    # Message content goes through st.write, never unsafe markdown
    assert "<b>raw</b>" in written
    assert "<b>raw</b>" not in custom_html


# ---------------------------------------------------------------------------
# backend_test.py and run_streamlit.sh tests
# ---------------------------------------------------------------------------


def test_backend_test_defaults_encoding_health_and_malformed_json(monkeypatch):
    import backend_test

    monkeypatch.delenv("BACKEND_URL", raising=False)
    tester = backend_test.ChatbotAPITester()
    assert tester.base_url == "http://localhost:8001"

    monkeypatch.setenv("BACKEND_URL", "http://127.0.0.1:9000/")
    tester2 = backend_test.ChatbotAPITester()
    assert tester2.base_url == "http://127.0.0.1:9000"

    seen_calls = []

    def fake_get(url, **kwargs):
        seen_calls.append(("GET", url, kwargs))
        if url.endswith("/api/"):
            return _FakeResponse(200, {"message": "Hello World"})
        if url.endswith("/api/health"):
            return _FakeResponse(
                200, {"status": "ok", "provider": "anthropic", "model": "claude"}
            )
        return _FakeResponse(200, [])

    def fake_post(url, **kwargs):
        seen_calls.append(("POST", url, kwargs))
        return _FakeResponse(200, {"assistant_message": "ok", "session_id": "s1"})

    def fake_delete(url, **kwargs):
        seen_calls.append(("DELETE", url, kwargs))
        return _FakeResponse(200, {"message": "deleted"})

    monkeypatch.setattr(backend_test.requests, "get", fake_get)
    monkeypatch.setattr(backend_test.requests, "post", fake_post)
    monkeypatch.setattr(backend_test.requests, "delete", fake_delete)

    assert tester2.test_api_health() is True
    assert tester2.test_send_message("hello", "s1") == {
        "assistant_message": "ok",
        "session_id": "s1",
    }
    post_call = next(c for c in seen_calls if c[0] == "POST")
    assert post_call[2]["timeout"] == 60

    tester2.test_get_messages("a/b?c=1")
    tester2.test_delete_session("a/b?c=1")
    assert [c[1] for c in seen_calls if "a%2Fb%3Fc%3D1" in c[1]] == [
        "http://127.0.0.1:9000/api/chat/sessions/a%2Fb%3Fc%3D1/messages",
        "http://127.0.0.1:9000/api/chat/sessions/a%2Fb%3Fc%3D1",
    ]

    # Malformed JSON 200 responses must fail gracefully without exceptions
    monkeypatch.setattr(
        backend_test.requests,
        "get",
        lambda *_, **__: _FakeResponse(200, text="<html>oops</html>", json_error=True),
    )
    monkeypatch.setattr(
        backend_test.requests,
        "post",
        lambda *_, **__: _FakeResponse(200, text="<html>oops</html>", json_error=True),
    )
    monkeypatch.setattr(
        backend_test.requests,
        "delete",
        lambda *_, **__: _FakeResponse(200, text="<html>oops</html>", json_error=True),
    )
    assert tester2.test_api_health() is False
    assert tester2.test_create_session() is False
    assert tester2.test_get_sessions() is False
    assert tester2.test_send_message("hello", "s1") == {}
    assert tester2.test_get_messages("s1") == []
    assert tester2.test_delete_session("s1") is False

    # test_mongodb_persistence survives malformed items via safe .get(...)
    tester2.session_id = "s-persist"
    monkeypatch.setattr(backend_test.time, "sleep", lambda *_: None)
    monkeypatch.setattr(
        backend_test.requests,
        "post",
        lambda *_, **__: _FakeResponse(200, {"assistant_message": "saved"}),
    )
    monkeypatch.setattr(
        backend_test.requests,
        "get",
        lambda *_, **__: _FakeResponse(
            200,
            [
                "corrupt-entry",
                {"role": "user"},
                {"role": "user", "content": 42},
                {"role": "user", "content": "This is a persistence test message"},
            ],
        ),
    )
    assert tester2.test_mongodb_persistence() is True


def test_backend_test_main_writes_utc_timestamp(monkeypatch, tmp_path):
    import backend_test

    results_file = tmp_path / "results.json"
    monkeypatch.setenv("TEST_RESULTS_PATH", str(results_file))
    monkeypatch.setattr(sys, "argv", ["backend_test.py", "http://127.0.0.1:9000"])
    monkeypatch.setattr(
        backend_test.requests,
        "get",
        lambda *_, **__: _FakeResponse(503, text="down", json_error=True),
    )

    exit_code = backend_test.main()
    assert exit_code == 1
    payload = json.loads(results_file.read_text(encoding="utf-8"))
    parsed_ts = datetime.fromisoformat(payload["timestamp"])
    assert parsed_ts.tzinfo == timezone.utc
    assert payload["total_tests"] == 1
    assert payload["passed_tests"] == 0


def test_run_streamlit_sh_launcher(tmp_path):
    script = REPO_ROOT / "run_streamlit.sh"

    # Missing streamlit executable exits cleanly with error message
    env_missing = {"PATH": "/usr/bin:/bin"}
    res_missing = subprocess.run(
        ["bash", str(script)],
        cwd=str(tmp_path),
        env=env_missing,
        capture_output=True,
        text=True,
    )
    assert res_missing.returncode != 0
    assert "streamlit executable not found" in res_missing.stderr

    # Stubbed streamlit receives default loopback address/port and overridden values
    fake_bin = tmp_path / "streamlit"
    fake_bin.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$BACKEND_URL" "$@"\n')
    fake_bin.chmod(0o755)
    env_ok = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "BACKEND_URL": "http://127.0.0.1:9999",
        "STREAMLIT_SERVER_PORT": "8600",
        "STREAMLIT_SERVER_ADDRESS": "0.0.0.0",
    }
    res_ok = subprocess.run(
        ["bash", str(script)],
        cwd=str(tmp_path),
        env=env_ok,
        capture_output=True,
        text=True,
    )
    assert res_ok.returncode == 0
    lines = res_ok.stdout.strip().splitlines()
    assert lines == [
        "http://127.0.0.1:9999",
        "run",
        str(REPO_ROOT / "streamlit_app.py"),
        "--server.port",
        "8600",
        "--server.address",
        "0.0.0.0",
    ]
