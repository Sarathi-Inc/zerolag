"""Guard rails for the hosted stack (docker-compose.coolify.yml)."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
FILE = ROOT / "docker-compose.coolify.yml"


def compose() -> dict:
    return yaml.safe_load(FILE.read_text())


def test_no_host_ports():
    for name, service in compose()["services"].items():
        assert "ports" not in service, name


def test_api_hosted_settings():
    env = compose()["services"]["api"]["environment"]
    assert env["ZEROLAG_COOKIE_SECURE"] == "true"
    assert env["ZEROLAG_PUBLIC_BASE_URL"] == "https://api.zerolag.sh"
    # A Coolify setting, so moving the Studio to another address needs no code change.
    assert env["ZEROLAG_STUDIO_BASE_URL"] == "${ZEROLAG_STUDIO_BASE_URL:-https://zerolag.sh}"
    assert env["ZEROLAG_RUNTIME"] == "docker"
    assert env["ZEROLAG_DOCKER_NETWORK"] == "zerolag_agents"
    # Optional now: it only seeds the invite list; the Admin page is the source of truth.
    assert env["ZEROLAG_SIGNUP_EMAILS"] == "${ZEROLAG_SIGNUP_EMAILS:-}"
    assert env["ZEROLAG_ADMIN_EMAILS"].startswith("${ZEROLAG_ADMIN_EMAILS:?")
    assert env["ZEROLAG_ADMIN_CONTACT_EMAIL"] == "${ZEROLAG_ADMIN_CONTACT_EMAIL:-}"
    assert env["ZEROLAG_DEFAULT_MONTHLY_CAP_USD"] == "${ZEROLAG_DEFAULT_MONTHLY_CAP_USD:-}"
    assert env["ZEROLAG_SECRET_KEY"].startswith("${ZEROLAG_SECRET_KEY:?")
    assert env["ZEROLAG_BUILDER_MODEL"] == "${ZEROLAG_BUILDER_MODEL:-anthropic/claude-sonnet-5-5}"
    assert "OPENAI_BUILDER_MODEL" not in env
    assert "TAVILY_API_KEY" in env
    assert env["ZEROLAG_DEFAULT_DAILY_CAP_USD"] == "${ZEROLAG_DEFAULT_DAILY_CAP_USD:-20.00}"


def test_no_default_password():
    text = FILE.read_text()
    assert "zerolag:zerolag@" not in text
    assert "POSTGRES_PASSWORD: zerolag\n" not in text
    services = compose()["services"]
    assert "${SERVICE_PASSWORD_POSTGRES}" in services["api"]["environment"]["ZEROLAG_DATABASE_URL"]
    assert (
        services["postgres"]["environment"]["POSTGRES_PASSWORD"] == "${SERVICE_PASSWORD_POSTGRES}"
    )


def test_agents_network_labelled():
    agents = compose()["networks"]["agents"]
    assert agents["name"] == "zerolag_agents"
    assert agents["labels"]["zerolag.managed"] == "true"


def test_postgres_image():
    # No init script: DBOS creates its own `zerolag_dbos` database on first start.
    assert compose()["services"]["postgres"]["image"] == "pgvector/pgvector:pg17"


def test_no_repo_file_bind_mounts():
    # Coolify turns a bind-mounted repo file into an empty directory, so the hosted stack
    # bakes files into images instead.
    for name, service in compose()["services"].items():
        for volume in service.get("volumes", []):
            assert not str(volume).startswith("./"), (name, volume)


def test_searxng_settings_baked_in():
    searxng = compose()["services"]["searxng"]
    assert searxng["build"]["context"] == "deploy/searxng"
    dockerfile = (ROOT / "deploy/searxng/Dockerfile").read_text()
    assert "FROM searxng/searxng:2026.11.26-b5605b8f2" in dockerfile
    assert "COPY settings.yml /etc/searxng/settings.yml" in dockerfile


def test_no_env_file():
    for name, service in compose()["services"].items():
        assert "env_file" not in service, name


def test_api_stops_gracefully():
    """The API gives running task steps time to finish: uvicorn waits 20 s for open requests
    (event streams), the drain ends by 30 s after SIGTERM, and the container gets 45 s
    before it is killed."""
    assert compose()["services"]["api"]["stop_grace_period"] == "45s"
    dockerfile = (ROOT / "services/zerolag/Dockerfile").read_text()
    assert "--timeout-graceful-shutdown 20" in dockerfile
