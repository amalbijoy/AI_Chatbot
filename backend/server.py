from contextlib import asynccontextmanager
from fastapi import FastAPI, APIRouter, HTTPException, Path as FastAPIPath
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
import re
from pathlib import Path
from pydantic import BaseModel, Field, ConfigDict, field_validator
from typing import List, Optional
import uuid
from datetime import datetime, timedelta, timezone
from emergentintegrations.llm.chat import LlmChat, UserMessage

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# Configure logging before routes reference it
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
MAX_CONTEXT_MESSAGES = 10


def parse_timestamp(value):
    """Parse ISO-8601 timestamps stored in MongoDB, including trailing 'Z'."""
    if isinstance(value, str):
        normalized = f"{value[:-1]}+00:00" if value.endswith("Z") else value
        return datetime.fromisoformat(normalized)
    return value


def parse_cors_origins(raw: str) -> List[str]:
    """Parse comma-separated CORS origins, ignoring blank entries."""
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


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
    title: str = "New Chat"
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
            raise ValueError("session_id may only contain letters, numbers, hyphens, and underscores")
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

@api_router.post("/status", response_model=StatusCheck)
async def create_status_check(input: StatusCheckCreate):
    status_dict = input.model_dump()
    status_obj = StatusCheck(**status_dict)
    
    # Convert to dict and serialize datetime to ISO string for MongoDB
    doc = status_obj.model_dump()
    doc['timestamp'] = doc['timestamp'].isoformat()
    
    _ = await db.status_checks.insert_one(doc)
    return status_obj

@api_router.get("/status", response_model=List[StatusCheck])
async def get_status_checks():
    # Exclude MongoDB's _id field from the query results
    status_checks = await db.status_checks.find({}, {"_id": 0}).to_list(1000)
    
    # Convert ISO string timestamps back to datetime objects
    for check in status_checks:
        check['timestamp'] = parse_timestamp(check['timestamp'])
    
    return status_checks

# Chat endpoints
@api_router.post("/chat/sessions", response_model=ChatSession)
async def create_chat_session():
    """Create a new chat session"""
    session = ChatSession()
    doc = session.model_dump()
    doc['created_at'] = doc['created_at'].isoformat()
    doc['updated_at'] = doc['updated_at'].isoformat()
    
    await db.chat_sessions.insert_one(doc)
    return session

@api_router.get("/chat/sessions", response_model=List[ChatSession])
async def get_chat_sessions():
    """Get all chat sessions"""
    sessions = await db.chat_sessions.find({}, {"_id": 0}).sort("updated_at", -1).to_list(1000)
    
    for session in sessions:
        session['created_at'] = parse_timestamp(session['created_at'])
        session['updated_at'] = parse_timestamp(session['updated_at'])
    
    return sessions

@api_router.get("/chat/sessions/{session_id}/messages", response_model=List[ChatMessage])
async def get_chat_messages(
    session_id: str = FastAPIPath(..., min_length=1, max_length=100)
):
    """Get all messages for a session"""
    messages = await db.chat_messages.find(
        {"session_id": session_id},
        {"_id": 0}
    ).sort([("timestamp", 1), ("_id", 1)]).to_list(1000)
    
    for msg in messages:
        msg['timestamp'] = parse_timestamp(msg['timestamp'])
    
    return messages

@api_router.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    """Send a message and get AI response"""
    try:
        # Validate API key before touching database state
        api_key = os.environ.get("EMERGENT_LLM_KEY", "").strip()
        if not api_key:
            raise HTTPException(status_code=500, detail="API key not configured")

        # Validate existing session or prepare a new session in memory
        new_session: Optional[ChatSession] = None
        if request.session_id:
            session_id = request.session_id
            existing_session = await db.chat_sessions.find_one(
                {"session_id": session_id},
                {"_id": 0}
            )
            if existing_session is None:
                raise HTTPException(status_code=404, detail="Session not found")

            # Fetch the latest context messages in descending order, then restore chronological order
            history_messages = await db.chat_messages.find(
                {"session_id": session_id},
                {"_id": 0}
            ).sort([("timestamp", -1), ("_id", -1)]).to_list(MAX_CONTEXT_MESSAGES)
            history_messages.reverse()
        else:
            new_session = ChatSession()
            session_id = new_session.session_id
            history_messages = []
        
        # Build context from history
        context_messages = []
        for msg in history_messages:
            role = "User" if msg.get('role') == "user" else "Assistant"
            context_messages.append(f"{role}: {msg.get('content', '')}")
        
        # Create full prompt with context
        if context_messages:
            context_text = "\n".join(context_messages)
            full_prompt = f"Previous conversation:\n{context_text}\n\nUser: {request.message}"
        else:
            full_prompt = request.message
        
        # Create LLM chat instance
        chat_instance = LlmChat(
            api_key=api_key,
            session_id=session_id,
            system_message="You are a helpful AI assistant. Provide clear, concise, and friendly responses. Remember the conversation context and refer to previous messages when relevant."
        ).with_model("anthropic", "claude-sonnet-4-5-20250929")
        
        # Send message to Claude
        user_msg = UserMessage(text=full_prompt)
        assistant_response = await chat_instance.send_message(user_msg)

        # Build and validate both messages before persisting anything
        user_timestamp = datetime.now(timezone.utc)
        assistant_timestamp = max(
            datetime.now(timezone.utc),
            user_timestamp + timedelta(microseconds=1)
        )
        user_message = ChatMessage(
            session_id=session_id,
            role="user",
            content=request.message,
            timestamp=user_timestamp
        )
        assistant_message = ChatMessage(
            session_id=session_id,
            role="assistant",
            content=assistant_response,
            timestamp=assistant_timestamp
        )

        # Persist new session only after the LLM call succeeds
        if new_session is not None:
            new_session.updated_at = assistant_timestamp
            session_doc = new_session.model_dump()
            session_doc['created_at'] = session_doc['created_at'].isoformat()
            session_doc['updated_at'] = session_doc['updated_at'].isoformat()
            await db.chat_sessions.insert_one(session_doc)

        # Save user message
        user_doc = user_message.model_dump()
        user_doc['timestamp'] = user_doc['timestamp'].isoformat()
        await db.chat_messages.insert_one(user_doc)
        
        # Save assistant message
        assistant_doc = assistant_message.model_dump()
        assistant_doc['timestamp'] = assistant_doc['timestamp'].isoformat()
        await db.chat_messages.insert_one(assistant_doc)
        
        # Update existing session timestamp
        if new_session is None:
            await db.chat_sessions.update_one(
                {"session_id": session_id},
                {"$set": {"updated_at": assistant_timestamp.isoformat()}}
            )
        
        return ChatResponse(
            session_id=session_id,
            user_message=request.message,
            assistant_message=assistant_response,
            timestamp=assistant_timestamp
        )
    
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error in chat endpoint")
        raise HTTPException(status_code=500, detail="Internal server error")

@api_router.delete("/chat/sessions/{session_id}")
async def delete_chat_session(
    session_id: str = FastAPIPath(..., min_length=1, max_length=100)
):
    """Delete a chat session and its messages"""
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