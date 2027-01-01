## Deployment modes

The backend is optional and has no learner-facing dependency. Development may
use SQLite, but production requires PostgreSQL and Alembic migrations.

## Configuration

Set all secrets through the runtime environment or secret manager:

- `DATABASE_URL`: PostgreSQL URL; never SQLite in production.
- `JWT_SECRET`: random secret of at least 32 bytes.
- `APP_ENV=production`.
- `CORS_ORIGINS`: explicit allowed origins as a JSON list.
- `AUTH_PUBLIC_URL`: public HTTPS backend URL used for verification/reset links.
- `AUTH_TRUSTED_PROXY_CIDRS`: optional JSON list of trusted reverse-proxy CIDRs.
- `SMTP_HOST`, `SMTP_PORT`, and `SMTP_FROM_EMAIL`: outbound email service.
- `SMTP_USERNAME` and `SMTP_PASSWORD`: configure together when required by SMTP.
- `SMTP_STARTTLS=true`: required for production account email.
- `GENERATION_PROVIDER=fake|groq|none`.
- `GROQ_API_KEY`: trusted-server only, when Groq is enabled.
- `GROQ_MODEL`, timeout, retry, quota, and cost settings.

Startup rejects an insecure JWT secret, SQLite, wildcard CORS, or missing/insecure
account-email settings in production. Authentication endpoints apply persistent
rate limits by client IP and account identifier. Existing accounts are marked
unverified by the migration, their previously issued bearer tokens are revoked,
and they must verify their email before signing in.
Only trust `X-Forwarded-For` from explicitly configured proxy networks; configure
the proxy to append the actual client address.

## Database migration

```bash
cd backend
DATABASE_URL="$DATABASE_URL" uv run alembic upgrade head
```

Deploy migrations before the new application binary. Back up PostgreSQL first.
Roll back application code if migration-dependent behavior fails; only downgrade
the database after validating backup compatibility.
Application startup does not create or upgrade tables. Run the migration command
once per deployment using a migration job, not independently in each replica.

## Account and device behavior

Verification and password-reset emails contain short-lived one-time links. The
link opens a confirmation page; opening it alone does not consume the token.
Password changes increment the account token version and invalidate existing
bearer tokens. `DELETE /account` permanently removes server-side account data,
including synced reviews and queued generation work; it does not delete
anonymous/local progress on learner devices. Clients should clear the access
token from Flet Secure Storage after sign-out or account deletion.

The app's secure token wrapper uses the platform credential store (Android
Keystore, Apple Keychain, or the platform equivalent). Android app backups are
disabled so encrypted tokens are not restored without their device-bound keys.

## Backups and restore testing

Schedule encrypted PostgreSQL backups with point-in-time recovery when available.
Test restoration at least monthly in a separate environment:

```bash
pg_dump "$DATABASE_URL" --format=custom --file=vocab-backup.dump
createdb vocab_restore_test
pg_restore --dbname=vocab_restore_test vocab-backup.dump
uv run --directory backend alembic current
```

Record restore duration and event count. Never copy production backups into
developer machines or Git.

## Monitoring and incidents

Export logs to a structured log collector. Logs contain method, path, status,
duration, and a redacted error category; they must not contain authorization
headers, passwords, provider keys, or review payloads.

For incidents: stop generation or disable the provider, preserve database
backups, revoke exposed JWT/provider secrets, rotate credentials, and perform
account/export/deletion verification before restoring service.