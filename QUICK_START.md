# Run AI Chatbot locally

To run the offline test suite without MongoDB or an API key, see the [offline test instructions](README.md#offline-tests).

## 1. Prepare the environment

Use Python 3.11+ and a running MongoDB instance. All default backend and frontend dependencies install directly from public PyPI—no private package registry is needed unless you explicitly opt into the legacy `emergent` provider.

From the repository root in Bash, create a virtual environment and install both requirements files:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt -r requirements_streamlit.txt
```

To also run the offline unit tests in the same environment:

```bash
python -m pip install pytest
pytest -v
```

## 2. Configure the backend

If you have no local configuration yet, copy [the example](backend/.env.example) to `backend/.env`. Keep `backend/.env` untracked and private.

```bash
cp -n backend/.env.example backend/.env
```

Configure MongoDB and at least one LLM provider key:

| Variable | Local setting |
| --- | --- |
| `MONGO_URL` | `mongodb://localhost:27017` for a local MongoDB instance (required) |
| `DB_NAME` | A dedicated database such as `ai_chatbot` (required) |
| `CORS_ORIGINS` | `http://localhost:8501` by default (comma-separated origins) |
| `LLM_PROVIDER` | `auto` (default: `anthropic` -> `openai` -> `emergent`), `anthropic`, `openai`, or `emergent` |
| `LLM_MODEL` | Optional model override (defaults: `claude-sonnet-4-5-20250929` for Anthropic/Emergent, `gpt-4o-mini` for OpenAI) |
| `ANTHROPIC_API_KEY` | Anthropic API key (used by `anthropic` or `auto`) |
| `OPENAI_API_KEY` | OpenAI or OpenAI-compatible API key (used by `openai` or `auto`) |
| `OPENAI_BASE_URL` | Optional OpenAI-compatible base URL (default: `https://api.openai.com/v1`) |
| `EMERGENT_LLM_KEY` | Optional legacy Emergent key (only used with optional `emergentintegrations` package installed) |

## 3. Start FastAPI

In the same terminal, run the backend from the repository root:

```bash
python -m uvicorn backend.server:app --host 127.0.0.1 --port 8001 --reload
```

Keep the process running. Verify it started by checking [the health endpoint](http://localhost:8001/api/health) or [the API docs](http://localhost:8001/docs).

## 4. Start Streamlit

Open a second terminal at the repository root:

```bash
source .venv/bin/activate
./run_streamlit.sh
```

Optional frontend environment overrides before running `./run_streamlit.sh`:

- `BACKEND_URL` (default: `http://localhost:8001`)
- `STREAMLIT_SERVER_ADDRESS` (default: `127.0.0.1`)
- `STREAMLIT_SERVER_PORT` (default: `8501`)
- `APP_MODEL_LABEL` (default: `FastAPI · Streamlit · Configurable LLM`)

Open [http://127.0.0.1:8501](http://127.0.0.1:8501) and create a chat. Sending a prompt uses the configured model service and may incur charges. Keep private data out of the demo. See [the README](README.md) for API endpoints, validation rules, auto-titling, and security notes.
