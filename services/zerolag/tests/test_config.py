from decimal import Decimal

import pytest

from zerolag.config import Settings


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZEROLAG_AGENT_RPM_LIMIT", raising=False)
    s = Settings(_env_file=None)
    assert s.default_daily_cap_usd == Decimal("5.00")
    assert s.agent_rpm_limit == 60
    assert s.anthropic_base_url == "https://api.anthropic.com"


def test_settings_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZEROLAG_AGENT_RPM_LIMIT", "7")
    assert Settings(_env_file=None).agent_rpm_limit == 7
