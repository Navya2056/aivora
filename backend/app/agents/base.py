"""Agent adapter interface - the contract every AIVORA-connected agent implements."""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional


class AgentAdapter(ABC):
    """Standard internal adapter interface implemented by every connected agent."""

    @abstractmethod
    async def connect(self) -> None:
        """Open the connection to the agent runtime."""

    @abstractmethod
    async def get_capabilities(self) -> List[str]:
        """Return the capabilities this agent can perform."""

    @abstractmethod
    async def send_message(self, message: Dict[str, Any]) -> Any:
        """Deliver a AIVORA message envelope to the agent."""

    @abstractmethod
    async def get_status(self) -> Dict[str, Any]:
        """Return runtime status (state, current task, health)."""

    @abstractmethod
    async def disconnect(self) -> None:
        """Gracefully disconnect from the agent runtime."""


class OpenCodeAdapter(AgentAdapter):
    """Adapter for OpenCode coding agents (MCP / supported API)."""

    def __init__(self, agent_id: str, base_url: str = "http://localhost:8080"):
        self.agent_id = agent_id
        self.base_url = base_url

    async def connect(self) -> None:
        pass

    async def get_capabilities(self) -> List[str]:
        return ["coding", "code_review", "file_edit"]

    async def send_message(self, message: Dict[str, Any]) -> Any:
        return {"delivered": True, "adapter": "opencode"}

    async def get_status(self) -> Dict[str, Any]:
        return {"state": "idle", "adapter": "opencode"}

    async def disconnect(self) -> None:
        pass


class ClaudeCodeAdapter(AgentAdapter):
    """Adapter for Claude Code agents (MCP server)."""

    def __init__(self, agent_id: str, mcp_server_name: str = "AIVORA"):
        self.agent_id = agent_id
        self.mcp_server_name = mcp_server_name

    async def connect(self) -> None:
        pass

    async def get_capabilities(self) -> List[str]:
        return ["coding", "code_review"]

    async def send_message(self, message: Dict[str, Any]) -> Any:
        return {"delivered": True, "adapter": "claude_code", "mcp": self.mcp_server_name}

    async def get_status(self) -> Dict[str, Any]:
        return {"state": "idle", "adapter": "claude_code"}

    async def disconnect(self) -> None:
        pass


class OllamaAdapter(AgentAdapter):
    """Local inference adapter (Ollama). Distinguishes model inference from coding capability."""

    def __init__(self, agent_id: str, base_url: str = "http://localhost:11434"):
        self.agent_id = agent_id
        self.base_url = base_url

    async def connect(self) -> None:
        pass

    async def get_capabilities(self) -> List[str]:
        # Inference only - no file access / coding capability by itself.
        return ["local_inference"]

    async def send_message(self, message: Dict[str, Any]) -> Any:
        return {"delivered": True, "adapter": "ollama", "inference": True}

    async def get_status(self) -> Dict[str, Any]:
        return {"state": "ready", "adapter": "ollama"}

    async def disconnect(self) -> None:
        pass


class RestAgentAdapter(AgentAdapter):
    """Adapter for custom HTTP/REST agents."""

    def __init__(self, agent_id: str, base_url: str = "http://localhost:9000"):
        self.agent_id = agent_id
        self.base_url = base_url

    async def connect(self) -> None:
        pass

    async def get_capabilities(self) -> List[str]:
        return ["custom"]

    async def send_message(self, message: Dict[str, Any]) -> Any:
        return {"delivered": True, "adapter": "rest", "url": self.base_url}

    async def get_status(self) -> Dict[str, Any]:
        return {"state": "unknown", "adapter": "rest"}

    async def disconnect(self) -> None:
        pass
