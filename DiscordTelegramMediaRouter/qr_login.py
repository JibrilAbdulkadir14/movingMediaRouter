"""Scan-to-login QR helper to regenerate TELEGRAM_SESSION without SMS codes.

Usage (if you ever need to reconnect Telegram from a computer):
    python -m venv .venv
    .venv\\Scripts\\pip install -r DiscordTelegramMediaRouter\\requirements.txt
    .venv\\Scripts\\python DiscordTelegramMediaRouter\\qr_login.py
"""

from __future__ import annotations

import asyncio
import getpass
import io
import subprocess
import webbrowser
from pathlib import Path

try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

import qrcode
import qrcode.image.svg
from telethon import TelegramClient, errors as tg_errors
from telethon.sessions import StringSession

REPO = "JibrilAbdulkadir14/movingMediaRouter"
HTML_PATH = Path(__file__).with_name("_scan_telegram_qr.html")


def _write_qr(url: str) -> None:
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    svg = buf.getvalue().decode("utf-8")
    HTML_PATH.write_text(
        f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="3">
        <title>Scan in Telegram</title></head>
        <body style="font-family:sans-serif;background:#0f172a;color:#fff;display:flex;align-items:center;justify-content:center;height:100vh;margin:0">
        <div style="background:#1e293b;padding:32px;border-radius:16px;text-align:center">
        <h2>Scan in Telegram &rarr; Settings &rarr; Devices &rarr; Link Desktop Device</h2>
        <div style="background:#fff;padding:16px;border-radius:12px;display:inline-block">{svg}</div>
        </div></body></html>""",
        encoding="utf-8",
    )


async def main() -> None:
    api_id = int(input("Enter TELEGRAM_API_ID: ").strip())
    api_hash = input("Enter TELEGRAM_API_HASH: ").strip()

    client = TelegramClient(StringSession(), api_id, api_hash)
    await client.connect()
    try:
        qr = await client.qr_login()
        _write_qr(qr.url)
        webbrowser.open(HTML_PATH.as_uri())
        print("Opened QR code in your browser. Scan it in Telegram -> Settings -> Devices -> Link Desktop Device...")

        for _ in range(15):
            try:
                await qr.wait(timeout=28)
                break
            except (asyncio.TimeoutError, tg_errors.AuthTokenExpiredError):
                await qr.recreate()
                _write_qr(qr.url)
            except tg_errors.SessionPasswordNeededError:
                pw = getpass.getpass("Enter Telegram 2FA Cloud Password: ") or input("Enter Telegram 2FA Cloud Password: ")
                await client.sign_in(password=pw.strip())
                break
        else:
            raise RuntimeError("QR code expired without being scanned.")

        session_str = client.session.save()
        try:
            subprocess.run(["gh", "secret", "set", "TELEGRAM_SESSION", "--repo", REPO], input=session_str, text=True, check=True)
            print("\nAutomatically updated TELEGRAM_SESSION in GitHub Secrets!")
        except Exception:
            print("\nCopy this into your GitHub TELEGRAM_SESSION secret:\n")
            print(session_str)
    finally:
        HTML_PATH.unlink(missing_ok=True)
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
