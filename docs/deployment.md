## Deployment modes

The backend is optional and has no learner-facing dependency. Development may
use SQLite, but production requires PostgreSQL and Alembic migrations.

## Configuration

Set all secrets through the runtime environment or secret manager:

- `DATABASE_URL`: PostgreSQL URL; never SQLite in production.
- `JWT_SECRET`: random secret of at least 32 bytes.
- `APP_ENV=production`.
- `CORS_ORIGINS`: explicit allowed origins as a JSON list.
- `GENERATION_PROVIDER=fake|groq|none`.
- `GROQ_API_KEY`: trusted-server only, when Groq is enabled.
- `GROQ_MODEL`, timeout, retry, quota, and cost settings.

Startup rejects an insecure JWT secret, SQLite, or wildcard CORS in production.

## Database migration

```bash
cd backend
DATABASE_URL="$DATABASE_URL" uv run alembic upgrade head
```

Deploy migrations before the new application binary. Back up PostgreSQL first.
Roll back application code if migration-dependent behavior fails; only downgrade
the database after validating backup compatibility.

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