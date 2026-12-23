# Run AI Chatbot locally

To run tests without MongoDB or an API key, use the [offline instructions](README.md#offline-tests).

## 1. Prepare the environment

Use Python 3.11, a running MongoDB instance and an environment with access to `emergentintegrations==0.1.0`. The backend requires this package from Emergent or a configured private package source.

From the repository root in Bash, create a virtual environment and install the backend and frontend dependencies.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt -r requirements_streamlit.txt
```

## 2. Configure the backend

If you have no local configuration yet, copy [the example](backend/.env.example) to `backend/.env`. Keep the file private.

```bash
cp -n backend/.env.example backend/.env
```

| Variable | Local setting |
| --- | --- |
| `MONGO_URL` | `mongodb://localhost:27017` for a local MongoDB instance |
| `DB_NAME` | A dedicated database such as `ai_chatbot` |
| `EMERGENT_LLM_KEY` | A valid private key for model calls |
| `CORS_ORIGINS` | `http://localhost:8501` by default |

## 3. Start FastAPI

In the same terminal, run the following command from the repository root.

```bash
python -m uvicorn backend.server:app --host 127.0.0.1 --port 8001 --reload
```

Keep the process running. Open [the API docs](http://localhost:8001/docs) to check that FastAPI started.

## 4. Start Streamlit

Open a second terminal at the repository root.

```bash
source .venv/bin/activate
./run_streamlit.sh
```

Open [localhost:8501](http://localhost:8501) and create a chat. Sending a prompt uses the configured model service and may incur charges. Keep private data out of the demo. See [the README](README.md) for session behavior, API requests and limitations.
