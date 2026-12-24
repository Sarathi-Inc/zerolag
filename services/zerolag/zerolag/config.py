from decimal import Decimal
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ZEROLAG_",
        env_file=REPO_ROOT / ".env",
        extra="ignore",
        populate_by_name=True,
    )

    database_url: str = "postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag"
    # The API's connection pool (agents run inside it): this many kept, this many more at peak.
    db_pool_size: int = 20
    db_max_overflow: int = 20
    # At stop, how long running task steps get to finish before DBOS stops; never past 30 s
    # after SIGTERM (`app.DRAIN_DEADLINE_S`: uvicorn's 20 s wait comes first), inside the
    # container's 45 s stop_grace_period.
    task_drain_s: float = 15.0
    anthropic_api_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("ANTHROPIC_API_KEY", "ZEROLAG_ANTHROPIC_API_KEY"),
    )
    tavily_api_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("TAVILY_API_KEY", "ZEROLAG_TAVILY_API_KEY"),
    )
    # Tavily pay-as-you-go: 1 credit per basic search at $0.008 per credit (docs.tavily.com, 2026-11-28).
    tavily_cost_usd: Decimal = Decimal("0.008")
    # Level 5 app connections (Composio). Empty key hides the feature.
    composio_api_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("COMPOSIO_API_KEY", "ZEROLAG_COMPOSIO_API_KEY"),
    )
    composio_base_url: str = "https://backend.composio.dev/api/v3"
    # Level 5 browser use (Browserbase). Empty key or project id hides the feature.
    browserbase_api_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("BROWSERBASE_API_KEY", "ZEROLAG_BROWSERBASE_API_KEY"),
    )
    browserbase_project_id: str = Field(
        default="",
        validation_alias=AliasChoices("BROWSERBASE_PROJECT_ID", "ZEROLAG_BROWSERBASE_PROJECT_ID"),
    )
    browserbase_base_url: str = "https://api.browserbase.com/v1"
    browser_minutes: int = Field(default=15, ge=1, le=60)  # per-run time cap
    browser_max_steps: int = Field(default=60, ge=1, le=60)
    browser_usd_per_hour: Decimal = Decimal("0.12")  # Browserbase hourly rate, for metering
    browser_model: str = "anthropic/claude-haiku-5-5"
    # Fernet key for custom-connection secrets.
    zerolag_secret_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("ZEROLAG_SECRET_KEY"),
    )
    # Level 5 approvals: how long an owner has to answer one (7 days by default).
    approval_ttl_hours: int = Field(default=168, ge=1, le=720)
    searxng_url: str = "http://searxng:8080"
    models_config: Path = REPO_ROOT / "config" / "models.yaml"
    default_daily_cap_usd: Decimal = Decimal("20.00")
    # Deployed agents may use only this share of the daily cap; builder turns keep the rest.
    agent_share_of_cap: Decimal = Field(default=Decimal("0.60"), gt=0, le=1)
    agent_rpm_limit: int = 60
    task_rpm_limit: int = 300
    task_tool_rpm_limit: int = 600
    # Outside access: per employee key.
    outside_requests_per_minute: int = 60
    outside_tasks_per_hour: int = 20
    session_days: int = 30
    cookie_secure: bool = False
    # Comma-separated emails allowed to sign up; empty = anyone (local use). The hosted stack requires it.
    signup_emails: str = ""
    # Comma-separated emails of the founding admins: always admins, whatever the database says.
    admin_emails: str = ""
    # Blank = no monthly spending limit by default.
    default_monthly_cap_usd: Decimal | None = None
    # Where people write to ask for access; falls back to the first founding admin.
    admin_contact_email: str = ""
    login_max_failures: int = 10
    login_window_minutes: int = 15
    builder_model: str = "anthropic/claude-sonnet-5-5"
    # Agent runtime: containers join this network only (no host ports). It is the agents'
    # own network, not the one Postgres is on; the API joins it to serve the gateway.
    docker_network: str = "zerolag_agents"
    # A local image a container agent's data volume can be read through when the agent's own
    # images are gone (never run, never pulled). Empty: the image the API's container runs.
    api_image: str = ""
    # The model gateway as seen from inside an agent container.
    agent_gateway_url: str = "http://api:8000/gateway"
    # The tool gateway as seen from inside an agent container (ZEROLAG_TOOLS_URL).
    agent_tools_url: str = "http://api:8000"
    # Where people reach Zerolag; deployed agents live under <base>/agents/<slug>.
    public_base_url: str = "http://localhost:8000"
    # Where people open Studio. OAuth callbacks return here (Studio forwards /api to the API),
    # so the redirect after connecting lands on the Connections page.
    studio_base_url: str = "http://localhost:3000"
    # Uploaded knowledge files wait here until their ingest job has run.
    knowledge_dir: Path = REPO_ROOT / "data" / "knowledge"
    # Load the knowledge search models in the background at start (the compose stack sets it).
    knowledge_warm_models: bool = False
    # Write an agent's Hidden and Core tests in the background after each new plan version
    # (Level 8) while it has no Core tests. Service tests turn it off (they script the model).
    pools_on_plan: bool = True
    # Check an owner's rebuild against the saved tests in the background, as a warning
    # (Level 8). Service tests turn it off (they script the runs).
    rebuild_check_on_build: bool = True
    # Email for Level 8 notices (a rollback, a pause): sent only when host and sender are set.
    # Port 465 is implicit TLS; any other port upgrades with STARTTLS when the server offers it.
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    # The Assistant's jobs run as DBOS workflows in this process. DBOS keeps its checkpoints
    # in its own system database; empty: `zerolag_dbos` on the server of `database_url`.
    dbos_database_url: str = ""
    assistant_model: str = "anthropic/claude-sonnet-5-5"
    # Model plus tool spend one Assistant job may use.
    assistant_job_usd: Decimal = Field(default=Decimal("1.00"), ge=Decimal("0.10"), le=10)
    # The most one AI employee routine run may spend (a plan may set up to this).
    employee_run_usd_max: Decimal = Field(default=Decimal("10.00"), ge=Decimal("0.10"), le=10)
    # What a shared agent's collaborators may cause per day, unless the owner sets another.
    helper_allowance_usd: Decimal = Decimal("5.00")
    # How often a "new mail" routine checks the mailbox (one app call per check).
    employee_poll_seconds: int = Field(default=300, ge=60, le=3600)
    # Memory limits.
    memory_fact_chars: int = 300
    memory_warn_count: int = 400
    memory_max_count: int = 500
    memory_waiting_per_job: int = 10
    memory_block_chars: int = 6000
    memory_search_max: int = 8
    memory_dup_cosine: float = 0.95
    memory_waiting_days: int = 14
    memory_closed_days: int = 365
    memory_use_window_days: int = 90
    # History search and memory upkeep.
    history_search_max: int = 8
    history_index_batch: int = 200
    history_catchup_max: int = 50  # messages history_search indexes before searching
    history_embed_chars: int = 2000
    history_snippet_chars: int = 400
    memory_upkeep_pair_cosine: float = 0.80
    memory_upkeep_max_pairs: int = 20
    memory_upkeep_owners_per_run: int = 200
    approval_reason_chars: int = 300
    # Native agents (chat and io inside Zerolag): requests that may run the model (runs,
    # conversation messages, MCP and A2A calls) going at once, per owner and in all.
    agent_runs_per_owner_max: int = Field(default=10, ge=0)
    agent_runs_max: int = Field(default=50, ge=0)
    # Native task agents: tasks running at once per owner and in all; items of a batch at once.
    agent_tasks_per_owner_max: int = Field(default=5, ge=0)
    agent_tasks_max: int = Field(default=20, ge=0)
    agent_items_max: int = Field(default=40, ge=0)
    # one owner's batch items running at once (a build check's are exempt): one owner's wide
    # batches never take every item slot
    agent_items_per_owner_max: int = Field(default=16, ge=0)

    @property
    def dbos_url(self) -> str:
        """The DBOS system database, in the plain `postgresql://` form DBOS takes."""
        from sqlalchemy.engine import make_url

        url = make_url(self.dbos_database_url or self.database_url)
        if not self.dbos_database_url:
            url = url.set(database="zerolag_dbos")
        return url.set(drivername="postgresql").render_as_string(hide_password=False)

    @field_validator("default_monthly_cap_usd", mode="before")
    @classmethod
    def _blank_is_none(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    def founding_admins(self) -> set[str]:
        return {e.strip().lower() for e in self.admin_emails.split(",") if e.strip()}

    def contact_email(self) -> str | None:
        if self.admin_contact_email.strip():
            return self.admin_contact_email.strip()
        for e in self.admin_emails.split(","):
            if e.strip():
                return e.strip().lower()
        return None

    def agent_public_url(self, slug: str) -> str:
        return f"{self.public_base_url.rstrip('/')}/agents/{slug}"
