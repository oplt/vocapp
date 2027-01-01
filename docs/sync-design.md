# Synchronization design

The backend is optional. Learning and progress remain local-first and never require
an account or network connection.

## Contract

- `POST /auth/register` creates an unverified account and sends an email-verification link.
- `POST /auth/login` authenticates credentials and returns a short-lived bearer token.
- `POST /auth/email-verification/request` sends a verification link when needed.
- `POST /auth/password-reset/request` sends a reset link without revealing whether an account exists.
- `POST /auth/password-reset/confirm` changes the password and revokes existing bearer tokens.
- `DELETE /account` permanently deletes server-held account data and queued account work.
- `GET /account/export` exports account metadata and review events as JSON.
- `POST /sync/events` atomically accepts a batch of up to 1,000 review events.
- `GET /sync/events?cursor=<position>&limit=<n>` returns at most `n` events after
  the account-scoped feed position.

Each event has a stable `event_id`, `course_id`, `word_id`, integer `rating`,
`occurred_at`, `device_id`, and optional JSON `payload`. The event ID is generated
locally. Upload and download operations are idempotent.

## Ordering and conflict rules

Events are append-only. The server assigns a monotonically increasing integer
`feed_position` and `received_at` timestamp. Uploads lock the account row while
incrementing its feed-position counter and inserting events; that row update
serializes publication through transaction commit. Counter changes and event
inserts share one transaction. The cursor is independent of the database-generated
event ID, which is not a commit-order guarantee. Concurrent duplicate uploads use
the `(account_id, event_id)` unique constraint as the idempotency authority and
report accepted IDs separately from duplicates. Derived state is recomputed from
deduplicated events in this order:

1. `occurred_at`
2. `received_at`
3. `event_id`

This makes concurrent reviews deterministic across devices. No event is mutated
or replaced. Incorrect device clocks cannot reorder server-durable history;
the stated occurrence time remains available for audit.

## Pagination and retries

`cursor` is an opaque account-scoped feed position, not an event ID or application
timestamp. A page advances only when the client persists the returned
`next_cursor`; positions may have gaps, so clients must not increment cursors
themselves. Existing event IDs are used as the initial feed positions during
migration so previously stored numeric cursors remain valid; new positions follow
the greatest existing position for that account.

## Anonymous use and sign-in

Anonymous progress stays in the local database. Signing in does not reset or delete
it. The app uploads pending events, then downloads and merges server events by
event ID. Signing out leaves local progress available. Remote progress is never
downloaded into anonymous mode.

## Authentication and secrets

Accounts use bcrypt password hashes and signed HS256 JWT bearer tokens. `JWT_SECRET`
must be replaced with a random environment or secret-manager value. Email action
tokens are random, stored only as hashes, expire, and can be consumed once.
Authentication endpoints are rate-limited per client IP and account identifier.
The mobile app stores bearer tokens through Flet Secure Storage, backed by Android
Keystore or Apple Keychain. Android backups are disabled so device-bound encrypted
tokens are not restored without their keys. The app must not contain credentials
or database secrets.

Account deletion removes the server account, sync events, generation jobs, and
quota state. It does not delete local anonymous progress; the client clears its
secure access token after deletion or sign-out.

## Failure behavior

Network, timeout, database, and server failures leave local events recorded and
pending. Retries use stable IDs. Cursor progress is persisted only after a page is
fully accepted. Token expiry returns 401 and triggers re-authentication without
erasing local progress.