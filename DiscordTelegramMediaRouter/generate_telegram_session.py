"""One-time local helper to generate your TELEGRAM_SESSION string for GitHub Actions.

Run locally on your own computer:
    cd DiscordTelegramMediaRouter
    python generate_telegram_session.py

Your phone number, login code, and session string stay in your local terminal
and are never written to disk or committed to git.
"""

from __future__ import annotations

import asyncio
import getpass

from telethon import TelegramClient
from telethon.sessions import StringSession


async def _create_session() -> None:
    print("=== Telegram Personal Session Generator ===")
    print("1. Open https://my.telegram.org and sign in with your phone number.")
    print("2. Click 'API development tools' and copy your App api_id and App api_hash.\n")

    raw_api_id = input("Enter TELEGRAM_API_ID: ").strip()
    if not raw_api_id.isdigit():
        raise SystemExit("ERROR: TELEGRAM_API_ID must be a number.")
    api_id = int(raw_api_id)

    api_hash = getpass.getpass("Enter TELEGRAM_API_HASH (input hidden): ").strip()
    if not api_hash:
        api_hash = input("Enter TELEGRAM_API_HASH: ").strip()
    if not api_hash:
        raise SystemExit("ERROR: TELEGRAM_API_HASH is required.")

    async with TelegramClient(StringSession(), api_id, api_hash) as client:
        await client.start()
        me = await client.get_me()
        session_str = client.session.save()

    print("\nSigned in successfully as:", getattr(me, "first_name", "Telegram User"))
    print("\nCopy the value below into your GitHub repository secret named TELEGRAM_SESSION:")
    print("-" * 72)
    print(session_str)
    print("-" * 72)
    print("\nKeep this string private—treat it like a password.")


if __name__ == "__main__":
    asyncio.run(_create_session())
