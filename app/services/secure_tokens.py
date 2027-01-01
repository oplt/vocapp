from __future__ import annotations

from typing import Protocol

import flet_secure_storage as fss

_ACCESS_TOKEN_KEY = "account_access_token"


class SecureKeyValueStore(Protocol):
    async def get(self, key: str) -> str | None: ...

    async def remove(self, key: str) -> None: ...

    async def set(self, key: str, value: str) -> None: ...


class SecureTokenStore:
    def __init__(self, storage: SecureKeyValueStore | None = None) -> None:
        self._storage = fss.SecureStorage() if storage is None else storage

    async def save(self, token: str) -> None:
        if not token.strip():
            raise ValueError("access token must not be empty")
        await self._storage.set(_ACCESS_TOKEN_KEY, token)

    async def load(self) -> str | None:
        return await self._storage.get(_ACCESS_TOKEN_KEY)

    async def clear(self) -> None:
        await self._storage.remove(_ACCESS_TOKEN_KEY)
