import streamlit as st
import requests
import os
from datetime import datetime, timezone
from urllib.parse import quote

# Configure page
st.set_page_config(
    page_title="AI Chatbot",
    page_icon="🤖",
    layout="wide"
)

# Get backend URL from environment
BACKEND_URL = os.environ.get('BACKEND_URL', 'http://localhost:8001').rstrip('/')
API_BASE = f"{BACKEND_URL}/api"
REQUEST_TIMEOUT = 10
CHAT_TIMEOUT = 60


def _session_url(session_id: str) -> str:
    """Build a safely URL-encoded session endpoint URL."""
    return f"{API_BASE}/chat/sessions/{quote(str(session_id), safe='')}"


def _format_api_error(response) -> str:
    """Format an API error response without exposing large raw response bodies."""
    try:
        data = response.json()
        if isinstance(data, dict) and data.get("detail"):
            return f"Error: {response.status_code} - {str(data['detail'])[:300]}"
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

# Custom CSS
st.markdown("""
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
""", unsafe_allow_html=True)

# Initialize session state
if 'current_session_id' not in st.session_state:
    st.session_state.current_session_id = None
if 'messages' not in st.session_state:
    st.session_state.messages = []
if 'sessions' not in st.session_state:
    st.session_state.sessions = []
if 'sessions_loaded' not in st.session_state:
    st.session_state.sessions_loaded = False

def load_sessions():
    """Load all chat sessions from backend"""
    try:
        response = requests.get(f"{API_BASE}/chat/sessions", timeout=REQUEST_TIMEOUT)
        if response.status_code == 200:
            data = response.json()
            if isinstance(data, list):
                st.session_state.sessions = data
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
        response = requests.get(f"{_session_url(session_id)}/messages", timeout=REQUEST_TIMEOUT)
        if response.status_code == 200:
            data = response.json()
            if isinstance(data, list):
                return data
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
            session = response.json()
            st.session_state.current_session_id = session['session_id']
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
    try:
        payload = {
            "message": message,
            "session_id": session_id
        }
        response = requests.post(f"{API_BASE}/chat", json=payload, timeout=CHAT_TIMEOUT)
        if response.status_code == 200:
            return response.json()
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
        col1, col2 = st.columns([5, 1])
        with col1:
            if st.button(
                f"💬 {session.get('title') or 'Untitled Chat'}",
                key=f"session_{session['session_id']}",
                use_container_width=True
            ):
                st.session_state.current_session_id = session['session_id']
                st.session_state.messages = load_messages(session['session_id'])
                st.rerun()
        with col2:
            if st.button(
                "❌",
                key=f"delete_{session['session_id']}",
                help="Delete this chat",
                use_container_width=True
            ):
                if delete_session(session['session_id']):
                    st.success("Deleted!")
                    st.rerun()

# Main content
st.markdown("""
<div class="chat-header">
    <h1>AI Chatbot</h1>
    <p>Powered by Claude Sonnet 4.5</p>
</div>
""", unsafe_allow_html=True)

# Check if session exists
if not st.session_state.current_session_id:
    st.info("👈 Click 'New Chat' in the sidebar to start a conversation!")
else:
    # Display chat messages
    for message in st.session_state.messages:
        with st.chat_message(message['role']):
            st.write(message['content'])
            formatted_ts = format_timestamp(message.get('timestamp'))
            if formatted_ts:
                st.caption(formatted_ts)
    
    # Chat input
    if prompt := st.chat_input("Type your message here..."):
        # Display user message while awaiting response
        with st.chat_message("user"):
            st.write(prompt)
        
        # Get AI response before persisting into session state
        with st.spinner("Thinking..."):
            response = send_message(prompt, st.session_state.current_session_id)
        
        if response:
            user_ts = datetime.now(timezone.utc).isoformat()
            st.session_state.messages.append({
                "role": "user",
                "content": prompt,
                "timestamp": user_ts
            })

            # Display assistant message
            with st.chat_message("assistant"):
                st.write(response['assistant_message'])
            
            # Add assistant message to state
            st.session_state.messages.append({
                "role": "assistant",
                "content": response['assistant_message'],
                "timestamp": response['timestamp']
            })
            
            # Reload sessions to update timestamps
            load_sessions()
            
            st.rerun()

# Footer
st.markdown("---")
st.markdown("""
<div style="text-align: center; color: #666;">
    <p>Built with FastAPI, Streamlit, and Claude Sonnet 4.5</p>
</div>
""", unsafe_allow_html=True)