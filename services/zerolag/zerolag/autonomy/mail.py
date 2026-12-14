"""Plain-text email for notices, over SMTP with the standard library (no dependency).

Port 465 is TLS from the start; any other port upgrades with STARTTLS when the server offers
it. It logs in when a user is set, and only over TLS: without STARTTLS on another port it
refuses (the drain counts a failed try), so the password never goes in the clear. The blocking SMTP call runs in a thread with a 20-second
timeout. Errors propagate to the caller, which logs only their class: an SMTP error's text can
echo the server's reply, and nothing here logs the password or a message's body."""

import asyncio
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any

TIMEOUT_SECONDS = 20
IMPLICIT_TLS_PORT = 465


def _message(settings: Any, to: str, subject: str, body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    return msg


def _send(settings: Any, msg: EmailMessage) -> None:
    host, port = settings.smtp_host, settings.smtp_port
    context = ssl.create_default_context()
    smtp: smtplib.SMTP
    if port == IMPLICIT_TLS_PORT:
        smtp = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT_SECONDS, context=context)
    else:
        smtp = smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS)
    with smtp:
        smtp.ehlo()
        secure = port == IMPLICIT_TLS_PORT
        if not secure and smtp.has_extn("starttls"):
            smtp.starttls(context=context)  # raises when the upgrade fails
            smtp.ehlo()
            secure = True
        if settings.smtp_user:
            if not secure:  # never send the password in the clear (or after a stripped STARTTLS)
                raise smtplib.SMTPNotSupportedError("the server didn't offer STARTTLS")
            password = settings.smtp_password.get_secret_value() if settings.smtp_password else ""
            smtp.login(settings.smtp_user, password)
        smtp.send_message(msg)


async def send(settings: Any, to: str, subject: str, body: str) -> None:
    """Send one plain-text email; raises on any failure."""
    await asyncio.to_thread(_send, settings, _message(settings, to, subject, body))
