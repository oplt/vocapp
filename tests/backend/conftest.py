import pytest


@pytest.fixture
def auth_email_outbox(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []

    def send_auth_email(recipient: str, *, subject: str, body: str) -> None:
        messages.append({"recipient": recipient, "subject": subject, "body": body})

    monkeypatch.setattr("server.main.send_auth_email", send_auth_email)
    return messages
