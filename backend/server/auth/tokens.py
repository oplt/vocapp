from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from server.config import get_settings
from server.models import Account, AuthEmailToken

AuthTokenPurpose = Literal["verify_email", "password_reset"]


def issue_email_token(db: Session, account: Account, purpose: AuthTokenPurpose) -> str:
    now = datetime.now(UTC)
    token = secrets.token_urlsafe(32)
    db.execute(
        delete(AuthEmailToken).where(
            AuthEmailToken.account_id == account.id,
            AuthEmailToken.purpose == purpose,
        )
    )
    db.add(
        AuthEmailToken(
            id=str(uuid.uuid4()),
            account_id=account.id,
            purpose=purpose,
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            created_at=now,
            expires_at=now + timedelta(minutes=get_settings().auth_email_token_minutes),
        )
    )
    db.commit()
    return token


def consume_email_token(db: Session, token: str, purpose: AuthTokenPurpose) -> Account | None:
    now = datetime.now(UTC)
    account_id = db.execute(
        update(AuthEmailToken)
        .where(
            AuthEmailToken.token_hash == hashlib.sha256(token.encode()).hexdigest(),
            AuthEmailToken.purpose == purpose,
            AuthEmailToken.consumed_at.is_(None),
            AuthEmailToken.expires_at > now,
        )
        .values(consumed_at=now)
        .returning(AuthEmailToken.account_id)
    ).scalar_one_or_none()
    return db.get(Account, account_id) if account_id else None
