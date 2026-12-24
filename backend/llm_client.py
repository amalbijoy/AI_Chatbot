"""Multi-provider LLM client for the AI Chatbot backend."""

import inspect
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

import httpx

DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful AI assistant. Provide clear, concise, and friendly responses. "
    "Remember the conversation context and refer to previous messages when relevant."
)

DEFAULT_MODELS: Dict[str, str] = {
    "anthropic": "claude-sonnet-4-5-20250929",
    "openai": "gpt-4o-mini",
    "emergent": "claude-sonnet-4-5-20250929",
}

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_LLM_TIMEOUT = 60.0
DEFAULT_ANTHROPIC_MAX_TOKENS = 4096
SUPPORTED_PROVIDERS = ("anthropic", "openai", "emergent")


class LLMConfigError(Exception):
    """Safe-to-report configuration or missing optional dependency error."""


class LLMResponseError(RuntimeError):
    """Raised when an LLM provider returns an empty or malformed response."""


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    model: str
    api_key: str = field(repr=False)
    openai_base_url: str = DEFAULT_OPENAI_BASE_URL


def resolve_llm_config() -> LLMConfig:
    """Resolve the active LLM provider, model, and API key from environment."""
    raw_provider = os.environ.get("LLM_PROVIDER", "auto").strip().lower() or "auto"
    model_override = os.environ.get("LLM_MODEL", "").strip()
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    emergent_key = os.environ.get("EMERGENT_LLM_KEY", "").strip()
    openai_base_url = (
        os.environ.get("OPENAI_BASE_URL", "").strip() or DEFAULT_OPENAI_BASE_URL
    ).rstrip("/")

    if raw_provider == "auto":
        if anthropic_key:
            provider, api_key = "anthropic", anthropic_key
        elif openai_key:
            provider, api_key = "openai", openai_key
        elif emergent_key:
            provider, api_key = "emergent", emergent_key
        else:
            raise LLMConfigError("API key not configured")
    elif raw_provider == "anthropic":
        provider, api_key = "anthropic", anthropic_key
    elif raw_provider == "openai":
        provider, api_key = "openai", openai_key
    elif raw_provider == "emergent":
        provider, api_key = "emergent", emergent_key
    else:
        raise LLMConfigError("Unsupported LLM provider configured")

    if not api_key:
        raise LLMConfigError("API key not configured")

    if provider == "openai" and not openai_base_url.startswith(("http://", "https://")):
        raise LLMConfigError("OPENAI_BASE_URL must start with http:// or https://")

    model = model_override or DEFAULT_MODELS[provider]
    return LLMConfig(
        provider=provider,
        model=model,
        api_key=api_key,
        openai_base_url=openai_base_url,
    )


def get_llm_health_info() -> Dict[str, Optional[str]]:
    """Return non-sensitive active provider and model metadata for health checks."""
    raw_provider = os.environ.get("LLM_PROVIDER", "auto").strip().lower() or "auto"
    model_override = os.environ.get("LLM_MODEL", "").strip()

    provider: Optional[str]
    if raw_provider == "auto":
        if os.environ.get("ANTHROPIC_API_KEY", "").strip():
            provider = "anthropic"
        elif os.environ.get("OPENAI_API_KEY", "").strip():
            provider = "openai"
        elif os.environ.get("EMERGENT_LLM_KEY", "").strip():
            provider = "emergent"
        else:
            provider = None
    elif raw_provider in SUPPORTED_PROVIDERS:
        provider = raw_provider
    else:
        provider = None

    if provider is None:
        model: Optional[str] = model_override or None
    else:
        model = model_override or DEFAULT_MODELS[provider]

    return {"provider": provider, "model": model}


def build_structured_messages(
    history_messages: Sequence[Mapping[str, Any]],
    user_message: str,
    *,
    enforce_anthropic_order: bool = False,
) -> List[Dict[str, str]]:
    """Build structured chat messages from history plus the current user message."""
    messages: List[Dict[str, str]] = []
    for msg in history_messages:
        content = msg.get("content", "")
        if not isinstance(content, str) or not content.strip():
            continue
        role = "user" if msg.get("role") == "user" else "assistant"
        messages.append({"role": role, "content": content})

    messages.append({"role": "user", "content": user_message})

    if not enforce_anthropic_order:
        return messages

    # Anthropic Messages API expects the conversation to start with a user turn
    # and alternate roles cleanly.
    while len(messages) > 1 and messages[0]["role"] != "user":
        messages.pop(0)

    normalized: List[Dict[str, str]] = []
    for msg in messages:
        if normalized and normalized[-1]["role"] == msg["role"]:
            normalized[-1] = {
                "role": msg["role"],
                "content": f"{normalized[-1]['content']}\n\n{msg['content']}",
            }
        else:
            normalized.append(msg)
    return normalized


def _validate_reply(reply: Any) -> str:
    if not isinstance(reply, str) or not reply.strip():
        raise LLMResponseError("LLM provider returned an empty or invalid response")
    return reply


async def _call_anthropic(
    config: LLMConfig,
    history_messages: Sequence[Mapping[str, Any]],
    user_message: str,
    system_prompt: str,
    timeout: float,
) -> str:
    try:
        import anthropic
    except ImportError as exc:
        raise LLMConfigError(
            "Anthropic provider requires the 'anthropic' package, "
            "which is not installed"
        ) from exc

    messages = build_structured_messages(
        history_messages,
        user_message,
        enforce_anthropic_order=True,
    )

    client = anthropic.AsyncAnthropic(api_key=config.api_key, timeout=timeout)
    try:
        response = await client.messages.create(
            model=config.model,
            max_tokens=DEFAULT_ANTHROPIC_MAX_TOKENS,
            system=system_prompt,
            messages=messages,
        )
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close_result = close()
            if inspect.isawaitable(close_result):
                await close_result

    content_blocks = getattr(response, "content", None)
    if not content_blocks:
        raise LLMResponseError("Anthropic API returned no content blocks")

    text_parts: List[str] = []
    for block in content_blocks:
        if isinstance(block, Mapping):
            block_type = block.get("type")
            text = block.get("text")
        else:
            block_type = getattr(block, "type", None)
            text = getattr(block, "text", None)
        if block_type in (None, "text") and isinstance(text, str):
            text_parts.append(text)

    return _validate_reply("".join(text_parts))


async def _call_openai(
    config: LLMConfig,
    history_messages: Sequence[Mapping[str, Any]],
    user_message: str,
    system_prompt: str,
    timeout: float,
) -> str:
    structured_messages = build_structured_messages(
        history_messages,
        user_message,
        enforce_anthropic_order=False,
    )
    payload = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            *structured_messages,
        ],
    }
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
    }
    url = f"{config.openai_base_url}/chat/completions"

    async with httpx.AsyncClient(timeout=timeout) as http_client:
        response = await http_client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()

    choices = data.get("choices") if isinstance(data, Mapping) else None
    if not isinstance(choices, list) or not choices:
        raise LLMResponseError("OpenAI API returned no choices")

    first_choice = choices[0]
    message = first_choice.get("message") if isinstance(first_choice, Mapping) else None
    content = message.get("content") if isinstance(message, Mapping) else None

    if isinstance(content, list):
        text_parts = [
            part.get("text", "")
            for part in content
            if isinstance(part, Mapping)
            and part.get("type") in (None, "text")
            and isinstance(part.get("text"), str)
        ]
        content = "".join(text_parts)

    return _validate_reply(content)


async def _call_emergent(
    config: LLMConfig,
    session_id: str,
    history_messages: Sequence[Mapping[str, Any]],
    user_message: str,
    system_prompt: str,
) -> str:
    try:
        from emergentintegrations.llm.chat import LlmChat, UserMessage
    except ImportError as exc:
        raise LLMConfigError(
            "Emergent provider requires the optional 'emergentintegrations' package, "
            "which is not installed"
        ) from exc

    context_messages: List[str] = []
    for msg in history_messages:
        role = "User" if msg.get("role") == "user" else "Assistant"
        context_messages.append(f"{role}: {msg.get('content', '')}")

    if context_messages:
        context_text = "\n".join(context_messages)
        full_prompt = f"Previous conversation:\n{context_text}\n\nUser: {user_message}"
    else:
        full_prompt = user_message

    chat_instance = LlmChat(
        api_key=config.api_key,
        session_id=session_id,
        system_message=system_prompt,
    ).with_model("anthropic", config.model)

    user_msg = UserMessage(text=full_prompt)
    assistant_response = await chat_instance.send_message(user_msg)
    return _validate_reply(assistant_response)


async def generate_reply(
    config: LLMConfig,
    *,
    session_id: str,
    history_messages: Sequence[Mapping[str, Any]],
    user_message: str,
    system_prompt: str = DEFAULT_SYSTEM_PROMPT,
    timeout: float = DEFAULT_LLM_TIMEOUT,
) -> str:
    """Generate a validated non-empty assistant reply using the configured provider."""
    if config.provider == "anthropic":
        return await _call_anthropic(
            config,
            history_messages,
            user_message,
            system_prompt,
            timeout,
        )
    if config.provider == "openai":
        return await _call_openai(
            config,
            history_messages,
            user_message,
            system_prompt,
            timeout,
        )
    if config.provider == "emergent":
        return await _call_emergent(
            config,
            session_id,
            history_messages,
            user_message,
            system_prompt,
        )
    raise LLMConfigError("Unsupported LLM provider configured")
