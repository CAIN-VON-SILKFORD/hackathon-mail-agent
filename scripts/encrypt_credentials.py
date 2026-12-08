"""Helper to encrypt platform credentials JSON with Fernet before storing in env vars."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from cryptography.fernet import Fernet


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python -m scripts.encrypt_credentials <path-to-credentials.json>")
        raise SystemExit(1)

    raw = Path(sys.argv[1]).read_text(encoding="utf-8")
    json.loads(raw)  # Validate JSON
    key = Fernet.generate_key()
    encrypted = Fernet(key).encrypt(raw.encode("utf-8")).decode("utf-8")
    print("CREDENTIALS_FERNET_KEY=" + key.decode("utf-8"))
    print("PLATFORM_CREDENTIALS_JSON=" + encrypted)


if __name__ == "__main__":
    main()
