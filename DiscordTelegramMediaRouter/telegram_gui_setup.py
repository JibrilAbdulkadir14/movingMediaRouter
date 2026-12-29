"""Always-on-top Windows popup dialog to sign into Telegram, upload GitHub Secrets, and start sync."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

_VENV_PYTHON = Path(__file__).resolve().parent.parent / ".venv" / "Scripts" / "python.exe"
if _VENV_PYTHON.exists() and Path(sys.executable).resolve() != _VENV_PYTHON.resolve():
    raise SystemExit(subprocess.call([str(_VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]]))

import tkinter as tk
from tkinter import messagebox, simpledialog

try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

from telethon import TelegramClient, errors as tg_errors, functions, types
from telethon.sessions import StringSession

from media_router import parse_telegram_invite_hash

REPO = "JibrilAbdulkadir14/movingMediaRouter"


def save_secret(name: str, value: str) -> None:
    subprocess.run(
        ["gh", "secret", "set", name, "--repo", REPO],
        input=value,
        text=True,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def ask_credentials_dialog(root: tk.Tk) -> tuple[str, str, str] | None:
    result: dict[str, str] = {}

    win = tk.Toplevel(root)
    win.title("Telegram Setup — Moving Media Router")
    win.attributes("-topmost", True)
    win.resizable(False, False)
    win.configure(padx=20, pady=16)

    tk.Label(
        win,
        text="Paste your Telegram API details from https://my.telegram.org",
        font=("Segoe UI", 11, "bold"),
    ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))

    tk.Label(win, text="App api_id (numbers):", font=("Segoe UI", 10)).grid(row=1, column=0, sticky="w", pady=4)
    api_id_entry = tk.Entry(win, width=38, font=("Consolas", 10))
    api_id_entry.grid(row=1, column=1, pady=4, padx=(10, 0))

    tk.Label(win, text="App api_hash:", font=("Segoe UI", 10)).grid(row=2, column=0, sticky="w", pady=4)
    api_hash_entry = tk.Entry(win, width=38, font=("Consolas", 10))
    api_hash_entry.grid(row=2, column=1, pady=4, padx=(10, 0))

    tk.Label(win, text="Phone (+1...):", font=("Segoe UI", 10)).grid(row=3, column=0, sticky="w", pady=4)
    phone_entry = tk.Entry(win, width=38, font=("Consolas", 10))
    phone_entry.insert(0, "+1")
    phone_entry.grid(row=3, column=1, pady=4, padx=(10, 0))

    def on_submit():
        aid = api_id_entry.get().strip()
        ahash = api_hash_entry.get().strip()
        phone = phone_entry.get().strip().replace(" ", "").replace("-", "")
        if not aid.isdigit():
            messagebox.showerror("Invalid api_id", "App api_id must contain only digits.", parent=win)
            return
        if len(ahash) < 16:
            messagebox.showerror("Invalid api_hash", "Please paste the full 32-character App api_hash.", parent=win)
            return
        if not phone.startswith("+") or len(phone) < 8:
            messagebox.showerror("Invalid Phone", "Include country code starting with +, e.g. +14035551234", parent=win)
            return
        result["api_id"] = aid
        result["api_hash"] = ahash
        result["phone"] = phone
        win.destroy()

    def on_cancel():
        win.destroy()

    btn_frame = tk.Frame(win)
    btn_frame.grid(row=4, column=0, columnspan=2, pady=(14, 0), sticky="e")
    tk.Button(btn_frame, text="Cancel", width=10, command=on_cancel).pack(side="right", padx=(8, 0))
    tk.Button(btn_frame, text="Send Login Code", width=16, default="active", command=on_submit).pack(side="right")

    win.update_idletasks()
    w, h = win.winfo_width(), win.winfo_height()
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry(f"+{(sw - w) // 2}+{(sh - h) // 2}")
    win.lift()
    win.focus_force()
    api_id_entry.focus_set()
    win.bind("<Return>", lambda _e: on_submit())
    root.wait_window(win)

    if not result:
        return None
    return result["api_id"], result["api_hash"], result["phone"]


async def run_gui_flow() -> None:
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)

    creds = ask_credentials_dialog(root)
    if creds is None:
        root.destroy()
        return

    api_id, api_hash, phone = creds
    client = TelegramClient(StringSession(), int(api_id), api_hash)
    await client.connect()
    try:
        sent = await client.send_code_request(phone)
        code = simpledialog.askstring(
            "Telegram Verification Code",
            f"Enter the 5-digit login code just sent to your Telegram app for {phone}:",
            parent=root,
        )
        if not code:
            return
        try:
            await client.sign_in(phone=phone, code=code.strip(), phone_code_hash=sent.phone_code_hash)
        except tg_errors.SessionPasswordNeededError:
            pw = simpledialog.askstring(
                "Telegram 2FA Password",
                "Enter your Telegram Two-Step Verification cloud password:",
                show="*",
                parent=root,
            )
            if not pw:
                return
            await client.sign_in(password=pw)

        invite_hash = parse_telegram_invite_hash(os.environ.get("TELEGRAM_TARGET", ""))
        if invite_hash:
            invite = await client(functions.messages.CheckChatInviteRequest(hash=invite_hash))
            if not isinstance(invite, types.ChatInviteAlready):
                await client(functions.messages.ImportChatInviteRequest(hash=invite_hash))

        session_str = client.session.save()
        save_secret("TELEGRAM_API_ID", api_id)
        save_secret("TELEGRAM_API_HASH", api_hash)
        save_secret("TELEGRAM_SESSION", session_str)

        subprocess.run(
            ["gh", "workflow", "run", "moving-media-router.yml", "--repo", REPO, "-f", "mode=sync"],
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        messagebox.showinfo(
            "All Done!",
            "Connected! All GitHub Secrets are saved and your initial sync is now running.\n\n"
            "New photos and videos will automatically forward to Telegram every 4 hours (2 AM, 6 AM, 10 AM, 2 PM, 6 PM, 10 PM Calgary time).",
            parent=root,
        )
    except Exception as exc:
        messagebox.showerror("Setup Error", str(exc), parent=root)
        raise
    finally:
        await client.disconnect()
        root.destroy()


if __name__ == "__main__":
    asyncio.run(run_gui_flow())
