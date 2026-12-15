from zerolag.accounts.models import User
from zerolag.config import Settings

DISABLED = "This account is disabled."


def is_founding_admin(user: User, settings: Settings) -> bool:
    return user.email.strip().lower() in settings.founding_admins()


def is_admin(user: User, settings: Settings) -> bool:
    return bool(user.is_admin) or is_founding_admin(user, settings)


def disabled_sentence(settings: Settings) -> str:
    email = settings.contact_email()
    return DISABLED + (f" Contact {email}." if email else "")
