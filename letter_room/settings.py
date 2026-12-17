import os
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> None:
    """Fill missing environment variables from a .env file (KEY=VALUE lines). Real env wins;
    within the file, a later line wins, as with other dotenv tools."""
    p = Path(path)
    if not p.exists():
        return
    values: dict[str, str] = {}
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    for key, value in values.items():
        os.environ.setdefault(key, value)
