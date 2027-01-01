from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage

from server.config import get_settings


def send_auth_email(recipient: str, *, subject: str, body: str) -> None:
    settings = get_settings()
    if settings.smtp_host is None or settings.smtp_from_email is None:
        raise RuntimeError("SMTP_HOST and SMTP_FROM_EMAIL are required to send account emails")
    if bool(settings.smtp_username) != bool(settings.smtp_password):
        raise RuntimeError("SMTP_USERNAME and SMTP_PASSWORD must be configured together")

    message = EmailMessage()
    message["From"] = str(settings.smtp_from_email)
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
        if settings.smtp_starttls:
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
        if settings.smtp_username and settings.smtp_password:
            smtp.login(settings.smtp_username, settings.smtp_password)
        refused = smtp.send_message(message)
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)
