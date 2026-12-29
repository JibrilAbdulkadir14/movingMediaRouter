r"""One-step interactive wizard to connect Discord + Telegram, save GitHub Secrets, and start the workflow.

Run locally on your computer:
    C:\Users\jibril.abdulkadir\movingMediaRouter\.venv\Scripts\python.exe C:\Users\jibril.abdulkadir\movingMediaRouter\DiscordTelegramMediaRouter\setup_all.py

Everything entered here stays on your local screen, uploads encrypted directly to GitHub Actions
via `gh secret set`, and triggers the initial `sync` run automatically.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import webbrowser
from pathlib import Path

_VENV_PYTHON = Path(__file__).resolve().parent.parent / ".venv" / "Scripts" / "python.exe"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    raise SystemExit(subprocess.call([str(_VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]]))

try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

import requests
from telethon import TelegramClient, functions, types
from telethon.sessions import StringSession

from media_router import parse_telegram_invite_hash

REPO = "JibrilAbdulkadir14/movingMediaRouter"
GUILD_ID = "987533334894772284"
DISCORD_BOT_PORTAL = "https://discord.com/developers/applications/1564756749079150684/bot"
DISCORD_INVITE_URL = (
    "https://discord.com/oauth2/authorize?client_id=1564756749079150684"
    "&scope=bot&permissions=66560&guild_id=987533334894772284&disable_guild_select=true"
)
TELEGRAM_API_PORTAL = "https://my.telegram.org"


def prompt_Discord_token() -> str:
    print("\n" + "=" * 70)
    print("STEP 1 OF 3: Connect Discord Bot (Read-Only)")
    print("=" * 70)
    print(f"Opening Discord Bot page in your browser:\n  {DISCORD_BOT_PORTAL}")
    print("  1. Scroll down to 'Privileged Gateway Intents' -> Turn ON 'Message Content Intent' -> Save Changes.")
    print("  2. Scroll up -> Click 'Reset Token' (or Copy) to get your Bot Token.\n")
    try:
        webbrowser.open(DISCORD_BOT_PORTAL)
    except Exception:
        pass

    while True:
        token = input("Paste your DISCORD_BOT_TOKEN here and press Enter: ").strip().strip('"').strip("'")
        if token.lower().startswith("bot "):
            token = token[4:].strip()
        if not token:
            print("  Token cannot be empty. Please paste the Bot Token from Discord Developer Portal.")
            continue

        resp = requests.get(
            "https://discord.com/api/v10/applications/@me",
            headers={"Authorization": f"Bot {token}"},
            timeout=20,
        )
        if resp.status_code in (401, 403):
            print("  Discord rejected that token (401/403). Make sure you copied the Bot Token (not Client Secret).")
            continue
        resp.raise_for_status()
        app = resp.json()
        app_id = app.get("id", "1564756749079150684")
        app_name = app.get("name", "Bot")
        flags = int(app.get("flags", 0))
        if not (flags & ((1 << 18) | (1 << 19))):
            print(f"  WARNING: 'Message Content Intent' is still OFF on '{app_name}'.")
            print("  Go to Left Menu -> Bot -> Turn ON 'Message Content Intent' -> Save Changes, then press Enter...")
            input()
            continue

        invite_url = (
            f"https://discord.com/oauth2/authorize?client_id={app_id}"
            f"&scope=bot&permissions=66560&guild_id={GUILD_ID}&disable_guild_select=true"
        )

        # Check server membership
        while True:
            ch_resp = requests.get(
                f"https://discord.com/api/v10/guilds/{GUILD_ID}/channels",
                headers={"Authorization": f"Bot {token}"},
                timeout=20,
            )
            if ch_resp.status_code == 200:
                print(f"  SUCCESS! '{app_name}' is connected and sees {len(ch_resp.json())} channels in your Discord server.")
                return token
            print(f"\n  Almost there: '{app_name}' needs to be added to your Discord server.")
            print(f"  Opening the 1-click invite page in your browser:\n  {invite_url}")
            try:
                webbrowser.open(invite_url)
            except Exception:
                pass
            input("  Click 'Continue' -> 'Authorize' in your browser, then press Enter here...")


async def prompt_telegram_session() -> tuple[str, str, str, str]:
    print("\n" + "=" * 70)
    print("STEP 2 OF 3: Sign in to Your Personal Telegram Account (Zero Bots)")
    print("=" * 70)
    print(f"Opening Telegram API portal in your browser:\n  {TELEGRAM_API_PORTAL}")
    print("  1. Sign in with your phone number (Telegram sends the code inside your Telegram app).")
    print("  2. Click 'API development tools' (create an app with any title/short name if prompted).")
    print("  3. Copy 'App api_id' and 'App api_hash'.\n")
    try:
        webbrowser.open(TELEGRAM_API_PORTAL)
    except Exception:
        pass

    while True:
        api_id = input("Paste TELEGRAM_API_ID (numbers only): ").strip()
        if api_id.isdigit():
            break
        print("  TELEGRAM_API_ID must be digits only (e.g. 12345678).")

    while True:
        api_hash = input("Paste TELEGRAM_API_HASH: ").strip()
        if len(api_hash) >= 16:
            break
        print("  TELEGRAM_API_HASH looks too short—copy the 32-character App api_hash.")

    telegram_target = os.environ.get("TELEGRAM_TARGET", "").strip()
    while not telegram_target:
        telegram_target = input("Paste TELEGRAM_TARGET (t.me/+invite link or -100... group ID): ").strip()

    print("\nNow signing in to Telegram via Telethon (enter your phone number with country code, e.g. +1403...):")
    client = TelegramClient(StringSession(), int(api_id), api_hash)
    await client.start()
    try:
        me = await client.get_me()
        print(f"  Signed in as: {getattr(me, 'first_name', 'Telegram User')}")

        invite_hash = parse_telegram_invite_hash(telegram_target)
        if invite_hash:
            invite = await client(functions.messages.CheckChatInviteRequest(hash=invite_hash))
            if isinstance(invite, types.ChatInviteAlready):
                print(f"  Verified membership in Telegram group: {getattr(invite.chat, 'title', 'Target Group')}")
            else:
                print("  Joining configured Telegram destination group with your Telegram account...")
                await client(functions.messages.ImportChatInviteRequest(hash=invite_hash))
                print("  Joined destination Telegram group!")

        session_str = client.session.save()
        return api_id, api_hash, session_str, telegram_target
    finally:
        await client.disconnect()


def save_secret(name: str, value: str) -> None:
    subprocess.run(
        ["gh", "secret", "set", name, "--repo", REPO],
        input=value,
        text=True,
        check=True,
    )
    print(f"  Saved encrypted GitHub secret: {name}")


def main() -> None:
    skip_discord = "--telegram-only" in sys.argv
    discord_token = None if skip_discord else prompt_Discord_token()
    api_id, api_hash, session_str, telegram_target = asyncio.run(prompt_telegram_session())

    print("\n" + "=" * 70)
    print("STEP 3 OF 3: Uploading Encrypted Secrets & Starting GitHub Actions")
    print("=" * 70)
    if discord_token:
        save_secret("DISCORD_BOT_TOKEN", discord_token)
    save_secret("TELEGRAM_API_ID", api_id)
    save_secret("TELEGRAM_API_HASH", api_hash)
    save_secret("TELEGRAM_SESSION", session_str)
    if telegram_target:
        save_secret("TELEGRAM_TARGET", telegram_target)

    print("\nTriggering initial 'sync' workflow run on GitHub Actions...")
    subprocess.run(
        ["gh", "workflow", "run", "moving-media-router.yml", "--repo", REPO, "-f", "mode=sync"],
        check=True,
    )
    print("\nALL DONE! Initial sync has been launched on GitHub Actions.")
    print(f"View live progress at: https://github.com/{REPO}/actions")
    print("Going forward, it will run automatically every 4 hours (2 AM, 6 AM, 10 AM, 2 PM, 6 PM, 10 PM Calgary time)!")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nSetup cancelled.")
        sys.exit(1)
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        input("\nPress Enter to close...")
        sys.exit(1)
    input("\nPress Enter to close this window...")
