"""Run ONCE on your own computer to save a signed-in Unstop session.

    pip install playwright && playwright install chromium
    python scripts/save_unstop_session.py

A visible browser opens. Log in yourself (including any OTP / reCAPTCHA), then press Enter here.
The session is written to your home folder, outside the repository. It is as sensitive as your password.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

OUTPUT = Path.home() / "unstop_storage_state.json"


def _is_unstop(host: str) -> bool:
    host = host.lstrip(".")
    return host == "unstop.com" or host.endswith(".unstop.com")


def unstop_only(state: dict) -> dict:
    """Drop everything that is not Unstop's (e.g. Google account cookies)."""
    return {
        "cookies": [c for c in state.get("cookies", []) if _is_unstop(c.get("domain", ""))],
        "origins": [o for o in state.get("origins", []) if _is_unstop(urlparse(o.get("origin", "")).hostname or "")],
    }


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        context.new_page().goto("https://unstop.com/auth/login", wait_until="domcontentloaded")
        input("Log in to Unstop in the browser window. When you are signed in, press Enter here... ")
        state = unstop_only(context.storage_state())
        browser.close()

    data = json.dumps(state, separators=(",", ":"))
    OUTPUT.touch(mode=0o600, exist_ok=True)
    os.chmod(OUTPUT, 0o600)
    OUTPUT.write_text(data, encoding="utf-8")
    print(f"\nSaved {len(data)} characters to {OUTPUT}")
    print("Next:")
    print("  1. Railway > your service > Variables > add UNSTOP_STORAGE_STATE_JSON")
    print("  2. Paste the whole file content as the value, then deploy the change.")
    print(f"  3. Delete {OUTPUT}. Never commit or share it.")


if __name__ == "__main__":
    main()
