from zerolag.accounts.admin import is_admin, is_founding_admin
from zerolag.accounts.models import User
from zerolag.config import Settings


def test_is_admin_by_flag_or_setting() -> None:
    s = Settings(_env_file=None, admin_emails="boss@x.io")
    assert is_founding_admin(User(email="boss@x.io"), s) and is_admin(User(email="boss@x.io"), s)
    assert is_admin(User(email="p@x.io", is_admin=True), s)
    assert not is_founding_admin(User(email="p@x.io", is_admin=True), s)
    assert not is_admin(User(email="n@x.io", is_admin=False), s)
