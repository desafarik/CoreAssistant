"""Application settings.

Values come from environment variables (prefix ``CA_``) or an ``.env`` file.
Secrets are never stored in the database (docs/ARCHITECTURE.md, D.8.3): the
master key lives in a separate file referenced by ``CA_MASTER_KEY_FILE``.
Complex values (``CA_LLM_ROLES``) are JSON.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVER_DIR = Path(__file__).resolve().parents[1]
SERVER_ENV = SERVER_DIR / ".env"

# Starting point only; the real choice comes from evals and the price catalog
# (docs/ARCHITECTURE.md, D.9.1). Override with CA_LLM_ROLES.
DEFAULT_LLM_ROLES: dict[str, dict] = {
    "chat": {
        "models": ["anthropic/claude-haiku-5.5", "deepseek/deepseek-v4.1-flash-1017"],
        "params": {"temperature": 0.3, "max_tokens": 4000},
    },
    "summarize": {
        "models": ["deepseek/deepseek-v4.1-flash-1017", "anthropic/claude-haiku-5.5"],
        "params": {"temperature": 0.2, "max_tokens": 1500},
    },
    "extract": {  # memory extraction & reconciliation (structured output)
        "models": ["deepseek/deepseek-v4.1-flash-1017", "anthropic/claude-haiku-5.5"],
        "params": {"temperature": 0.1, "max_tokens": 3000},
    },
}


class Settings(BaseSettings):
    # server/.env is read regardless of the working directory; a .env in the current
    # directory (if any) overrides it.
    model_config = SettingsConfigDict(env_prefix="CA_", env_file=(SERVER_ENV, ".env"),
                                      extra="ignore")

    env: str = "dev"
    data_dir: Path = Path("data")
    # Root of the file tools sandbox. Default: <data_dir>/workspace
    workspace_dir: Path | None = None

    database_url: str = (
        "postgresql+asyncpg://coreassistant:coreassistant@127.0.0.1:5440/coreassistant"
    )

    # Master key for encrypting stored credentials (OAuth tokens etc.). File, not DB.
    master_key_file: Path | None = None

    # LLM
    openrouter_api_key: SecretStr | None = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_provider_prefs: dict = {"data_collection": "deny"}
    llm_roles: dict[str, dict] = DEFAULT_LLM_ROLES

    # Spend limits (USD). Enforced before every LLM call.
    daily_budget_usd: float = 3.0
    run_budget_usd: float = 0.5
    run_max_iterations: int = 12
    run_deadline_s: int = 300
    approval_timeout_s: int = 900  # how long a run waits for the user's decision

    # Memory (stage 3)
    embedding_model: str = "nvidia/nemotron-3.5-embed-1b:free"
    memory_enabled: bool = True
    memory_extract_delay_s: int = 300  # extract after the chat is idle this long

    # Tasks & background work (stage 4)
    digest_enabled: bool = True
    digest_time: str = "08:30"
    worker_tick_s: float = 15.0  # schedules are checked this often (jobs also wake it)

    # Sandbox for python.run (docker image built from /sandbox)
    sandbox_image: str = "coreassistant-sandbox:1"

    # Context
    history_messages: int = 40
    # Own SearXNG (deploy/docker-compose.yml, profile "search"); empty = keyless scrapers
    searxng_url: str = ""
    timezone: str = "Europe/Moscow"

    # Voice (stage 5): models in <voice_dir> (default <data_dir>/voice), ffmpeg from PATH
    voice_enabled: bool = True
    voice_dir: Path | None = None
    voice_stt_model: str = ""  # folder name; empty = newest *giga-am* folder
    voice_tts_model: str = ""  # folder name; empty = newest vits-piper-* folder
    voice_speed: float = 1.0
    voice_threads: int = 4
    ffmpeg: str = ""

    # OCR (photos, scans): Tesseract from PATH or the standard Windows folder; accurate
    # language data in <ocr_dir> (default <data_dir>/ocr), else Tesseract's own
    ocr_enabled: bool = True
    ocr_tesseract: str = ""
    ocr_dir: Path | None = None
    ocr_threads: int = 2

    def resolved_ocr_dir(self) -> Path:
        return (self.ocr_dir or self.data_dir / "ocr").resolve()

    def resolved_voice_dir(self) -> Path:
        return (self.voice_dir or self.data_dir / "voice").resolve()

    def resolved_workspace(self) -> Path:
        return (self.workspace_dir or self.data_dir / "workspace").resolve()


@lru_cache
def get_settings() -> Settings:
    return Settings()
