"""Local generation through Ollama's chat API.

The embedding provider in `memory.embeddings` only embeds; this module is the
generation side: chat messages, tool definitions and tool-call parsing. It is
deliberately best-effort — a failed model call must never take the API down.
"""

import time
from typing import Any, Dict, List, Optional

import httpx

from app.config import settings


class ChatProvider:
    _RETRY_AFTER_S = 60

    def __init__(self, base_url: str, model: str, timeout: int):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._down_until = 0.0

    @property
    def available(self) -> bool:
        return time.time() >= self._down_until

    def chat(
        self,
        messages: List[Dict[str, str]],
        tools: Optional[List[Dict[str, Any]]] = None,
        temperature: float = 0.1,
        num_predict: int = 800,
        model: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Return the assistant message, or None when Ollama is unavailable."""
        if not self.available:
            return None
        payload: Dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": num_predict},
        }
        if tools:
            payload["tools"] = tools
        try:
            r = httpx.post(
                f"{self.base_url}/api/chat",
                json=payload,
                timeout=self.timeout,
            )
            if r.status_code != 200:
                self._down_until = time.time() + self._RETRY_AFTER_S
                return None
            return r.json().get("message")
        except Exception:
            self._down_until = time.time() + self._RETRY_AFTER_S
            return None


def tool_arguments(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """First tool call's arguments, if the model called a tool."""
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, dict):
            return args
        if isinstance(args, str):
            try:
                import json

                parsed = json.loads(args)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                continue
    return None


_chat_provider: Optional[ChatProvider] = None


def get_chat_provider() -> ChatProvider:
    global _chat_provider
    if _chat_provider is None:
        _chat_provider = ChatProvider(
            settings.OLLAMA_BASE_URL,
            settings.OLLAMA_CHAT_MODEL,
            settings.OLLAMA_REQUEST_TIMEOUT,
        )
    return _chat_provider
