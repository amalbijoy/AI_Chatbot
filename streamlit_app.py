import html
import os
from datetime import datetime, timezone
from urllib.parse import quote

import requests
import streamlit as st

# Configure page
st.set_page_config(
    page_title="AI Chatbot",
    page_icon="🤖",
    layout="wide",
)

# Get backend URL and UI label from environment
BACKEND_URL = os.environ.get("BACKEND_URL", "http://localhost:8001").rstrip("/")
API_BASE = f"{BACKEND_URL}/api"
APP_MODEL_LABEL = (
    os.environ.get("APP_MODEL_LABEL", "").strip()
    or "FastAPI · Streamlit · Configurable LLM"
)
REQUEST_TIMEOUT = 10
CHAT_TIMEOUT = 60


def _session_url(session_id: str) -> str:
    """Build a safely URL-encoded session endpoint URL."""
    return f"{API_BASE}/chat/sessions/{quote(str(session_id), safe='')}"


def _format_api_error(response) -> str:
    """Format an API error response without exposing large raw response bodies."""
    try:
        data = response.json()
        if isinstance(data, dict):
            detail = data.get("detail")
            if detail:
                return f"Error: {response.status_code} - {str(detail)[:300]}"
    except ValueError:
        pass
    return f"Error: {response.status_code}"


def format_timestamp(value) -> str:
    """Format an ISO-8601 timestamp string for display, handling trailing 'Z'."""
    if not isinstance(value, str) or not value:
        return ""
    try:
        normalized = f"{value[:-1]}+00:00" if value.endswith("Z") else value
        return datetime.fromisoformat(normalized).strftime("%I:%M %p")
    except ValueError:
        return ""


def _is_valid_session(item) -> bool:
    """Return True if a session item is a dict with a non-empty string session_id."""
    if not isinstance(item, dict):
        return False
    session_id = item.get("session_id")
    return isinstance(session_id, str) and bool(session_id.strip())


def _is_valid_message(item) -> bool:
    """Return True if a message item is a dict with role and content fields."""
    if not isinstance(item, dict):
        return False
    role = item.get("role")
    return isinstance(role, str) and bool(role.strip()) and item.get("content") is not None


# Custom CSS
st.markdown(
    """
<style>
    .main {
        background: linear-gradient(135deg, #f5f7fa 0%, #c3cfe2 100%);
    }
    .stChatMessage {
        border-radius: 10px;
        padding: 10px;
        margin: 5px 0;
    }
    .chat-header {
        background: linear-gradient(90deg, #667eea 0%, #764ba2 100%);
        color: white;
        padding: 20px;
        border-radius: 10px;
        text-align: center;
        margin-bottom: 20px;
    }
    .sidebar .sidebar-content {
        background: #f8f9fa;
    }
</style>
""",
    unsafe_allow_html=True,
)

# Initialize session state
if "current_session_id" not in st.session_state:
    st.session_state.current_session_id = None
if "messages" not in st.session_state:
    st.session_state.messages = []
if "sessions" not in st.session_state:
    st.session_state.sessions = []
if "sessions_loaded" not in st.session_state:
    st.session_state.sessions_loaded = False


def load_sessions():
    """Load all chat sessions from backend"""
    try:
        response = requests.get(f"{API_BASE}/chat/sessions", timeout=REQUEST_TIMEOUT)
        if response.status_code == 200:
            try:
                data = response.json()
            except ValueError:
                st.error("Error loading sessions: invalid JSON response")
                return
            if isinstance(data, list):
                st.session_state.sessions = [
                    item for item in data if _is_valid_session(item)
                ]
                st.session_state.sessions_loaded = True
            else:
                st.error("Error loading sessions: unexpected response format")
        else:
            st.error(_format_api_error(response))
    except Exception as e:
        st.error(f"Error loading sessions: {str(e)}")


def load_messages(session_id):
    """Load messages for a specific session"""
    try:
        response = requests.get(
            f"{_session_url(session_id)}/messages", timeout=REQUEST_TIMEOUT
        )
        if response.status_code == 200:
            try:
                data = response.json()
            except ValueError:
                st.error("Error loading messages: invalid JSON response")
                return []
            if isinstance(data, list):
                return [item for item in data if _is_valid_message(item)]
            st.error("Error loading messages: unexpected response format")
            return []
        st.error(_format_api_error(response))
        return []
    except Exception as e:
        st.error(f"Error loading messages: {str(e)}")
        return []


def create_new_session():
    """Create a new chat session"""
    try:
        response = requests.post(f"{API_BASE}/chat/sessions", timeout=REQUEST_TIMEOUT)
        if response.status_code == 200:
            try:
                session = response.json()
            except ValueError:
                st.error("Error creating session: invalid JSON response")
                return False
            if not _is_valid_session(session):
                st.error("Error creating session: unexpected response format")
                return False
            st.session_state.current_session_id = session.get("session_id")
            st.session_state.messages = []
            load_sessions()
            return True
        st.error(_format_api_error(response))
        return False
    except Exception as e:
        st.error(f"Error creating session: {str(e)}")
        return False


def send_message(message, session_id=None):
    """Send a message to the chatbot"""
    if not isinstance(message, str) or not message.strip():
        st.error("Please enter a message before sending.")
        return None
    try:
        payload = {
            "message": message.strip(),
            "session_id": session_id,
        }
        response = requests.post(f"{API_BASE}/chat", json=payload, timeout=CHAT_TIMEOUT)
        if response.status_code == 200:
            try:
                data = response.json()
            except ValueError:
                st.error("Error sending message: invalid JSON response")
                return None
            if not isinstance(data, dict):
                st.error("Error sending message: unexpected response format")
                return None
            assistant_message = data.get("assistant_message")
            timestamp = data.get("timestamp")
            if (
                not isinstance(assistant_message, str)
                or not assistant_message.strip()
                or not isinstance(timestamp, str)
                or not timestamp.strip()
            ):
                st.error("Error sending message: unexpected response format")
                return None
            return data
        else:
            st.error(_format_api_error(response))
            return None
    except Exception as e:
        st.error(f"Error sending message: {str(e)}")
        return None


def delete_session(session_id):
    """Delete a chat session"""
    try:
        response = requests.delete(_session_url(session_id), timeout=REQUEST_TIMEOUT)
        if response.status_code == 200:
            try:
                data = response.json()
            except ValueError:
                st.error("Error deleting session: invalid JSON response")
                return False
            if not isinstance(data, dict):
                st.error("Error deleting session: unexpected response format")
                return False
            load_sessions()
            if st.session_state.current_session_id == session_id:
                st.session_state.current_session_id = None
                st.session_state.messages = []
            return True
        st.error(_format_api_error(response))
        if response.status_code == 404:
            load_sessions()
            if st.session_state.current_session_id == session_id:
                st.session_state.current_session_id = None
                st.session_state.messages = []
        return False
    except Exception as e:
        st.error(f"Error deleting session: {str(e)}")
        return False


# Sidebar
with st.sidebar:
    st.markdown("### Chat Sessions")

    if st.button("➕ New Chat", use_container_width=True, type="primary"):
        if create_new_session():
            st.success("New chat created!")
            st.rerun()

    st.markdown("---")

    # Load sessions on first successful run
    if not st.session_state.sessions_loaded:
        load_sessions()

    # Display sessions
    for session in st.session_state.sessions:
        if not _is_valid_session(session):
            continue
        session_id = session.get("session_id")
        col1, col2 = st.columns([5, 1])
        with col1:
            if st.button(
                f"💬 {session.get('title') or 'Untitled Chat'}",
                key=f"session_{session_id}",
                use_container_width=True,
            ):
                st.session_state.current_session_id = session_id
                st.session_state.messages = load_messages(session_id)
                st.rerun()
        with col2:
            if st.button(
                "❌",
                key=f"delete_{session_id}",
                help="Delete this chat",
                use_container_width=True,
            ):
                if delete_session(session_id):
                    st.success("Deleted!")
                    st.rerun()

# Main content
escaped_model_label = html.escape(APP_MODEL_LABEL)
st.markdown(
    f"""
<div class="chat-header">
    <h1>AI Chatbot</h1>
    <p>{escaped_model_label}</p>
</div>
""",
    unsafe_allow_html=True,
)

# Check if session exists
if not st.session_state.current_session_id:
    st.info("👈 Click 'New Chat' in the sidebar to start a conversation!")
else:
    # Display chat messages
    for message in st.session_state.messages:
        if not _is_valid_message(message):
            continue
        role = message.get("role")
        content = message.get("content")
        with st.chat_message(role):
            st.write(content)
            formatted_ts = format_timestamp(message.get("timestamp"))
            if formatted_ts:
                st.caption(formatted_ts)

    # Chat input
    if prompt := st.chat_input("Type your message here..."):
        cleaned_prompt = prompt.strip()
        if not cleaned_prompt:
            st.error("Please enter a message before sending.")
        else:
            # Display user message while awaiting response
            with st.chat_message("user"):
                st.write(cleaned_prompt)

            # Get AI response before persisting into session state
            with st.spinner("Thinking..."):
                response = send_message(
                    cleaned_prompt, st.session_state.current_session_id
                )

            if isinstance(response, dict):
                assistant_message = response.get("assistant_message")
                assistant_timestamp = response.get("timestamp")
                if (
                    isinstance(assistant_message, str)
                    and assistant_message.strip()
                    and isinstance(assistant_timestamp, str)
                    and assistant_timestamp.strip()
                ):
                    st.session_state.current_session_id = (
                        response.get("session_id")
                        or st.session_state.current_session_id
                    )
                    user_ts = datetime.now(timezone.utc).isoformat()
                    st.session_state.messages.append(
                        {
                            "role": "user",
                            "content": cleaned_prompt,
                            "timestamp": user_ts,
                        }
                    )

                    # Display assistant message
                    with st.chat_message("assistant"):
                        st.write(assistant_message)

                    # Add assistant message to state
                    st.session_state.messages.append(
                        {
                            "role": "assistant",
                            "content": assistant_message,
                            "timestamp": assistant_timestamp,
                        }
                    )

                    # Reload sessions to update timestamps and titles
                    load_sessions()

                    st.rerun()
                else:
                    st.error("Error sending message: unexpected response format")

# Footer
st.markdown("---")
st.markdown(
    f"""
<div style="text-align: center; color: #666;">
    <p>AI Chatbot · {escaped_model_label}</p>
</div>
""",
    unsafe_allow_html=True,
)
