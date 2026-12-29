# Discord → Telegram Media Router (82 Channels → Personal Telegram Account)

Automatically copies **new** uploaded photos and videos (and direct Discord CDN media links) from all **82 mapped Discord channels** in server **`987533334894772284`** (including **`987533336094339074`** → `General`) into their matching topics inside your private Telegram destination group (`TELEGRAM_TARGET` secret).

* **100% Cloud-Hosted on GitHub Actions:** Runs automatically **every 4 hours (2:17 AM, 6:17 AM, 10:17 AM, 2:17 PM, 6:17 PM, and 10:17 PM Calgary time, `America/Edmonton`, DST-aware)**. Nothing needs to stay installed or running on your computer.
* **Posts as Your Personal Telegram Account (`Telethon`):** Zero bots in Telegram, all 149 forum topics discovered automatically, all 82 exact channel-to-topic routes verified in [routes.json](DiscordTelegramMediaRouter/routes.json), and uploads up to **2,000 MiB (~2 GB)** per file.
* **New Uploads Only:** Encrypted progress cursors in `DiscordTelegramMediaRouter/router_state.enc` ensure old Discord history is skipped and each new photo/video is forwarded once.

---

## Run Manually Anytime (From Phone or Browser — Zero Local Files Needed)

Want to push new Discord uploads immediately without waiting for the next 4-hour scheduled sync?

1. Open **[Actions → moving-media-router](https://github.com/JibrilAbdulkadir14/movingMediaRouter/actions/workflows/moving-media-router.yml)** on GitHub (works on mobile or desktop).
2. Click **Run workflow** → choose mode **`sync`** → click **Run workflow**.
   *(Choose mode **`check`** anytime to run a read-only connection health check without sending media.)*

---

## Re-Setup From Scratch (Only Needed If Rotating Credentials Later)

All 5 secrets (`DISCORD_BOT_TOKEN`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `TELEGRAM_SESSION`, `TELEGRAM_TARGET`) are already saved in **[Actions Secrets](https://github.com/JibrilAbdulkadir14/movingMediaRouter/settings/secrets/actions)**.

If you ever reset your Discord bot token or unlink the Telegram device session in the future, you can regenerate everything from any computer with Python and GitHub CLI (`gh`):

```powershell
git clone https://github.com/JibrilAbdulkadir14/movingMediaRouter.git
cd movingMediaRouter
python -m venv .venv
.\.venv\Scripts\pip install -r DiscordTelegramMediaRouter\requirements.txt

# Full guided setup (Discord + Telegram + uploads GitHub secrets):
.\.venv\Scripts\python DiscordTelegramMediaRouter\setup_all.py

# Or regenerate only TELEGRAM_SESSION via QR code scan (no SMS code needed):
.\.venv\Scripts\python DiscordTelegramMediaRouter\qr_login.py
```

*(Note: If you rotate `TELEGRAM_SESSION` or `TELEGRAM_API_HASH`, delete `DiscordTelegramMediaRouter/router_state.enc` and run `sync` once so cursors re-bookmark cleanly at the newest message without re-uploading old history.)*

---

## Repository Contents

* [`.github/workflows/moving-media-router.yml`](.github/workflows/moving-media-router.yml) — Every-4-hours Calgary schedule (`2:17 AM, 6:17 AM, 10:17 AM, 2:17 PM, 6:17 PM, 10:17 PM America/Edmonton`) + manual `check`/`sync`/`tests` dispatch.
* [`DiscordTelegramMediaRouter/media_router.py`](DiscordTelegramMediaRouter/media_router.py) — Core Discord → Telethon media router.
* [`DiscordTelegramMediaRouter/routes.json`](DiscordTelegramMediaRouter/routes.json) — All 82 verified Discord channel ID → Telegram topic ID mappings.
* [`DiscordTelegramMediaRouter/router_state.enc`](DiscordTelegramMediaRouter/router_state.enc) — Encrypted per-channel message cursors.
* [`DiscordTelegramMediaRouter/setup_all.py`](DiscordTelegramMediaRouter/setup_all.py), [`qr_login.py`](DiscordTelegramMediaRouter/qr_login.py), [`telegram_gui_setup.py`](DiscordTelegramMediaRouter/telegram_gui_setup.py), [`generate_telegram_session.py`](DiscordTelegramMediaRouter/generate_telegram_session.py) — One-step credential setup helpers.
* [`DiscordTelegramMediaRouter/tests/`](DiscordTelegramMediaRouter/tests) — 31 offline unit tests (`python -m unittest discover -s tests -v`).
