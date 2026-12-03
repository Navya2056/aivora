"""AIVORA configuration."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_DATA_DIR = Path.home() / ".aivora"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_prefix="")

    # --- Core ---
    APP_NAME: str = "AIVORA"
    APP_VERSION: str = "0.2.0"
    DEBUG: bool = False

    # --- Local data (owner token, database, run logs, run configs) ---
    # Kept outside any project repo so secrets and logs never end up in git.
    AIVORA_DATA_DIR: str = str(_DEFAULT_DATA_DIR)

    # --- Storage ---
    DATABASE_URL: str = ""  # empty -> sqlite file inside AIVORA_DATA_DIR

    # --- Local AI / embeddings ---
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_EMBEDDING_MODEL: str = "nomic-embed-text"
    EMBEDDING_PROVIDER: str = "auto"  # auto | ollama | hash

    # --- Local AI / generation (desktop companion) ---
    # 8B times out on CPU-only machines; the 4B instruct model does tool-calling fast.
    OLLAMA_CHAT_MODEL: str = "qwen3:4b-instruct-2507-q4_K_M"
    OLLAMA_REQUEST_TIMEOUT: int = 180
    # Empty -> %USERPROFILE%\.aivora\companion\notifications.jsonl
    COMPANION_INBOX: str = ""

    # --- Agent Floor (3D office viewer): every event is also posted here. Empty = off. ---
    AGENT_FLOOR_URL: str = "http://127.0.0.1:4317"

    # --- Memory ---
    MEMORY_SIMILARITY_THRESHOLD: float = 0.85
    MEMORY_DEFAULT_CONFIDENCE: float = 0.9

    # --- Agent control ---
    DEFAULT_EXECUTION_MODE: str = "supervised"

    # --- Hand-off runner (OpenCode or any CLI coding agent) ---
    # Command used to run the stand-in agent. {prompt_file} is replaced by the brief's path.
    OPENCODE_BIN: str = str(Path.home() / "AppData/Local/Programs/ai.opencode.desktop/resources/opencode-cli.exe")
    # Default fallback chain for stand-ins, tried in order until one works. "prefix/*" expands to every model
    # OpenCode lists with that prefix at run time. Overridden by %USERPROFILE%\.aivora\models.txt and per project.
    OPENCODE_MODEL: str = ("openai/gpt-6-luna,openai/gpt-5.6-luna,openai/gpt-5.6-terra,"
                           "opencode/deepseek-v4.1-flash-free,opencode/big-pickle,opencode/*")
    RUN_TIMEOUT_MINUTES: int = 90

    # --- Server ---
    API_PREFIX: str = "/api/v1"
    HOST: str = "127.0.0.1"
    PORT: str = "8000"

    @property
    def data_dir(self) -> Path:
        p = Path(self.AIVORA_DATA_DIR).expanduser()
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def database_url(self) -> str:
        if self.DATABASE_URL:
            return self.DATABASE_URL
        return "sqlite:///" + (self.data_dir / "aivora.db").as_posix()

    @property
    def companion_inbox(self) -> Path:
        if self.COMPANION_INBOX:
            return Path(self.COMPANION_INBOX).expanduser()
        return self.data_dir / "companion" / "notifications.jsonl"

    @property
    def public_url(self) -> str:
        return f"http://{self.HOST}:{self.PORT}"


settings = Settings()
