# AI Chatbot

A Streamlit chat app with a FastAPI backend and MongoDB conversation history. The [backend](backend/server.py) sends the latest **10 messages** from the selected session, in chronological order, along with the new prompt to Claude Sonnet 4.5 through Emergent.

[Quick start](QUICK_START.md) · [Interface screenshot](screenshots/screenshot_chat.jpeg) · [Security checklist](SECURITY.md)

## Choose how to run it

| Goal | What you need |
| --- | --- |
| Run the offline tests | Python 3.11 and the test dependencies below |
| Chat with the model | MongoDB, access to the Emergent integration package and a valid API key |

### Offline tests

Run the following in a fresh Python 3.11 environment from the repository root. This is the dependency set used by [GitHub Actions](.github/workflows/ci.yml).

```bash
python -m pip install fastapi==0.110.1 starlette==0.37.2 pydantic==2.12.5 \
  motor==3.3.1 pymongo==4.5.0 python-dotenv==1.2.1 httpx==0.28.1 \
  pytest==9.0.2 requests==2.31.0
python -m pytest -q
```

The [tests](tests/test_app.py) replace MongoDB, the model client and Streamlit with local test doubles. They cover validation, conversation history, session deletion, error handling and UI requests. No real API key is needed.

### Live chat

Follow the [setup guide](QUICK_START.md) to configure `backend/.env` and start FastAPI and Streamlit. The backend requires `emergentintegrations==0.1.0` from the Emergent runtime or a configured private package source. The model identifier in this checkout is `claude-sonnet-4-5-20250929`.

By default the [launcher](run_streamlit.sh) connects to `http://localhost:8001` and listens on `127.0.0.1:8501`. Override those settings with `BACKEND_URL`, `STREAMLIT_SERVER_ADDRESS` and `STREAMLIT_SERVER_PORT`. The [Streamlit client](streamlit_app.py) waits up to 10 seconds for session operations and 60 seconds for a chat response.

## Send a message

With the backend running, omit `session_id` to start a conversation. This sends a real request to the model and can incur usage charges.

```bash
curl -X POST http://localhost:8001/api/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"What is a Python generator?"}'
```

For a follow-up, include the returned `session_id` in the next JSON body. A nonexistent ID returns `404`. Messages must contain non-whitespace text and can be up to 10,000 characters long.

| Request | Result |
| --- | --- |
| `GET /api/` | Basic API response |
| `POST /api/chat/sessions` | Create an empty session |
| `GET /api/chat/sessions` | List up to 1,000 sessions, most recently updated first |
| `GET /api/chat/sessions/{session_id}/messages` | Read up to 1,000 messages, oldest first |
| `POST /api/chat` | Send a prompt and receive the assistant reply and session ID |
| `DELETE /api/chat/sessions/{session_id}` | Remove a session and its messages |

For a live integration check, run `python backend_test.py http://localhost:8001` against a disposable test database. The [script](backend_test.py) creates a session, sends messages and deletes test data.

## Privacy and security

Keep this prototype on a trusted local machine. Anyone with access to the API can read or delete shared sessions. There is no user authentication, per-user access control or application-level rate limiting. MongoDB stores chats, and the model provider receives the prompt and recent context. Use sample data.

Keep credentials in local environment variables or an untracked `backend/.env` file. A credential previously appeared in Git history. Treat it as compromised until revoked or rotated, and follow the [security checklist](SECURITY.md) for historical exposure.

## License

See [LICENSE](LICENSE).
