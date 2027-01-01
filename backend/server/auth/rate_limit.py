from __future__ import annotations

import hashlib
import hmac
import time

from fastapi import HTTPException, status
from sqlalchemy import case, delete
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from server.config import get_settings
from server.models import AuthRateLimit


def enforce_auth_rate_limit(
    db: Session,
    *,
    action: str,
    client_ip: str,
    identifier: str,
    limit: int,
) -> None:
    settings = get_settings()
    window_seconds = settings.auth_rate_limit_window_seconds
    window_id = int(time.time()) // window_seconds
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        insert_statement = postgresql_insert
    elif dialect == "sqlite":
        insert_statement = sqlite_insert
    else:
        raise RuntimeError(f"authentication rate limiting is unsupported for {dialect!r}")

    counts = []
    for dimension, value in (("ip", client_ip), ("identity", identifier.lower())):
        material = f"{action}:{dimension}:{value}".encode()
        bucket_hash = hmac.new(settings.jwt_secret.encode(), material, hashlib.sha256).hexdigest()
        statement = (
            insert_statement(AuthRateLimit)
            .values(bucket_hash=bucket_hash, window_id=window_id, hits=1)
            .on_conflict_do_update(
                index_elements=[AuthRateLimit.bucket_hash],
                set_={
                    "window_id": window_id,
                    "hits": case(
                        (AuthRateLimit.window_id == window_id, AuthRateLimit.hits + 1),
                        else_=1,
                    ),
                },
            )
            .returning(AuthRateLimit.hits)
        )
        counts.append(db.execute(statement).scalar_one())

    db.execute(delete(AuthRateLimit).where(AuthRateLimit.window_id < window_id - 1))
    db.commit()
    if max(counts) > limit:
        retry_after = window_seconds - int(time.time()) % window_seconds
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many authentication attempts; try again later",
            headers={"Retry-After": str(retry_after)},
        )
