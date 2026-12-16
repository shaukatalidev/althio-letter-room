import os
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> None:
    """Fill missing environment variables from a .env file (KEY=VALUE lines). Real env wins."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())
