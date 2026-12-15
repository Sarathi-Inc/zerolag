from decimal import Decimal

import pytest
from pydantic import ValidationError

from zerolag.config import Settings


def test_default_daily_cap_is_20() -> None:
    assert Settings(_env_file=None).default_daily_cap_usd == Decimal("20.00")


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZEROLAG_AGENT_RPM_LIMIT", raising=False)
    s = Settings(_env_file=None)
    assert s.default_daily_cap_usd == Decimal("20.00")
    assert s.agent_rpm_limit == 60
    assert not hasattr(s, "anthropic_base_url")  # the catalog provider owns the base URL


def test_settings_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZEROLAG_AGENT_RPM_LIMIT", "7")
    assert Settings(_env_file=None).agent_rpm_limit == 7


def test_agent_share_default_and_bounds() -> None:
    assert Settings(_env_file=None).agent_share_of_cap == Decimal("0.60")
    for bad in ("0", "1.01"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, agent_share_of_cap=Decimal(bad))
    assert Settings(_env_file=None, agent_share_of_cap=Decimal(1)).agent_share_of_cap == 1


def test_connection_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    monkeypatch.delenv("ZEROLAG_SECRET_KEY", raising=False)
    s = Settings(_env_file=None)
    assert s.composio_api_key.get_secret_value() == ""
    assert s.composio_base_url == "https://backend.composio.dev/api/v3"
    monkeypatch.setenv("COMPOSIO_API_KEY", "ck")
    monkeypatch.setenv("ZEROLAG_SECRET_KEY", "sk")
    s = Settings(_env_file=None)
    assert s.composio_api_key.get_secret_value() == "ck"
    assert s.zerolag_secret_key.get_secret_value() == "sk"


def test_founding_admins_are_normalised() -> None:
    s = Settings(_env_file=None, admin_emails=" Aankit@Sarathi.ai , ,b@x.io")
    assert s.founding_admins() == {"aankit@sarathi.ai", "b@x.io"}


def test_contact_email_falls_back_to_first_founding_admin() -> None:
    assert Settings(_env_file=None, admin_emails="a@x.io,b@x.io").contact_email() == "a@x.io"
    s = Settings(_env_file=None, admin_emails="a@x.io", admin_contact_email="c@x.io")
    assert s.contact_email() == "c@x.io"
    assert Settings(_env_file=None).contact_email() is None


def test_blank_monthly_default_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZEROLAG_DEFAULT_MONTHLY_CAP_USD", "")
    assert Settings(_env_file=None).default_monthly_cap_usd is None
