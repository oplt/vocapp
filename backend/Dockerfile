FROM python:3.14-slim

WORKDIR /app

RUN pip install --no-cache-dir uv
COPY backend/pyproject.toml backend/uv.lock backend/README.md ./
COPY backend/server ./server
COPY backend/migrations ./migrations
COPY backend/alembic.ini ./
COPY app/assets/content ./assets/content
COPY content/schemas ./content/schemas
COPY content-contract /content-contract

RUN uv sync --locked --no-dev

EXPOSE 8000
CMD ["uv", "run", "uvicorn", "server.main:app", "--host", "0.0.0.0", "--port", "8000"]