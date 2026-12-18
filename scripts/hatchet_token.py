"""Make sure .env holds a Hatchet API token that the running hatchet-lite accepts.

    python scripts/hatchet_token.py

A token already in .env is kept if Hatchet still accepts it. Otherwise (empty, or minted by a
hatchet-lite whose volume has since been removed) a new one is minted with hatchet-admin inside
the container and written into .env. The token itself is never printed.
"""

import re
import subprocess
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
SERVER = "http://localhost:8888"
TENANT = "707d0855-80ab-4e1f-a156-f1c4546cbf52"  # hatchet-lite's default tenant
JWT = re.compile(r"^[\w-]+\.[\w-]+\.[\w-]+$")


def current() -> str:
    for line in reversed(ENV.read_text().splitlines()):
        if line.strip().startswith("HATCHET_CLIENT_TOKEN="):
            return line.split("=", 1)[1].strip()
    return ""


def accepted(token: str) -> bool:
    resp = httpx.get(
        f"{SERVER}/api/v1/tenants/{TENANT}/workflows",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
    )
    return resp.status_code == 200


def mint() -> str:
    out = subprocess.run(
        ["docker", "compose", "exec", "-T", "hatchet-lite", "/hatchet-admin", "token", "create"]
        + ["--config", "/config", "--tenant-id", TENANT, "--name", "letter-room"],
        check=False,
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    tokens = [line.strip() for line in out.stdout.splitlines() if JWT.match(line.strip())]
    if out.returncode or not tokens:
        sys.exit(f"hatchet-admin could not create a token (exit {out.returncode}):\n{out.stderr}")
    return tokens[-1]


def write(token: str) -> None:
    lines = ENV.read_text().splitlines()
    found = False
    for i, line in enumerate(lines):
        if line.strip().startswith("HATCHET_CLIENT_TOKEN="):
            lines[i] = f"HATCHET_CLIENT_TOKEN={token}"
            found = True
    if not found:
        lines.append(f"HATCHET_CLIENT_TOKEN={token}")
    ENV.write_text("\n".join(lines) + "\n")


def main() -> int:
    token = current()
    if token and accepted(token):
        print("Hatchet token: the one in .env works")
        return 0
    token = mint()
    if not accepted(token):
        sys.exit("Hatchet did not accept the token it just made")
    write(token)
    print("Hatchet token: made a new one and saved it in .env")
    return 0


if __name__ == "__main__":
    sys.exit(main())
