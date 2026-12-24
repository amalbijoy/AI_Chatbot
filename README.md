# AI Chatbot

A Streamlit chat app with a FastAPI backend and MongoDB conversation history. The [backend](backend/server.py) sends the latest **10 messages** from the selected session, in chronological order, along with the new prompt to a configurable LLM provider (`anthropic`, `openai` / OpenAI-compatible, or optional legacy `emergent`).

[Quick start](QUICK_START.md) · [Interface screenshot](screenshots/screenshot_chat.jpeg) · [Security checklist](SECURITY.md)

## Choose how to run it

| Goal | What you need |
| --- | --- |
| Run the offline tests | Python 3.11+ and the repository requirements plus `pytest` |
| Chat with a model | Python 3.11+, MongoDB, and an API key for Anthropic, OpenAI (or compatible API), or optional Emergent |

### Offline tests

Install the real repository requirements plus `pytest` from the repository root (matching [GitHub Actions](.github/workflows/ci.yml)) and run `pytest -v`:

```bash
python -m pip install -r backend/requirements.txt -r requirements_streamlit.txt pytest
pytest -v
```

`pyproject.toml` configures `pythonpath = ["."]` so bare `pytest -v` works directly from the repository root. The [tests](tests/test_app.py) replace MongoDB, LLM providers, HTTP calls, and Streamlit with local test doubles. They cover multi-provider selection, validation, auto-titling, conversation history, session deletion, error handling, launcher behavior, and UI resilience. No MongoDB instance or real API key is required.

### Live chat

Follow the [setup guide](QUICK_START.md) to install public PyPI dependencies, configure `backend/.env`, and start FastAPI and Streamlit.

#### LLM provider configuration

The [LLM client](backend/llm_client.py) selects a provider via `LLM_PROVIDER` (default: `auto`) and optional `LLM_MODEL` override:

| `LLM_PROVIDER` | Required API key env var | Default model | Notes |
| --- | --- | --- | --- |
| `auto` (default) | Any of the keys below | Based on selected provider | Checks `ANTHROPIC_API_KEY`, then `OPENAI_API_KEY`, then `EMERGENT_LLM_KEY` |
| `anthropic` | `ANTHROPIC_API_KEY` | `claude-sonnet-4-5-20250929` | Uses the official `anthropic` Python SDK (`AsyncAnthropic`) |
| `openai` | `OPENAI_API_KEY` | `gpt-4o-mini` | Calls `{OPENAI_BASE_URL}/chat/completions` (default `https://api.openai.com/v1`) via `httpx` |
| `emergent` | `EMERGENT_LLM_KEY` | `claude-sonnet-4-5-20250929` | Optional legacy fallback; lazily imports `emergentintegrations` only when selected |

No private package source is required for Anthropic or OpenAI-compatible providers. If `EMERGENT_LLM_KEY` / `LLM_PROVIDER=emergent` is chosen without the optional `emergentintegrations` package installed, the backend returns a clean error without writing partial records to MongoDB.

#### Frontend and launcher settings

By default the [launcher](run_streamlit.sh) connects to `http://localhost:8001` and listens on `127.0.0.1:8501`. Override those settings with `BACKEND_URL`, `STREAMLIT_SERVER_ADDRESS`, `STREAMLIT_SERVER_PORT`, and `APP_MODEL_LABEL` (header/footer subtitle, defaulting to `FastAPI · Streamlit · Configurable LLM`). The [Streamlit client](streamlit_app.py) waits up to 10 seconds for session operations and 60 seconds for a chat response.

## API overview

With the backend running, omit `session_id` to start a conversation. This sends a real request to the configured model provider and may incur usage charges.

```bash
curl -X POST http://localhost:8001/api/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"What is a Python generator?"}'
```

For a follow-up, include the returned `session_id` in the next JSON body.

- **Validation**: Messages must contain non-whitespace text and be at most 10,000 characters (`422` otherwise). Session IDs must match `^[A-Za-z0-9_-]+$` and be 1–100 characters on `POST /api/chat`, `GET /api/chat/sessions/{session_id}/messages`, and `DELETE /api/chat/sessions/{session_id}` (`422` otherwise).
- **Missing sessions**: Requesting messages for, chatting in, or deleting a nonexistent `session_id` returns `404`.
- **Automatic session titles**: The first user message sent to a new session (or into an existing empty `"New Chat"` session) automatically generates a whitespace-normalized title truncated to at most 60 characters (`...` when truncated). Custom session titles and subsequent turns are preserved.
- **Atomic writes**: Provider configuration validation and LLM inference run before any MongoDB writes, preventing orphan sessions or blank assistant replies on errors.

| Request | Result |
| --- | --- |
| `GET /api/` | Basic API response |
| `GET /api/health` | Service status (`ok`), resolved `provider`, and `model` (never leaks secrets) |
| `POST /api/status` | Record a status check entry |
| `GET /api/status` | List up to 1,000 status checks, newest first |
| `POST /api/chat/sessions` | Create an empty session (`New Chat`) |
| `GET /api/chat/sessions` | List up to 1,000 sessions, most recently updated first |
| `GET /api/chat/sessions/{session_id}/messages` | Read up to 1,000 messages oldest first (`404` if session missing, `422` if ID invalid) |
| `POST /api/chat` | Send a prompt and receive the assistant reply, session ID, and UTC timestamp |
| `DELETE /api/chat/sessions/{session_id}` | Remove a session and its messages (`404` if missing, `422` if ID invalid) |

For a live integration check, run `python backend_test.py http://localhost:8001` against a disposable test database. The [script](backend_test.py) verifies `/api/` and `/api/health`, creates a session, tests chat persistence and context memory, deletes test data, and writes UTC-timestamped results to `backend_test_results.json` (or `TEST_RESULTS_PATH`).

## Privacy and security

Keep this prototype on a trusted local machine. Anyone with access to the API can read or delete shared sessions. There is no user authentication, per-user access control, or application-level rate limiting. MongoDB stores chats, and the configured model provider receives the prompt and recent context. Use sample data.

Keep credentials in local environment variables or an untracked `backend/.env` file. A credential previously appeared in earlier Git history; treat it as compromised until revoked or rotated at the provider, and see [SECURITY.md](SECURITY.md) for rotation and optional history-scrubbing steps.

## License

See [LICENSE](LICENSE).
