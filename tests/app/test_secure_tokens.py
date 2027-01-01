import pytest

from app.services.secure_tokens import SecureTokenStore


class MemorySecureStorage:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def remove(self, key: str) -> None:
        self.values.pop(key, None)

    async def set(self, key: str, value: str) -> None:
        self.values[key] = value


@pytest.mark.anyio
async def test_access_token_uses_secure_storage_and_can_be_cleared() -> None:
    storage = MemorySecureStorage()
    tokens = SecureTokenStore(storage)

    await tokens.save("bearer-token")
    assert await tokens.load() == "bearer-token"
    await tokens.clear()
    assert await tokens.load() is None


@pytest.mark.anyio
async def test_empty_access_token_is_rejected() -> None:
    tokens = SecureTokenStore(MemorySecureStorage())

    with pytest.raises(ValueError, match="must not be empty"):
        await tokens.save("  ")
