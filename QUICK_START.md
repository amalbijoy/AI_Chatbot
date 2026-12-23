# AI Chatbot - Quick Start Guide

## Project Overview
A full-stack AI chatbot powered by Claude Sonnet 4.5, built with FastAPI (backend) and Streamlit (frontend), featuring multi-turn conversations with context memory and MongoDB persistence.

## Repository Structure
```
AI_Chatbot/
├── backend/
│   ├── server.py           # FastAPI application
│   ├── requirements.txt    # Backend dependencies
│   └── .env.example        # Environment configuration template
├── tests/                  # Offline unit tests (mocked DB/LLM/Streamlit)
├── backend_test.py         # Manual end-to-end API smoke script
├── streamlit_app.py        # Streamlit frontend
├── requirements_streamlit.txt
├── run_streamlit.sh        # Streamlit startup script
├── README.md               # Detailed documentation
└── PROJECT_REPORT.md       # Complete project report
```

## Quick Setup

### Prerequisites
- Python 3.9+
- MongoDB running on localhost:27017

### Installation

1. **Install Backend Dependencies**
```bash
cd backend
python -m pip install -r requirements.txt
```

Note: `emergentintegrations==0.1.0` is not hosted on public PyPI and must be provided by the Emergent runtime or a private package index.

2. **Configure Backend Environment**
Create `backend/.env` from `backend/.env.example`:
```bash
cp .env.example .env
```
Set `MONGO_URL`, `DB_NAME`, `CORS_ORIGINS`, and `EMERGENT_LLM_KEY` before starting the backend.

3. **Install Frontend Dependencies**
```bash
cd ..
python -m pip install -r requirements_streamlit.txt
```

4. **Start Backend Server**
```bash
cd backend
uvicorn server:app --host 0.0.0.0 --port 8001 --reload
```

5. **Start Streamlit Frontend**
```bash
export BACKEND_URL=http://localhost:8001
./run_streamlit.sh
```
By default `run_streamlit.sh` binds to `127.0.0.1:8501` (override with `STREAMLIT_SERVER_ADDRESS` and `STREAMLIT_SERVER_PORT`).

6. **Access Application**
- Frontend: http://localhost:8501
- API Docs: http://localhost:8001/docs

## Key Features
- Real-time AI conversations with Claude Sonnet 4.5
- Multi-turn context memory
- Multiple chat sessions
- MongoDB persistence
- Clean Streamlit UI
- RESTful API

## Technology Stack
- **Backend**: FastAPI, Python
- **Frontend**: Streamlit
- **Database**: MongoDB
- **AI**: Claude Sonnet 4.5 (Anthropic)

## API Endpoints
- `POST /api/chat` - Send message
- `POST /api/chat/sessions` - Create session
- `GET /api/chat/sessions` - List sessions
- `GET /api/chat/sessions/{id}/messages` - Get messages
- `DELETE /api/chat/sessions/{id}` - Delete session

## Testing
Run offline unit tests (no MongoDB or API keys required):
```bash
pytest -q
```
Run the manual end-to-end API smoke test against a live backend and MongoDB instance:
```bash
python backend_test.py http://localhost:8001
```

## Documentation
- `README.md` - Setup and usage instructions
- `PROJECT_REPORT.md` - Comprehensive project report with architecture, design decisions, and screenshots

## GitHub Submission
1. Create GitHub repository
2. Push all code files
3. Include README.md (without emojis)
4. Ensure .env is in .gitignore
5. Add LICENSE file

## Contact
For questions or issues, refer to PROJECT_REPORT.md for detailed documentation.
