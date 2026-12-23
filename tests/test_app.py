import importlib
import os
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
            doc for doc in self.docs if not all(doc.get(k) == v for k, v in query.items())
        ]
        return FakeDeleteResult(before - len(self.docs))


class FakeDB:
    def __init__(self):
        self.status_checks = FakeCollection()
        self.chat_sessions = FakeCollection()
        self.chat_messages = FakeCollection()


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


def _load_backend(monkeypatch, cors_origins="http://localhost:8501", api_key="test-key"):
    calls = []

    def responder(chat_obj, user_message):
        calls.append(
            {
                "api_key": chat_obj.api_key,
                "session_id": chat_obj.session_id,
                "provider": chat_obj.provider,
                "model": chat_obj.model,
                "prompt": user_message.text,
            }
        )
        return "Mocked reply"

    _install_fake_emergent(monkeypatch, responder)
    monkeypatch.setenv("MONGO_URL", "mongodb://localhost:27017")
    monkeypatch.setenv("DB_NAME", "ai_chatbot_test")
    monkeypatch.setenv("CORS_ORIGINS", cors_origins)
    if api_key is None:
        monkeypatch.delenv("EMERGENT_LLM_KEY", raising=False)
    else:
        monkeypatch.setenv("EMERGENT_LLM_KEY", api_key)

    sys.modules.pop("backend.server", None)
    server = importlib.import_module("backend.server")
    fake_db = FakeDB()
    fake_client = MagicMock()
    monkeypatch.setattr(server, "db", fake_db)
    monkeypatch.setattr(server, "client", fake_client)
    return server, fake_db, fake_client, calls


def test_backend_requires_mongo_env_vars(monkeypatch):
    _install_fake_emergent(monkeypatch, lambda *_: "ok")
    monkeypatch.delenv("MONGO_URL", raising=False)
    monkeypatch.delenv("DB_NAME", raising=False)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *_, **__: False)
    sys.modules.pop("backend.server", None)

    with pytest.raises(RuntimeError, match="MONGO_URL and DB_NAME"):
        importlib.import_module("backend.server")


def test_cors_wildcard_disables_credentials(monkeypatch):
    server, _, _, _ = _load_backend(monkeypatch, cors_origins=" * , ")
    cors_mw = next(m for m in server.app.user_middleware if "CORSMiddleware" in str(m.cls))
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


def test_status_validation_and_z_timestamps(monkeypatch):
    server, fake_db, _, _ = _load_backend(monkeypatch)
    fake_db.status_checks.docs.append(
        {"_id": 1, "id": "s1", "client_name": "legacy", "timestamp": "2026-02-05T16:30:00Z"}
    )
    with TestClient(server.app) as client:
        assert client.post("/api/status", json={"client_name": "   "}).status_code == 422
        assert client.post("/api/status", json={"client_name": "x" * 201}).status_code == 422
        created = client.post("/api/status", json={"client_name": "  alice  "})
        assert created.status_code == 200
        assert created.json()["client_name"] == "alice"

        listed = client.get("/api/status")
        assert listed.status_code == 200
        assert len(listed.json()) == 2


def test_chat_validation_and_missing_api_key_no_orphan_session(monkeypatch):
    server, fake_db, _, calls = _load_backend(monkeypatch, api_key="   ")
    with TestClient(server.app) as client:
        assert client.post("/api/chat", json={"message": "   "}).status_code == 422
        assert client.post("/api/chat", json={"message": "a" * 10001}).status_code == 422
        for bad_id in ["   ", "../evil", "a/b", "a?x=1", "a" * 101]:
            assert (
                client.post("/api/chat", json={"message": "hi", "session_id": bad_id}).status_code
                == 422
            )

        resp = client.post("/api/chat", json={"message": "hi"})
        assert resp.status_code == 500
        assert resp.json()["detail"] == "API key not configured"
        assert fake_db.chat_sessions.docs == []
        assert fake_db.chat_messages.docs == []
        assert calls == []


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


def test_chat_llm_failure_and_non_string_leave_no_partial_writes(monkeypatch):
    server, fake_db, _, _ = _load_backend(monkeypatch)

    def failing_responder(*_):
        raise RuntimeError("sensitive-provider-error")

    _install_fake_emergent(monkeypatch, failing_responder)
    sys.modules.pop("backend.server", None)
    server = importlib.import_module("backend.server")
    monkeypatch.setattr(server, "db", fake_db)
    monkeypatch.setattr(server, "client", MagicMock())

    with TestClient(server.app) as client:
        resp = client.post("/api/chat", json={"message": "hello"})
        assert resp.status_code == 500
        assert resp.json()["detail"] == "Internal server error"
        assert "sensitive-provider-error" not in resp.text
        assert fake_db.chat_sessions.docs == []
        assert fake_db.chat_messages.docs == []

    # Non-string LLM output must also avoid inserting user_message alone
    _install_fake_emergent(monkeypatch, lambda *_: None)
    sys.modules.pop("backend.server", None)
    server = importlib.import_module("backend.server")
    monkeypatch.setattr(server, "db", fake_db)
    monkeypatch.setattr(server, "client", MagicMock())

    with TestClient(server.app) as client:
        resp = client.post("/api/chat", json={"message": "hello"})
        assert resp.status_code == 500
        assert resp.json()["detail"] == "Internal server error"
        assert fake_db.chat_sessions.docs == []
        assert fake_db.chat_messages.docs == []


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


def _load_streamlit_app(monkeypatch, chat_prompt=None, session_state=None, requests_get=None, requests_post=None, requests_delete=None):
    errors = []
    rerun_called = []

    fake_st = types.ModuleType("streamlit")
    fake_st.session_state = _AttrDict(session_state or {})
    fake_st.set_page_config = lambda **_: None
    fake_st.markdown = lambda *_, **__: None
    fake_st.info = lambda *_, **__: None
    fake_st.success = lambda *_, **__: None
    fake_st.error = lambda msg: errors.append(msg)
    fake_st.write = lambda *_, **__: None
    fake_st.caption = lambda *_, **__: None
    fake_st.button = lambda *_, **__: False
    fake_st.chat_input = lambda *_, **__: chat_prompt
    fake_st.rerun = lambda: rerun_called.append(True)

    @contextmanager
    def _noop_ctx(*_, **__):
        yield

    fake_st.sidebar = _noop_ctx()
    fake_st.columns = lambda n: [_noop_ctx() for _ in range(n)]
    fake_st.chat_message = _noop_ctx
    fake_st.spinner = _noop_ctx

    monkeypatch.setitem(sys.modules, "streamlit", fake_st)
    monkeypatch.setenv("BACKEND_URL", "http://localhost:8001/")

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
    return mod, fake_st, errors, rerun_called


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

    mod, fake_st, errors, _ = _load_streamlit_app(
        monkeypatch,
        requests_get=fake_get,
        requests_post=fake_post,
        requests_delete=fake_delete,
    )

    assert mod.API_BASE == "http://localhost:8001/api"
    assert fake_st.session_state.sessions_loaded is True
    assert captured[0][2]["timeout"] == mod.REQUEST_TIMEOUT

    assert mod.load_messages("a/b?c=1") == []
    assert captured[-1][1] == "http://localhost:8001/api/chat/sessions/a%2Fb%3Fc%3D1/messages"
    assert captured[-1][2]["timeout"] == mod.REQUEST_TIMEOUT

    assert mod.send_message("hi", "s1") is None
    assert captured[-1][2]["timeout"] == mod.CHAT_TIMEOUT
    assert "Error: 500 - Backend boom" in errors

    raw_html_resp = _FakeResponse(502, text="<html>secret proxy traceback</html>", json_error=True)
    assert mod._format_api_error(raw_html_resp) == "Error: 502"

    assert mod.format_timestamp("2026-02-05T16:30:00Z") == "04:30 PM"
    assert mod.format_timestamp("not-a-timestamp") == ""
    assert mod.format_timestamp(None) == ""

    fake_st.session_state.current_session_id = "s/1"
    fake_st.session_state.messages = [{"role": "user", "content": "hi", "timestamp": "2026-02-05T16:30:00Z"}]
    assert mod.delete_session("s/1") is False
    assert "http://localhost:8001/api/chat/sessions/s%2F1" in [c[1] for c in captured if c[0] == "DELETE"]
    assert fake_st.session_state.current_session_id is None
    assert fake_st.session_state.messages == []


def test_streamlit_failed_send_does_not_append_unsent_message(monkeypatch):
    _, fake_st, errors, rerun_called = _load_streamlit_app(
        monkeypatch,
        chat_prompt="unsent hello",
        session_state={"current_session_id": "s1", "messages": [], "sessions": [], "sessions_loaded": True},
        requests_post=lambda *_, **__: _FakeResponse(500, {"detail": "Service unavailable"}),
    )
    assert fake_st.session_state.messages == []
    assert rerun_called == []
    assert "Error: 500 - Service unavailable" in errors


def test_streamlit_successful_send_appends_utc_messages_and_reruns(monkeypatch):
    _, fake_st, errors, rerun_called = _load_streamlit_app(
        monkeypatch,
        chat_prompt="hello",
        session_state={"current_session_id": "s1", "messages": [], "sessions": [], "sessions_loaded": True},
        requests_post=lambda *_, **__: _FakeResponse(
            200,
            {
                "session_id": "s1",
                "user_message": "hello",
                "assistant_message": "world",
                "timestamp": "2026-02-05T16:30:01+00:00",
            },
        ),
    )
    assert errors == []
    assert len(fake_st.session_state.messages) == 2
    assert fake_st.session_state.messages[0]["timestamp"].endswith("+00:00")
    assert fake_st.session_state.messages[1]["content"] == "world"
    assert rerun_called == [True]


def test_backend_test_defaults_encoding_and_zero_tests(monkeypatch):
    import backend_test

    monkeypatch.delenv("BACKEND_URL", raising=False)
    tester = backend_test.ChatbotAPITester()
    assert tester.base_url == "http://localhost:8001"

    monkeypatch.setenv("BACKEND_URL", "http://127.0.0.1:9000/")
    tester2 = backend_test.ChatbotAPITester()
    assert tester2.base_url == "http://127.0.0.1:9000"

    seen_urls = []
    monkeypatch.setattr(
        backend_test.requests,
        "get",
        lambda url, **_: seen_urls.append(url) or _FakeResponse(200, []),
    )
    monkeypatch.setattr(
        backend_test.requests,
        "delete",
        lambda url, **_: seen_urls.append(url) or _FakeResponse(200, {}),
    )
    tester2.test_get_messages("a/b?c=1")
    tester2.test_delete_session("a/b?c=1")
    assert seen_urls == [
        "http://127.0.0.1:9000/api/chat/sessions/a%2Fb%3Fc%3D1/messages",
        "http://127.0.0.1:9000/api/chat/sessions/a%2Fb%3Fc%3D1",
    ]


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

    # Stubbed streamlit receives default loopback address/port and overridden BACKEND_URL
    fake_bin = tmp_path / "streamlit"
    fake_bin.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$BACKEND_URL" "$@"\n')
    fake_bin.chmod(0o755)
    env_ok = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "BACKEND_URL": "http://127.0.0.1:9999",
        "STREAMLIT_SERVER_PORT": "8600",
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
        "127.0.0.1",
    ]
