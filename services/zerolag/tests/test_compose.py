"""The local Docker stack's own guard rails (docker-compose.yml, .env.example)."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def compose() -> dict:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text())


def test_the_api_pins_the_docker_runtime():
    """`environment:` overrides `env_file:`, so a stray `.env` line can't switch the stack to
    the e2e-only in-process runtime."""
    api = compose()["services"]["api"]
    assert api["environment"]["ZEROLAG_RUNTIME"] == "docker"
    example = (ROOT / ".env.example").read_text()
    assert "ZEROLAG_RUNTIME=inprocess is for e2e/dev only" in example
    assert "\nZEROLAG_RUNTIME=" not in example  # documented, never set


def test_postgres_listens_on_this_machine_only():
    assert compose()["services"]["postgres"]["ports"] == ["127.0.0.1:5432:5432"]


def test_testdb_listens_on_this_machine_only():
    assert compose()["services"]["testdb"]["ports"] == ["127.0.0.1:5433:5432"]


def test_testdb_keeps_nothing_and_skips_disk_syncs():
    svc = compose()["services"]["testdb"]
    cmd = " ".join(svc["command"])
    for flag in (
        "fsync=off",
        "synchronous_commit=off",
        "full_page_writes=off",
        "max_connections=400",
        "max_locks_per_transaction=512",
        "shared_buffers=1GB",
    ):
        assert flag in cmd
    assert "volumes" not in svc  # data lives on tmpfs only
    assert svc["tmpfs"] == ["/var/lib/postgresql/data:size=8g"]
    assert svc["environment"]["POSTGRES_DB"] == "zerolag_test"


def test_the_api_stops_gracefully():
    assert compose()["services"]["api"]["stop_grace_period"] == "45s"
