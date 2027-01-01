from fastapi import FastAPI

app = FastAPI(title="Vocabulary Learning Backend", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    """Report whether the backend process is running."""
    return {"status": "ok"}
