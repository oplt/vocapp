# Synchronization design

The backend is optional. Learning and progress remain local-first and never require
an account or network connection.

## Contract

- `POST /auth/register` creates an account and returns a short-lived bearer token.
- `POST /auth/login` authenticates credentials and returns a short-lived bearer token.
- `DELETE /account` deletes the account and every review event owned by it.
- `GET /account/export` exports account metadata and review events as JSON.
- `POST /sync/events` atomically accepts a batch of up to 1,000 review events.
- `GET /sync/events?cursor=<id>&limit=<n>` returns at most `n` events after the cursor.

Each event has a stable `event_id`, `course_id`, `word_id`, integer `rating`,
`occurred_at`, `device_id`, and optional JSON `payload`. The event ID is generated
locally. Upload and download operations are idempotent.

## Ordering and conflict rules

Events are append-only. The server assigns a monotonically increasing integer
cursor and `received_at` timestamp. Derived state is recomputed from deduplicated
events in this order:

1. `occurred_at`
2. `received_at`
3. `event_id`

This makes concurrent reviews deterministic across devices. No event is mutated
or replaced. Incorrect device clocks cannot reorder server-durable history;
the stated occurrence time remains available for audit.

## Pagination and retries

`cursor` is a server event ID, not an application timestamp. A page advances only
when the client persists the returned `next_cursor`. Upload recognizes an existing
`(account_id, event_id)` and reports it as a duplicate. Repeating a batch is safe.

## Anonymous use and sign-in

Anonymous progress stays in the local database. Signing in does not reset or delete
it. The app uploads pending events, then downloads and merges server events by
event ID. Signing out leaves local progress available. Remote progress is never
downloaded into anonymous mode.

## Authentication and secrets

Accounts use bcrypt password hashes and signed HS256 JWT bearer tokens. `JWT_SECRET`
must be replaced with a random environment or secret-manager value. Tokens should
be stored in Android Keystore or iOS Keychain. The app must not contain credentials
or database secrets.

## Failure behavior

Network, timeout, database, and server failures leave local events recorded and
pending. Retries use stable IDs. Cursor progress is persisted only after a page is
fully accepted. Token expiry returns 401 and triggers re-authentication without
erasing local progress.