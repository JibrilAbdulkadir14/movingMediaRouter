# Advanced Configuration & Troubleshooting

Core setup steps are in the [main README](../README.md).

## Pre-configured targets

The workflow in [moving-media-router.yml](../.github/workflows/moving-media-router.yml) already sets:

- `DISCORD_GUILD_ID`: `987533334894772284`
- `DISCORD_PRIMARY_CHANNEL_ID`: `987533336094339074`
- `TELEGRAM_TARGET`: stored in **GitHub Actions Secrets** (`secrets.TELEGRAM_TARGET`)

## Optional `ROUTER_CONFIG_JSON` secret

No `ROUTER_CONFIG_JSON` secret is required because `Telethon` reads all Telegram forum topics automatically. You only need `ROUTER_CONFIG_JSON` if you want explicit channel-ID overrides, automatic topic creation in Telegram for brand-new Discord channels, or user filtering:

```json
{
  "channel_overrides": {
    "987533336094339074": "1"
  },
  "auto_create_topics": false,
  "discord_author_id": ""
}
```

- `channel_overrides`: Maps a Discord channel/thread ID string directly to a Telegram topic ID string, overriding name matching.
- `auto_create_topics`: Set to `true` if you want unmatched Discord channels to automatically create new matching forum topics inside your configured `TELEGRAM_TARGET` destination group. Defaults to `false` so utility channels (`#rules`, `#welcome`, etc.) are safely skipped unless a matching Telegram topic exists.
- `discord_author_id`: Optional numeric Discord user ID (can also be set via the `DISCORD_AUTHOR_ID` secret) to forward only uploads from your own Discord account.

## Troubleshooting

- **Missing secrets:** Ensure `DISCORD_BOT_TOKEN`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `TELEGRAM_SESSION`, and `TELEGRAM_TARGET` are saved under **Settings → Secrets and variables → Actions**.
- **`TELEGRAM_SESSION is expired or invalid`:** If you terminated active sessions in Telegram Settings → Devices, re-run `python generate_telegram_session.py` locally and update `TELEGRAM_SESSION` (delete `DiscordTelegramMediaRouter/router_state.enc` if rotating session credentials).
- **Discord 403 / channel not visible:** Ensure the Discord bot is invited to server `987533334894772284` with **View Channel**, **Read Message History**, and **Message Content Intent**, and check per-channel permission overrides on private channels.
- **State push failure:** Ensure **Settings → Actions → General → Workflow permissions** is set to **Read and write permissions**.
