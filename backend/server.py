import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi import Path as FastAPIPath
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.middleware.cors import CORSMiddleware

try:
    from backend.llm_client import (
        LLMConfigError,
        LLMResponseError,
        generate_reply,
        get_llm_health_info,
        resolve_llm_config,
    )
except ImportError:
    from llm_client import (
        LLMConfigError,
        LLMResponseError,
        generate_reply,
        get_llm_health_info,
        resolve_llm_config,
    )

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

# Configure logging before routes reference it
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
MAX_CONTEXT_MESSAGES = 10
DEFAULT_SESSION_TITLE = "New Chat"
MAX_SESSION_TITLE_LENGTH = 60


def parse_timestamp(value):
    """Parse ISO-8601 timestamps stored in MongoDB, including trailing 'Z'."""
    if isinstance(value, str):
        normalized = f"{value[:-1]}+00:00" if value.endswith("Z") else value
        return datetime.fromisoformat(normalized)
    return value


def parse_cors_origins(raw: str) -> List[str]:
    """Parse comma-separated CORS origins, ignoring blank entries."""
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def generate_session_title(
    message: str,
    max_length: int = MAX_SESSION_TITLE_LENGTH,
) -> str:
    """Create a concise session title from the first user message."""
    collapsed = " ".join(message.split())
    if not collapsed:
        return DEFAULT_SESSION_TITLE
    if len(collapsed) <= max_length:
        return collapsed

    limit = max_length - 3
    truncated = collapsed[:limit]
    if collapsed[limit] != " " and " " in truncated:
        word_bounded = truncated.rsplit(" ", 1)[0].rstrip()
        if len(word_bounded) >= limit // 2:
            truncated = word_bounded
    return f"{truncated.rstrip()}..."


# MongoDB connection
mongo_url = os.environ.get("MONGO_URL", "").strip()
db_name = os.environ.get("DB_NAME", "").strip()
if not mongo_url or not db_name:
    raise RuntimeError("MONGO_URL and DB_NAME environment variables must be set")
client = AsyncIOMotorClient(mongo_url)
db = client[db_name]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    client.close()


# Create the main app without a prefix
app = FastAPI(lifespan=lifespan)

# Create a router with the /api prefix
api_router = APIRouter(prefix="/api")


# Define Models
class HealthResponse(BaseModel):
    status: str
    provider: Optional[str] = None
    model: Optional[str] = None


class StatusCheck(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    client_name: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class StatusCheckCreate(BaseModel):
    client_name: str = Field(min_length=1, max_length=200)

    @field_validator("client_name")
    @classmethod
    def validate_client_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("client_name cannot be blank")
        return stripped


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    session_id: str
    role: str  # 'user' or 'assistant'
    content: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ChatSession(BaseModel):
    model_config = ConfigDict(extra="ignore")

    session_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    title: str = DEFAULT_SESSION_TITLE
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=10000)
    session_id: Optional[str] = Field(default=None, min_length=1, max_length=100)

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message cannot be blank")
        return value

    @field_validator("session_id")
    @classmethod
    def validate_session_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if not SESSION_ID_PATTERN.fullmatch(value):
            raise ValueError(
                "session_id may only contain letters, numbers, hyphens, and underscores"
            )
        return value


class ChatResponse(BaseModel):
    session_id: str
    user_message: str
    assistant_message: str
    timestamp: datetime


# Add your routes to the router instead of directly to app
@api_router.get("/")
async def root():
    return {"message": "Hello World"}


@api_router.get("/health", response_model=HealthResponse)
async def health():
    """Return service health and active LLM provider/model metadata without secrets."""
    info = get_llm_health_info()
    return HealthResponse(
        status="ok",
        provider=info["provider"],
        model=info["model"],
    )


@api_router.post("/status", response_model=StatusCheck)
async def create_status_check(input: StatusCheckCreate):
    status_dict = input.model_dump()
    status_obj = StatusCheck(**status_dict)

    # Convert to dict and serialize datetime to ISO string for MongoDB
    doc = status_obj.model_dump()
    doc["timestamp"] = doc["timestamp"].isoformat()

    _ = await db.status_checks.insert_one(doc)
    return status_obj


@api_router.get("/status", response_model=List[StatusCheck])
async def get_status_checks():
    # Exclude MongoDB's _id field and return newest status checks first
    status_checks = (
        await db.status_checks.find({}, {"_id": 0})
        .sort("timestamp", -1)
        .to_list(1000)
    )

    # Convert ISO string timestamps back to datetime objects
    for check in status_checks:
        check["timestamp"] = parse_timestamp(check["timestamp"])

    return status_checks


# Chat endpoints
@api_router.post("/chat/sessions", response_model=ChatSession)
async def create_chat_session():
    """Create a new chat session."""
    session = ChatSession()
    doc = session.model_dump()
    doc["created_at"] = doc["created_at"].isoformat()
    doc["updated_at"] = doc["updated_at"].isoformat()

    await db.chat_sessions.insert_one(doc)
    return session


@api_router.get("/chat/sessions", response_model=List[ChatSession])
async def get_chat_sessions():
    """Get all chat sessions."""
    sessions = (
        await db.chat_sessions.find({}, {"_id": 0})
        .sort("updated_at", -1)
        .to_list(1000)
    )

    for session in sessions:
        session["created_at"] = parse_timestamp(session["created_at"])
        session["updated_at"] = parse_timestamp(session["updated_at"])

    return sessions


@api_router.get(
    "/chat/sessions/{session_id}/messages",
    response_model=List[ChatMessage],
)
async def get_chat_messages(
    session_id: str = FastAPIPath(
        ...,
        min_length=1,
        max_length=100,
        pattern=SESSION_ID_PATTERN.pattern,
    )
):
    """Get all messages for an existing session in chronological order."""
    existing_session = await db.chat_sessions.find_one(
        {"session_id": session_id},
        {"_id": 0},
    )
    if existing_session is None:
        raise HTTPException(status_code=404, detail="Session not found")

    messages = (
        await db.chat_messages.find(
            {"session_id": session_id},
            {"_id": 0},
        )
        .sort([("timestamp", 1), ("_id", 1)])
        .to_list(1000)
    )

    for msg in messages:
        msg["timestamp"] = parse_timestamp(msg["timestamp"])

    return messages


@api_router.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    """Send a message and get AI response."""
    try:
        # Validate LLM provider configuration and API key before touching MongoDB
        config = resolve_llm_config()

        # Validate existing session or prepare a new session in memory
        new_session: Optional[ChatSession] = None
        should_update_title = False
        if request.session_id:
            session_id = request.session_id
            existing_session = await db.chat_sessions.find_one(
                {"session_id": session_id},
                {"_id": 0},
            )
            if existing_session is None:
                raise HTTPException(status_code=404, detail="Session not found")

            # Fetch latest context messages descending, then restore chronological order
            history_messages = (
                await db.chat_messages.find(
                    {"session_id": session_id},
                    {"_id": 0},
                )
                .sort([("timestamp", -1), ("_id", -1)])
                .to_list(MAX_CONTEXT_MESSAGES)
            )
            history_messages.reverse()
            should_update_title = (
                existing_session.get("title") == DEFAULT_SESSION_TITLE
                and not history_messages
            )
        else:
            new_session = ChatSession(title=generate_session_title(request.message))
            session_id = new_session.session_id
            history_messages = []

        # Call configured LLM provider before persisting any DB writes
        assistant_response = await generate_reply(
            config,
            session_id=session_id,
            history_messages=history_messages,
            user_message=request.message,
        )
        if not isinstance(assistant_response, str) or not assistant_response.strip():
            raise LLMResponseError("LLM provider returned an empty or invalid response")

        # Build and validate both messages before persisting anything
        user_timestamp = datetime.now(timezone.utc)
        assistant_timestamp = max(
            datetime.now(timezone.utc),
            user_timestamp + timedelta(microseconds=1),
        )
        user_message = ChatMessage(
            session_id=session_id,
            role="user",
            content=request.message,
            timestamp=user_timestamp,
        )
        assistant_message = ChatMessage(
            session_id=session_id,
            role="assistant",
            content=assistant_response,
            timestamp=assistant_timestamp,
        )

        # Persist new session only after the LLM call succeeds
        if new_session is not None:
            new_session.updated_at = assistant_timestamp
            session_doc = new_session.model_dump()
            session_doc["created_at"] = session_doc["created_at"].isoformat()
            session_doc["updated_at"] = session_doc["updated_at"].isoformat()
            await db.chat_sessions.insert_one(session_doc)

        # Save user message
        user_doc = user_message.model_dump()
        user_doc["timestamp"] = user_doc["timestamp"].isoformat()
        await db.chat_messages.insert_one(user_doc)

        # Save assistant message
        assistant_doc = assistant_message.model_dump()
        assistant_doc["timestamp"] = assistant_doc["timestamp"].isoformat()
        await db.chat_messages.insert_one(assistant_doc)

        # Update existing session timestamp (and title on first message to "New Chat")
        if new_session is None:
            update_fields = {"updated_at": assistant_timestamp.isoformat()}
            if should_update_title:
                update_fields["title"] = generate_session_title(request.message)
            await db.chat_sessions.update_one(
                {"session_id": session_id},
                {"$set": update_fields},
            )

        return ChatResponse(
            session_id=session_id,
            user_message=request.message,
            assistant_message=assistant_response,
            timestamp=assistant_timestamp,
        )

    except LLMConfigError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from None
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error in chat endpoint")
        raise HTTPException(status_code=500, detail="Internal server error") from exc


@api_router.delete("/chat/sessions/{session_id}")
async def delete_chat_session(
    session_id: str = FastAPIPath(
        ...,
        min_length=1,
        max_length=100,
        pattern=SESSION_ID_PATTERN.pattern,
    )
):
    """Delete a chat session and its messages."""
    messages_result = await db.chat_messages.delete_many({"session_id": session_id})
    session_result = await db.chat_sessions.delete_one({"session_id": session_id})
    if session_result.deleted_count == 0 and messages_result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"message": "Session deleted successfully"}


# Include the router in the main app
app.include_router(api_router)

cors_origins = parse_cors_origins(os.environ.get("CORS_ORIGINS", "http://localhost:8501"))
app.add_middleware(
    CORSMiddleware,
    allow_credentials="*" not in cors_origins,
    allow_origins=cors_origins,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type"],
)
