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
    assert env["ZEROLAG_PUBLIC_BASE_URL"] == "https://zerolag-api.apps.chittansh.com"
    assert env["ZEROLAG_STUDIO_BASE_URL"] == "https://zerolag.apps.chittansh.com"
    assert env["ZEROLAG_RUNTIME"] == "docker"
    assert env["ZEROLAG_DOCKER_NETWORK"] == "zerolag_agents"
    assert env["ZEROLAG_SIGNUP_EMAILS"].startswith("${ZEROLAG_SIGNUP_EMAILS:?")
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


def test_postgres_image_and_init():
    postgres = compose()["services"]["postgres"]
    assert postgres["image"] == "pgvector/pgvector:pg17"
    mount = "./deploy/postgres/init.coolify.sql"
    assert any(v.startswith(mount + ":") for v in postgres["volumes"])
    sql = (ROOT / "deploy/postgres/init.coolify.sql").read_text()
    statements = [s.strip() for s in sql.split(";") if s.strip()]
    assert statements == ["CREATE DATABASE zerolag_dbos"]


def test_no_env_file():
    for name, service in compose()["services"].items():
        assert "env_file" not in service, name
