from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from platformdirs import user_data_path
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    data_dir: Path = Field(default_factory=lambda: user_data_path("open-sports-analyst", appauthor=False, ensure_exists=True))
    model_provider: str = "azure_foundry"
    model: str = "gpt-5.6-luna"
    chat_model: str | None = None
    chat_reasoning_effort: str | None = None
    # Per-role model deployment and reasoning effort; blank uses MODEL / REASONING_EFFORT.
    # planner = research planner, synthesis = report writer and its helpers, review = claim-level reviewer.
    planner_model: str | None = None
    planner_reasoning_effort: str | None = None
    synthesis_model: str | None = None
    synthesis_reasoning_effort: str | None = None
    review_model: str | None = None
    review_reasoning_effort: str | None = None
    # Per-request limits for hosted model calls; transient rate-limit and server errors are retried.
    model_timeout_seconds: int = Field(default=300, ge=10, le=1800)
    model_max_retries: int = Field(default=3, ge=0, le=10)
    soccer_understat_enabled: bool = True
    soccer_whoscored_enabled: bool = True
    calculation_interpreter_enabled: bool = True
    calculation_model_call_limit: int = Field(default=24, ge=4, le=64)
    research_rounds: int = Field(default=2, ge=1, le=8)
    research_package_attempts: int = Field(default=16, ge=1, le=64)
    research_source_requests: int = Field(default=250, ge=1, le=2000)
    research_transfer_bytes: int = Field(default=2 * 1024**3, ge=1024, le=16 * 1024**3)
    research_elapsed_seconds: int = Field(default=600, ge=1, le=3600)
    research_working_bytes: int = Field(default=512 * 1024**2, ge=1024, le=4 * 1024**3)
    foundry_endpoint: str = ""
    foundry_api_key: SecretStr | None = Field(default=None, repr=False)
    reasoning_effort: str | None = "medium"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3:32b"
    # Context window sent to Ollama; its small default silently truncates the long analyst instructions.
    ollama_num_ctx: int = Field(default=32_768, ge=4_096, le=262_144)
    sql_row_limit: int = Field(default=10_000, ge=1, le=100_000)
    event_stream_timeout_seconds: int = Field(default=120, ge=30, le=3_600)
    dataset_cache_mb: int = Field(default=384, ge=0, le=4_096)
    dataset_sync_concurrency: int = Field(default=1, ge=1, le=8)
    cfb_ncaa_enabled: bool = False
    cfb_cfbd_enabled: bool = False
    cfb_secondary_usage_confirmed: bool = False
    verify_dataset_checksums_on_load: bool = False
    investigation_history_limit: int = Field(default=50, ge=1, le=500)
    persistence_backend: str = "local"
    data_admin_token: SecretStr | None = Field(default=None, alias="SPORTS_ANALYST_DATA_ADMIN_TOKEN", repr=False)
    job_backend: str = "local"
    job_dispatch_backend: str = "none"
    job_progress_transport: str = "stream"
    cloud_run_project: str = ""
    cloud_run_region: str = "us-central1"
    cloud_run_worker_job: str = ""
    cloud_run_sync_service_url: str = ""
    cloud_run_analysis_service_url: str = ""
    cloud_tasks_queue: str = ""
    cloud_tasks_analysis_queue: str = ""
    cloud_tasks_service_account: str = ""
    job_dispatch_retry_seconds: int = Field(default=30, ge=5, le=300)
    job_dispatch_startup_seconds: int = Field(default=900, ge=60, le=3_600)
    max_active_jobs: int = Field(default=0, ge=0, le=100)
    job_poll_seconds: float = Field(default=5, ge=1, le=60)
    job_idle_poll_seconds: float = Field(default=60, ge=5, le=3600)
    job_lease_seconds: int = Field(default=300, ge=30, le=3600)
    job_heartbeat_seconds: int = Field(default=20, ge=1, le=120)
    job_max_attempts: int = Field(default=3, ge=1, le=10)
    job_timeout_seconds: int = Field(default=7200, ge=60, le=86400)
    object_storage_bucket: str = ""
    object_storage_prefix: str = "open-sports-analyst"
    object_storage_endpoint_url: str = ""
    object_storage_region: str = ""
    object_storage_transfer_concurrency: int = Field(default=4, ge=1, le=16)
    log_level: str = "INFO"
    langsmith_tracing: bool = False
    langsmith_endpoint: str = "https://api.smith.langchain.com"
    langsmith_api_key: SecretStr | None = Field(default=None, repr=False)
    langsmith_project: str = "open-sports-analyst-local"
    langsmith_workspace_id: str = ""

    @field_validator("chat_reasoning_effort", mode="before")
    @classmethod
    def normalize_chat_reasoning(cls, value: object) -> str | None:
        if value is None:
            return None
        return str(value).strip().lower() or None

    @field_validator("planner_reasoning_effort", "synthesis_reasoning_effort", "review_reasoning_effort", mode="before")
    @classmethod
    def normalize_role_reasoning(cls, value: object) -> str | None:
        from sports_analyst.model_settings import REASONING_EFFORTS

        effort = str(value).strip().lower() if value is not None else ""
        if effort and effort not in REASONING_EFFORTS:
            raise ValueError(f"Reasoning effort must be one of: {', '.join(REASONING_EFFORTS)}, or blank")
        return effort or None

    @field_validator("planner_model", "synthesis_model", "review_model", mode="before")
    @classmethod
    def normalize_role_model(cls, value: object) -> str | None:
        return str(value).strip() or None if value is not None else None

    def for_role(self, role: str) -> tuple[Settings, str | None]:
        """Settings and model name for one agent role; unset role values fall back to MODEL and REASONING_EFFORT."""
        effort = getattr(self, f"{role}_reasoning_effort", None)
        settings = self.model_copy(update={"reasoning_effort": effort}) if effort else self
        return settings, getattr(self, f"{role}_model", None) or None

    @field_validator("model_provider", "log_level", "persistence_backend", "job_backend", mode="before")
    @classmethod
    def normalize_token(cls, value: object) -> str:
        return str(value).strip().lower()

    @model_validator(mode="after")
    def validate_jobs(self) -> Settings:
        if (self.cfb_ncaa_enabled or self.cfb_cfbd_enabled) and not self.cfb_secondary_usage_confirmed:
            raise ValueError("Secondary CFB sources require CFB_SECONDARY_USAGE_CONFIRMED=true after reviewing source terms")
        if self.job_dispatch_backend not in {"none", "cloud_run"}:
            raise ValueError("JOB_DISPATCH_BACKEND must be none or cloud_run")
        if self.job_progress_transport not in {"stream", "poll"}:
            raise ValueError("JOB_PROGRESS_TRANSPORT must be stream or poll")
        if self.job_dispatch_backend == "cloud_run":
            if self.job_backend != "object" or not self.cloud_run_project or not self.cloud_run_worker_job:
                raise ValueError("Cloud Run dispatch requires durable jobs, CLOUD_RUN_PROJECT and CLOUD_RUN_WORKER_JOB")
            if (self.job_backend == "object" and
                    not all((self.cloud_run_sync_service_url, self.cloud_tasks_queue, self.cloud_tasks_service_account))
            ):
                raise ValueError("Object jobs require CLOUD_RUN_SYNC_SERVICE_URL, CLOUD_TASKS_QUEUE and CLOUD_TASKS_SERVICE_ACCOUNT")
            if bool(self.cloud_run_analysis_service_url) != bool(self.cloud_tasks_analysis_queue):
                raise ValueError("CLOUD_RUN_ANALYSIS_SERVICE_URL and CLOUD_TASKS_ANALYSIS_QUEUE must be set together")
        if self.job_backend not in {"local", "sqlite", "object"}:
            raise ValueError("JOB_BACKEND must be local, sqlite or object")
        if self.job_backend == "object" and self.persistence_backend != "s3":
            raise ValueError("Object jobs require PERSISTENCE_BACKEND=s3")
        if self.job_heartbeat_seconds * 3 >= self.job_lease_seconds:
            raise ValueError("JOB_LEASE_SECONDS must exceed three heartbeat intervals")
        return self

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw" / "nflverse"

    @property
    def investigations_dir(self) -> Path:
        return self.data_dir / "investigations"

    @property
    def database_path(self) -> Path:
        return self.data_dir / "catalog.duckdb"

    @property
    def job_database_path(self) -> Path:
        return self.data_dir / "jobs.sqlite3"

    def ensure_directories(self) -> None:
        for path in (self.data_dir, self.raw_dir, self.investigations_dir):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_directories()
    return settings
