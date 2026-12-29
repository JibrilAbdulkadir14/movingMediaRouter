"""Forward Discord channel & thread photos/videos to Telegram topics via Telethon.

Scheduled GitHub Actions router:
- Reads Discord server 987533334894772284 (including channel 987533336094339074 and all topic channels/threads)
  using an official read-only Discord Bot token.
- Posts actual photo/video files into your configured `TELEGRAM_TARGET` destination group directly from your
  personal Telegram account using Telegram's official MTProto Client API (Telethon)—zero Telegram bots,
  automatic topic discovery, and up to 2,000 MiB per file.
"""

from __future__ import annotations

import asyncio
import base64
import difflib
import hashlib
import inspect
import json
import mimetypes
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests
from cryptography.fernet import Fernet, InvalidToken
from telethon import TelegramClient, errors as tg_errors, functions, types
from telethon.sessions import StringSession

import router_cooldown as cooldown

DISCORD_API = "https://discord.com/api/v10"
DEFAULT_DISCORD_GUILD_ID = "987533334894772284"
DEFAULT_PRIMARY_CHANNEL_ID = "987533336094339074"
DEFAULT_TELEGRAM_TARGET = ""

STATE_FILE = Path(__file__).with_name("router_state.enc")
ROUTES_FILE = Path(__file__).with_name("routes.json")
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic", ".avif")
VIDEO_EXTENSIONS = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".wmv", ".mpeg", ".mpg", ".3gp")
NOISE_WORDS = {
    "discord", "telegram", "tg", "channel", "topic", "photos", "photo",
    "pictures", "picture", "images", "image", "videos", "video", "media",
    "uploads", "updates", "clips", "posts",
}
MAX_BYTES = 2000 * 1024 * 1024  # 2,000 MiB standard Telegram MTProto upload limit.
SESSION = requests.Session()


class MediaTooLarge(ValueError):
    """A media attachment exceeds the Telegram upload size limit."""


def get_secret(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing GitHub Actions secret {name}")
    return value


def discord_request(token: str, route: str, params=None):
    for attempt in range(5):
        try:
            response = SESSION.get(
                f"{DISCORD_API}{route}",
                headers={"Authorization": f"Bot {token}"},
                params=params,
                timeout=40,
            )
        except requests.RequestException:
            if attempt == 4:
                raise RuntimeError("Discord API network request failed") from None
            time.sleep(2 ** attempt)
            continue
        if response.status_code == 429:
            delay = cooldown.discord_retry_after(response)
            if not delay or delay > 60 or attempt == 4:
                cooldown.stop_for_rate_limit("Discord", delay)
            time.sleep(max(delay, 1.0) + 1)
            continue
        if response.status_code >= 500 and attempt < 4:
            time.sleep(2 ** attempt)
            continue
        response.raise_for_status()
        return response.json()
    raise RuntimeError("Discord repeatedly rate limited the bot")


def normalize_name(value: str) -> str:
    text = unicodedata.normalize("NFKD", value.casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.findall(r"[a-z0-9]+", text))


def canonical_name(value: str) -> str:
    words = normalize_name(value).split()
    simplified = [word for word in words if word not in NOISE_WORDS]
    return " ".join(simplified) if simplified else " ".join(words)


def match_topic(channel_name: str, topics: dict) -> tuple[str | None, str]:
    """Find a unique confident name match; NEVER guess ambiguous destinations.

    topics: mapping topic ID strings to {name: str}.
    """
    if not topics:
        return None, "no topics found"
    if not normalize_name(channel_name):
        return None, "channel name has no recognizable letters or digits"
    entries = [(str(topic_id), item["name"]) for topic_id, item in topics.items()]
    exact = [(topic_id, name) for topic_id, name in entries if normalize_name(name) == normalize_name(channel_name)]
    if len(exact) == 1:
        return exact[0][0], "exact name"
    if len(exact) > 1:
        return None, "ambiguous exact names"
    source = canonical_name(channel_name)
    canonical = [(topic_id, name) for topic_id, name in entries if canonical_name(name) == source]
    if len(canonical) == 1:
        return canonical[0][0], "similar name (platform/media suffix ignored)"
    if len(canonical) > 1:
        return None, "ambiguous similar names"
    if len(source) < 5:
        return None, "no safe name match (short name)"
    scores = sorted(
        [(difflib.SequenceMatcher(None, source, canonical_name(name)).ratio(), topic_id, name) for topic_id, name in entries],
        reverse=True,
    )
    best = scores[0]
    runner_up = scores[1][0] if len(scores) > 1 else 0
    if best[0] >= 0.89 and best[0] - runner_up >= 0.12:
        return best[1], f"close spelling ({best[0]:.0%})"
    if best[0] >= 0.70:
        return None, f"possible topic ({best[0]:.0%}); not confident enough"
    return None, "no similar topic found"


def _valid_target_spec(spec) -> bool:
    if not isinstance(spec, str):
        return False
    if re.fullmatch(r"[1-9][0-9]*", spec):
        return True
    if spec.lower().startswith("name:") and normalize_name(spec[5:]):
        return True
    return False


def _valid_route_value(target) -> bool:
    if _valid_target_spec(target):
        return True
    return isinstance(target, list) and len(target) >= 1 and all(_valid_target_spec(item) for item in target)


def load_static_routes() -> dict[str, str | list[str]]:
    """Load the verified Discord channel ID -> Telegram topic target(s) table from routes.json."""
    if not ROUTES_FILE.exists():
        return {}
    pairs = json.loads(ROUTES_FILE.read_text(encoding="utf-8"), object_pairs_hook=list)
    routes = dict(pairs)
    if len(routes) != len(pairs):
        raise RuntimeError("Duplicate Discord channel IDs in routes.json")
    for source, target in routes.items():
        if not (isinstance(source, str) and re.fullmatch(r"[1-9][0-9]*", source) and _valid_route_value(target)):
            raise RuntimeError("Every route in routes.json must map a positive channel ID string to valid topic ID/name target(s)")
    return routes


def load_routing_config() -> dict:
    """Optional ROUTER_CONFIG_JSON for explicit channel-to-topic overrides or author filtering."""
    raw = os.environ.get("ROUTER_CONFIG_JSON", "").strip()
    if not raw:
        return {"topics": {}, "channel_overrides": {}, "auto_create_topics": False, "discord_author_id": ""}
    try:
        config = json.loads(raw)
    except (TypeError, ValueError):
        raise RuntimeError("ROUTER_CONFIG_JSON must be a JSON object") from None
    if not isinstance(config, dict):
        raise RuntimeError("ROUTER_CONFIG_JSON must be a JSON object")
    topics = config.get("topics", {})
    overrides = config.get("channel_overrides", {})
    auto_create = config.get("auto_create_topics", False)
    author_id = str(config.get("discord_author_id", "") or "").strip()

    if not isinstance(topics, dict) or not isinstance(overrides, dict):
        raise RuntimeError("ROUTER_CONFIG_JSON topics and channel_overrides must be objects")
    if not isinstance(auto_create, bool):
        raise RuntimeError("ROUTER_CONFIG_JSON auto_create_topics must be a boolean")
    for tid, item in topics.items():
        if not str(tid).isdigit() or int(tid) < 1 or not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            raise RuntimeError("Each configured topic needs a positive topic ID and a name")
    for cid, tid in overrides.items():
        if not str(cid).isdigit() or not _valid_route_value(tid):
            raise RuntimeError("Channel overrides must map numeric channel IDs to valid topic target string(s)")
    if author_id and not author_id.isdigit():
        raise RuntimeError("discord_author_id must be a numeric Discord user ID string")

    return {
        **config,
        "topics": {str(k): v for k, v in topics.items()},
        "channel_overrides": {str(k): v for k, v in overrides.items()},
        "auto_create_topics": auto_create,
        "discord_author_id": author_id,
    }


def resolve_target_spec(spec: str, topics: dict) -> tuple[str | None, str]:
    if spec.isdigit():
        if spec in topics:
            return spec, "explicit channel-to-topic mapping"
        return None, "explicit destination is missing; automatic matching disabled for this channel"
    if spec.lower().startswith("name:"):
        query = spec[5:].strip()
        matched, reason = match_topic(query, topics)
        if matched is not None:
            return matched, f"explicit topic name ({reason})"
        return None, f"explicit destination topic '{query}' not matched ({reason}); automatic matching disabled"
    return None, "invalid destination specification"


def resolve_channel_routes(
    channel: dict,
    topics: dict,
    overrides: dict,
    *,
    primary_channel_id: str = DEFAULT_PRIMARY_CHANNEL_ID,
    is_forum: bool = True,
) -> tuple[list[str], str]:
    """Resolve one or more destination Telegram topic IDs for a Discord channel."""
    cid = str(channel.get("id", ""))
    raw_override = overrides.get(cid)
    if raw_override is not None:
        specs = [raw_override] if isinstance(raw_override, str) else list(raw_override)
        resolved: list[str] = []
        reasons: list[str] = []
        for spec in specs:
            tid, reason = resolve_target_spec(spec, topics)
            if tid is None:
                return [], reason
            if tid not in resolved:
                resolved.append(tid)
                reasons.append(reason)
        summary = reasons[0] if len(resolved) == 1 else f"explicit multi-topic mapping ({len(resolved)} topics)"
        return resolved, summary

    if not is_forum:
        if "main" in topics:
            return ["main"], "non-forum destination group"
        return [], "destination group unavailable"

    matched, explanation = match_topic(channel.get("name", ""), topics)
    if matched is not None:
        return [matched], explanation

    if (
        primary_channel_id
        and cid == str(primary_channel_id)
        and "1" in topics
        and not explanation.startswith(("ambiguous", "possible topic"))
    ):
        return ["1"], "primary Discord channel routed to Telegram General topic"

    return [], explanation


def resolve_channel_route(
    channel: dict,
    topics: dict,
    overrides: dict,
    *,
    primary_channel_id: str = DEFAULT_PRIMARY_CHANNEL_ID,
    is_forum: bool = True,
) -> tuple[str | None, str]:
    """Single-route helper preserved for callers expecting one destination ID."""
    targets, explanation = resolve_channel_routes(
        channel,
        topics,
        overrides,
        primary_channel_id=primary_channel_id,
        is_forum=is_forum,
    )
    return (targets[0] if targets else None), explanation


def channel_label(channel: dict) -> str:
    # Public repository safety: keep private channel and topic names out of workflow logs.
    return "channel " + hashlib.sha256(str(channel["id"]).encode()).hexdigest()[:10]


def default_state() -> dict:
    return {
        "version": 2,
        "telegram_peer_id": None,
        "telegram_target_hash": "",
        "channels": {},
    }


def state_cipher() -> Fernet:
    session = get_secret("TELEGRAM_SESSION")
    api_hash = get_secret("TELEGRAM_API_HASH")
    digest = hashlib.sha256(
        b"discord-telethon-state-v2:" + session.encode() + b":" + api_hash.encode()
    ).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def load_state() -> dict:
    if not STATE_FILE.exists():
        return default_state()
    try:
        state = json.loads(state_cipher().decrypt(STATE_FILE.read_bytes()))
    except InvalidToken:
        raise RuntimeError(
            "Cannot decrypt forwarding state. Keep the same TELEGRAM_SESSION and TELEGRAM_API_HASH "
            "or delete DiscordTelegramMediaRouter/router_state.enc to re-initialize from newest messages"
        ) from None
    if state.get("version") not in (1, 2):
        raise RuntimeError("Unexpected forwarding-state format")
    return {**default_state(), **state, "version": 2}


def save_state(state: dict):
    cipher = state_cipher()
    payload = json.dumps(state, sort_keys=True, ensure_ascii=False).encode()
    if STATE_FILE.exists():
        try:
            if cipher.decrypt(STATE_FILE.read_bytes()) == payload:
                return
        except InvalidToken:
            raise RuntimeError("Refusing to overwrite forwarding state encrypted with different Telegram credentials") from None
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_bytes(cipher.encrypt(payload))
    tmp.replace(STATE_FILE)


def parse_telegram_invite_hash(target: str) -> str | None:
    cleaned = (target or "").strip()
    match = re.fullmatch(
        r"(?:https?://)?(?:t\.me|telegram\.me)/(?:\+|joinchat/)([A-Za-z0-9_-]+)/?",
        cleaned,
        flags=re.I,
    )
    return match.group(1) if match else None


async def resolve_telegram_group(client: TelegramClient, target: str, state: dict, *, allow_join: bool):
    """Resolve a t.me/+invite link, @username, or numeric -100 ID to a Telegram entity."""
    target_hash = hashlib.sha256(target.strip().encode()).hexdigest()[:16]
    cached_id = state.get("telegram_peer_id")
    if cached_id and state.get("telegram_target_hash") == target_hash:
        try:
            return await client.get_entity(types.PeerChannel(int(cached_id)))
        except Exception as exc:
            if isinstance(exc, tg_errors.FloodWaitError) or cooldown.is_telegram_rate_limit(exc):
                raise
            try:
                return await client.get_entity(int(cached_id))
            except Exception as exc:
                if isinstance(exc, tg_errors.FloodWaitError) or cooldown.is_telegram_rate_limit(exc):
                    raise

    invite_hash = parse_telegram_invite_hash(target)
    if invite_hash:
        invite = await client(functions.messages.CheckChatInviteRequest(hash=invite_hash))
        if isinstance(invite, types.ChatInviteAlready):
            entity = invite.chat
        elif allow_join:
            updates = await client(functions.messages.ImportChatInviteRequest(hash=invite_hash))
            if not getattr(updates, "chats", None):
                raise RuntimeError("Joined Telegram invite link, but no destination group was returned")
            entity = updates.chats[0]
        else:
            raise RuntimeError(
                "Your Telegram account is not a member of the configured TELEGRAM_TARGET invite link yet. "
                "Join the group in Telegram first (or run sync mode to auto-join)"
            )
    else:
        lookup = int(target) if re.fullmatch(r"-?[0-9]+", target.strip()) else target.strip()
        entity = await client.get_entity(lookup)

    state["telegram_peer_id"] = int(entity.id)
    state["telegram_target_hash"] = target_hash
    return entity


def _build_forum_topics_request(entity, *, offset_date=None, offset_id: int = 0, offset_topic: int = 0, limit: int = 100):
    req_cls = getattr(functions.messages, "GetForumTopicsRequest", None) or getattr(
        functions.channels, "GetForumTopicsRequest", None
    )
    if req_cls is None:
        raise RuntimeError("Installed Telethon version does not support GetForumTopicsRequest")
    params = inspect.signature(req_cls.__init__).parameters
    target_kw = "peer" if "peer" in params else "channel"
    return req_cls(
        **{
            target_kw: entity,
            "offset_date": offset_date,
            "offset_id": offset_id,
            "offset_topic": offset_topic,
            "limit": limit,
        }
    )


async def fetch_telegram_topics(client: TelegramClient, entity) -> tuple[bool, dict[str, dict]]:
    """Automatically load all forum topics in the destination Telegram group."""
    is_forum = bool(getattr(entity, "forum", False))
    if not is_forum:
        return False, {"main": {"name": getattr(entity, "title", None) or "Main Chat"}}

    topics: dict[str, dict] = {}
    offset_date = None
    offset_id = 0
    offset_topic = 0

    for _page in range(20):
        req = _build_forum_topics_request(
            entity,
            offset_date=offset_date,
            offset_id=offset_id,
            offset_topic=offset_topic,
            limit=100,
        )
        result = await client(req)
        raw_topics = getattr(result, "topics", None) or []
        if not raw_topics:
            break

        msg_dates = {
            getattr(m, "id", None): getattr(m, "date", None)
            for m in (getattr(result, "messages", None) or [])
        }
        added = 0
        last_valid = None
        for item in raw_topics:
            if not hasattr(item, "title") or not hasattr(item, "id"):
                continue
            tid = str(item.id)
            if tid not in topics:
                topics[tid] = {"name": item.title}
                added += 1
            last_valid = item

        if len(raw_topics) < 100 or added == 0 or last_valid is None:
            break

        offset_topic = int(last_valid.id)
        offset_id = int(getattr(last_valid, "top_message", 0) or 0)
        offset_date = msg_dates.get(offset_id)

    topics.setdefault("1", {"name": "General"})
    return True, topics


async def create_telegram_topic(client: TelegramClient, entity, title: str) -> str:
    req_cls = getattr(functions.messages, "CreateForumTopicRequest", None) or getattr(
        functions.channels, "CreateForumTopicRequest", None
    )
    if req_cls is None:
        raise RuntimeError("Installed Telethon version does not support CreateForumTopicRequest")
    params = inspect.signature(req_cls.__init__).parameters
    target_kw = "peer" if "peer" in params else "channel"
    updates = await client(req_cls(**{target_kw: entity, "title": title[:128]}))
    for upd in getattr(updates, "updates", None) or []:
        msg = getattr(upd, "message", None)
        if msg is not None and getattr(msg, "id", None):
            return str(msg.id)
    raise RuntimeError("Created Telegram forum topic, but could not determine its topic ID")


def list_channels(token: str, guild_id: str, *, include_ids: set[str] | None = None) -> list[dict]:
    """List standard text/announcement channels, active threads, and any explicitly mapped IDs."""
    guild_channels = discord_request(token, f"/guilds/{guild_id}/channels")
    by_id: dict[str, dict] = {}
    for ch in guild_channels:
        if ch.get("type") in (0, 5):
            by_id[str(ch["id"])] = ch

    try:
        active_threads = discord_request(token, f"/guilds/{guild_id}/threads/active")
        threads = active_threads.get("threads", []) if isinstance(active_threads, dict) else []
        for thread in threads:
            if thread.get("type") in (10, 11, 12):
                by_id.setdefault(str(thread["id"]), thread)
    except requests.HTTPError as exc:
        if exc.response is None or exc.response.status_code not in (403, 404):
            raise

    for cid in (include_ids or ()):
        by_id.setdefault(str(cid), {"id": str(cid), "name": ""})

    return sorted(by_id.values(), key=lambda ch: (ch.get("name", "").lower(), str(ch.get("id", ""))))


def discord_media_url(url: str) -> dict | None:
    """Only genuine attachment URLs on Discord's two media hosts qualify."""
    try:
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.hostname not in {"cdn.discordapp.com", "media.discordapp.net"}
            or parts.username
            or parts.password
            or parts.port not in (None, 443)
        ):
            return None
    except ValueError:
        return None
    if not re.fullmatch(r"/(?:ephemeral-attachments|attachments)/[0-9]+/[0-9]+/[^/]+", parts.path):
        return None
    filename = Path(unquote(parts.path.rsplit("/", 1)[-1])).name
    lowered = filename.casefold()
    if lowered.endswith(IMAGE_EXTENSIONS):
        kind = "photo"
    elif lowered.endswith(VIDEO_EXTENSIONS):
        kind = "video"
    else:
        return None
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return {"url": parts._replace(fragment="").geturl(), "filename": filename, "content_type": mime, "_kind": kind}


def media_attachments(message: dict) -> list[dict]:
    """Uploads plus direct Discord-hosted media URLs; ordinary links are ignored."""
    found: list[dict] = []
    seen: set[str] = set()

    def add(item: dict):
        url = item.get("url", "")
        parts = urlsplit(url)
        key = parts.path if parts.hostname in {"cdn.discordapp.com", "media.discordapp.net"} else (url or item.get("filename", ""))
        if key and key in seen:
            return
        if key:
            seen.add(key)
        found.append(item)

    for item in message.get("attachments", []):
        name = (item.get("filename") or "").lower()
        mime = (item.get("content_type") or "").lower()
        if mime.startswith("image/") or name.endswith(IMAGE_EXTENSIONS):
            add({**item, "_kind": "photo"})
        elif mime.startswith("video/") or name.endswith(VIDEO_EXTENSIONS):
            add({**item, "_kind": "video"})

    urls = re.findall(
        r"https://(?:cdn\.discordapp\.com|media\.discordapp\.net)/(?:ephemeral-attachments|attachments)/[^\s<>\"']+",
        message.get("content") or "",
        re.I,
    )
    for embed in message.get("embeds", []):
        urls.append(embed.get("url") or "")
        for field in ("image", "video"):
            urls.append((embed.get(field) or {}).get("url") or "")
    for url in urls:
        item = discord_media_url(url.rstrip(")]},.;"))
        if item is not None:
            add(item)
    return found


def get_new_messages(token: str, channel_id: str, last_message_id: str) -> list[dict]:
    messages: list[dict] = []
    before = None
    for _page_number in range(100):
        params = {"limit": 100}
        if before:
            params["before"] = before
        page = discord_request(token, f"/channels/{channel_id}/messages", params)
        if not page:
            break
        stopped = False
        for msg in page:
            if int(msg["id"]) < int(last_message_id):
                stopped = True
                break
            messages.append(msg)
        if stopped or len(page) < 100:
            break
        before = page[-1]["id"]
    else:
        raise RuntimeError(f"Channel {channel_id} exceeded 10,000 messages between runs; cursor unchanged")
    return list(reversed(messages))


def download_media_to_file(item: dict, dest_dir: Path) -> Path:
    """Stream Discord media directly to disk (up to 2,000 MiB) without buffering in RAM."""
    expected_size = int(item.get("size") or 0)
    if expected_size > MAX_BYTES:
        raise MediaTooLarge("Media exceeds the 2,000 MiB Telegram upload limit")

    raw_name = Path(item.get("filename") or "discord-upload").name
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name).strip("_") or "discord-upload"
    target_path = dest_dir / safe_name

    try:
        with SESSION.get(item["url"], timeout=180, stream=True, allow_redirects=False) as response:
            if response.status_code == 429:
                cooldown.stop_for_rate_limit("Discord media", cooldown.discord_retry_after(response))
            if 300 <= response.status_code < 400:
                raise RuntimeError("Discord media redirected unexpectedly; no file or link was forwarded")
            response.raise_for_status()
            total = 0
            with target_path.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=512 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise MediaTooLarge("Media exceeds the 2,000 MiB Telegram upload limit")
                    handle.write(chunk)
    except requests.RequestException:
        target_path.unlink(missing_ok=True)
        # Signed CDN URLs must never leak through public workflow error logs.
        raise RuntimeError("Discord media download failed; a copied media URL may have expired") from None
    except Exception:
        target_path.unlink(missing_ok=True)
        raise

    return target_path


async def _telethon_send_with_flood_retry(client: TelegramClient, entity, file_path: Path, *, reply_to: int | None, supports_streaming: bool, force_document: bool, caption: str = ""):
    for attempt in range(4):
        try:
            await client.send_file(
                entity,
                file=str(file_path),
                reply_to=reply_to,
                supports_streaming=supports_streaming,
                force_document=force_document,
                caption=caption,
                parse_mode=None,
            )
            return
        except tg_errors.FloodWaitError as exc:
            wait = int(getattr(exc, "seconds", 5) or 5)
            if wait > 180 or attempt == 3:
                cooldown.stop_for_rate_limit("Telegram", wait)
            await asyncio.sleep(wait + 1)


async def _upload_prepared_file_to_topic(
    client: TelegramClient,
    entity,
    topic_id: str,
    file_path: Path,
    *,
    kind: str,
    is_forum: bool = True,
    caption: str = "",
):
    size = file_path.stat().st_size
    name_lower = file_path.name.lower()
    # In Telegram forums, built-in General topic (id=1) uses reply_to=None; custom topics use reply_to=int(topic_id).
    reply_to = int(topic_id) if (is_forum and topic_id not in {"main", "1"}) else None
    is_streamable_mp4 = kind == "video" and name_lower.endswith((".mp4", ".m4v"))
    prefer_inline = (kind == "photo" and size <= 10 * 1024 * 1024) or is_streamable_mp4

    modes = [False, True] if prefer_inline else [True]
    for pos, force_doc in enumerate(modes):
        try:
            await _telethon_send_with_flood_retry(
                client,
                entity,
                file_path,
                reply_to=reply_to,
                supports_streaming=(is_streamable_mp4 and not force_doc),
                force_document=force_doc,
                caption=caption,
            )
            delivery = "document" if force_doc else kind
            print(f"  Sent {kind} ({size} bytes) as {delivery}")
            return
        except tg_errors.RPCError as exc:
            if pos < len(modes) - 1 and (isinstance(exc, tg_errors.BadRequestError) or getattr(exc, "code", 0) == 400):
                print("  Inline preview rejected by Telegram; retrying as original file")
                continue
            raise


async def send_media(client: TelegramClient, entity, topic_id: str, item: dict, *, is_forum: bool = True):
    """Upload the actual media file from your Telegram account; never substitute links."""
    if int(item.get("size") or 0) > MAX_BYTES:
        raise MediaTooLarge("Media exceeds the 2,000 MiB Telegram upload limit")

    tmp_dir = Path(tempfile.mkdtemp(prefix="discord-tg-"))
    try:
        file_path = download_media_to_file(item, tmp_dir)
        await _upload_prepared_file_to_topic(
            client,
            entity,
            topic_id,
            file_path,
            kind=item.get("_kind", "media"),
            is_forum=is_forum,
            caption=item.get("_caption", ""),
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def send_media_multi(
    client: TelegramClient,
    entity,
    topic_ids: list[str],
    item: dict,
    *,
    is_forum: bool = True,
    start_target_index: int = 0,
    on_target_sent=None,
):
    """Download once and deliver to multiple Telegram topics with per-topic checkpointing."""
    if int(item.get("size") or 0) > MAX_BYTES:
        raise MediaTooLarge("Media exceeds the 2,000 MiB Telegram upload limit")

    tmp_dir = Path(tempfile.mkdtemp(prefix="discord-tg-"))
    try:
        file_path = download_media_to_file(item, tmp_dir)
        kind = item.get("_kind", "media")
        for idx in range(start_target_index, len(topic_ids)):
            await _upload_prepared_file_to_topic(
                client,
                entity,
                topic_ids[idx],
                file_path,
                kind=kind,
                is_forum=is_forum,
                caption=item.get("_caption", ""),
            )
            if on_target_sent is not None:
                on_target_sent(idx + 1)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def check_routes(
    discord_token: str,
    guild_id: str,
    topics: dict,
    overrides: dict,
    *,
    primary_channel_id: str = DEFAULT_PRIMARY_CHANNEL_ID,
    is_forum: bool = True,
):
    """Read-only check: verify Discord channel visibility and topic matches without sending or saving state."""
    channels = list_channels(discord_token, guild_id, include_ids=set(overrides.keys()))
    if not channels:
        raise RuntimeError("No Discord channels found; check DISCORD_BOT_TOKEN and ensure the bot is invited to server " + guild_id)

    matched = readable = empty = total_targets = 0
    unresolved_overrides = 0
    primary_seen = primary_matched = False

    for ch in channels:
        cid = str(ch["id"])
        is_primary = cid == str(primary_channel_id)
        if is_primary:
            primary_seen = True
        targets, reason = resolve_channel_routes(
            ch,
            topics,
            overrides,
            primary_channel_id=primary_channel_id,
            is_forum=is_forum,
        )
        if not targets:
            if cid in overrides:
                unresolved_overrides += 1
                print(f"::warning::{channel_label(ch)} explicit mapping failed: {reason}")
            continue
        matched += 1
        total_targets += len(targets)
        if is_primary:
            primary_matched = True
        try:
            page = discord_request(discord_token, f"/channels/{ch['id']}/messages", {"limit": 1})
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in (403, 404):
                continue
            raise
        if page:
            readable += 1
        else:
            empty += 1

    print(
        f"Telegram topics discovered: {len(topics)}. Discord channels/threads: {len(channels)}. "
        f"Matched channels: {matched} ({total_targets} topic deliveries). "
        f"History confirmed: {readable}. Empty: {empty}. Inaccessible: {matched - readable - empty}. "
        f"Primary channel ({primary_channel_id}): {'matched' if primary_matched else ('visible-unmatched' if primary_seen else 'not visible')}."
    )
    if unresolved_overrides:
        raise RuntimeError(f"{unresolved_overrides} explicitly mapped route(s) failed to resolve a destination topic")
    if not matched:
        raise RuntimeError("No Discord channels match the discovered Telegram topics")
    if readable == 0 and empty == 0:
        raise RuntimeError("The Discord bot cannot read any matched channel; grant View Channel, Read Message History, and Message Content Intent")
    print("Read-only check passed. No Telegram uploads or cursor changes were made")


async def process_channel(
    discord_token: str,
    client: TelegramClient,
    entity,
    state: dict,
    ch: dict,
    route: str | list[str] | None,
    cursor: dict | None,
    *,
    is_forum: bool = True,
    author_id: str = "",
) -> int:
    cid = str(ch["id"])
    targets = [route] if isinstance(route, str) else list(route or [])
    if cursor is None:
        latest = discord_request(discord_token, f"/channels/{cid}/messages", {"limit": 1})
        state["channels"][cid] = {
            "last_message_id": latest[0]["id"] if latest else "0",
            "last_attachment_index": len(media_attachments(latest[0])) if latest else 0,
        }
        save_state(state)
        print(f"  Initialized {channel_label(ch)}; old history intentionally skipped")
        return 0

    messages = get_new_messages(discord_token, cid, cursor["last_message_id"])
    skipped_oversized = 0

    for message in messages:
        assets = media_attachments(message)
        # Preserve message text as a literal caption for every attached photo/video.
        # Do not include signed Discord CDN URLs used to locate the media.
        caption = re.sub(
            r"<?https://(?:cdn\.discordapp\.com|media\.discordapp\.net)/(?:ephemeral-attachments|attachments)/[^\s<>]+>?",
            "",
            message.get("content") or "",
            flags=re.I,
        ).strip()
        if caption:
            assets = [{**asset, "_caption": caption} for asset in assets]
        author_matches = not author_id or str((message.get("author") or {}).get("id", "")) == author_id
        is_resume_msg = message["id"] == cursor["last_message_id"]
        start = cursor["last_attachment_index"] if is_resume_msg else 0

        if targets and author_matches:
            for index in range(start, len(assets)):
                start_target = cursor.get("last_target_index", 0) if (is_resume_msg and index == start) else 0
                try:
                    if len(targets) == 1:
                        await send_media(client, entity, targets[0], assets[index], is_forum=is_forum)
                    else:
                        def _checkpoint_target(next_target_idx: int, msg_id: str = message["id"], att_idx: int = index):
                            cursor["last_message_id"] = msg_id
                            cursor["last_attachment_index"] = att_idx
                            cursor["last_target_index"] = next_target_idx
                            save_state(state)

                        await send_media_multi(
                            client,
                            entity,
                            targets,
                            assets[index],
                            is_forum=is_forum,
                            start_target_index=start_target,
                            on_target_sent=_checkpoint_target,
                        )
                except MediaTooLarge:
                    skipped_oversized += 1
                    print("::warning::An oversized media file (>2,000 MiB) was skipped. No replacement link was sent")
                cursor["last_message_id"] = message["id"]
                cursor["last_attachment_index"] = index + 1
                cursor.pop("last_target_index", None)
                save_state(state)
        elif assets and not author_matches and message["id"] != cursor["last_message_id"]:
            print(f"  Skipped {len(assets)} attachment(s) in {channel_label(ch)}; uploaded by another user")

        cursor["last_message_id"] = message["id"]
        cursor["last_attachment_index"] = len(assets)
        cursor.pop("last_target_index", None)
        save_state(state)

    return skipped_oversized


async def process_discord(
    discord_token: str,
    guild_id: str,
    client: TelegramClient,
    entity,
    topics: dict,
    state: dict,
    *,
    overrides: dict | None = None,
    primary_channel_id: str = DEFAULT_PRIMARY_CHANNEL_ID,
    is_forum: bool = True,
    auto_create_topics: bool = False,
    author_id: str = "",
):
    channels = list_channels(discord_token, guild_id, include_ids=set((overrides or {}).keys()))
    print(f"Found {len(channels)} Discord channels/active threads")
    if not channels:
        raise RuntimeError("No Discord text channels found; check the server ID and bot membership")

    routes: dict[str, list[str]] = {}
    for ch in channels:
        cid = str(ch["id"])
        targets, explanation = resolve_channel_routes(
            ch,
            topics,
            overrides or {},
            primary_channel_id=primary_channel_id,
            is_forum=is_forum,
        )
        if (
            not targets
            and is_forum
            and auto_create_topics
            and normalize_name(ch.get("name", ""))
            and not explanation.startswith(("ambiguous", "possible topic", "explicit"))
        ):
            new_tid = await create_telegram_topic(client, entity, ch["name"])
            topics[new_tid] = {"name": ch["name"]}
            targets = [new_tid]
            explanation = "auto-created Telegram topic"

        routes[cid] = targets
        status = f"matched {len(targets)} Telegram destination(s)" if targets else "SKIPPED (no safe topic match)"
        print(f"  {channel_label(ch)} -> {status} [{explanation}]")

    if not any(routes.values()):
        raise RuntimeError("No Discord channels match any topic in the Telegram group")

    processed = 0
    skipped_oversized = 0
    for ch in channels:
        cid = str(ch["id"])
        route_targets = routes[cid]
        if not route_targets:
            # Preserve any existing cursor while a channel/topic is temporarily unmatched.
            continue
        cursor = state["channels"].get(cid)
        try:
            skipped_oversized += (
                await process_channel(
                    discord_token,
                    client,
                    entity,
                    state,
                    ch,
                    route_targets,
                    cursor,
                    is_forum=is_forum,
                    author_id=author_id,
                )
                or 0
            )
            processed += 1
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in (403, 404):
                print(f"  Skipped {channel_label(ch)}: Discord bot cannot access this channel")
                continue
            raise

    if not processed:
        raise RuntimeError("The Discord bot cannot read any matched channel; allow View Channel and Read Message History")
    if skipped_oversized:
        raise RuntimeError(f"Skipped {skipped_oversized} oversized media attachment(s); other media was processed")
    print("All accessible matched Discord channels processed")


async def async_main():
    wait = cooldown.remaining()
    if wait:
        print(f"API cooldown active — skipping all Discord and Telegram requests ({wait}s remaining)")
        return
    try:
        await _async_main()
    except tg_errors.RPCError as exc:
        if isinstance(exc, tg_errors.FloodWaitError) or cooldown.is_telegram_rate_limit(exc):
            cooldown.stop_for_rate_limit("Telegram", getattr(exc, "seconds", 0))
        raise


async def _async_main():
    mode = os.environ.get("ROUTER_MODE", "sync").strip().lower() or "sync"
    check_only = mode == "check"

    required = ("DISCORD_BOT_TOKEN", "TELEGRAM_API_ID", "TELEGRAM_API_HASH", "TELEGRAM_SESSION")
    missing = [name for name in required if not os.environ.get(name, "").strip()]
    if missing:
        raise RuntimeError("Missing GitHub Actions secrets: " + ", ".join(missing))

    raw_api_id = get_secret("TELEGRAM_API_ID")
    if not raw_api_id.isdigit():
        raise RuntimeError("TELEGRAM_API_ID must be a positive integer from https://my.telegram.org")

    discord_token = get_secret("DISCORD_BOT_TOKEN")
    api_id = int(raw_api_id)
    api_hash = get_secret("TELEGRAM_API_HASH")
    session_str = get_secret("TELEGRAM_SESSION")

    guild_id = os.environ.get("DISCORD_GUILD_ID", DEFAULT_DISCORD_GUILD_ID).strip() or DEFAULT_DISCORD_GUILD_ID
    primary_channel_id = (
        os.environ.get("DISCORD_PRIMARY_CHANNEL_ID", DEFAULT_PRIMARY_CHANNEL_ID).strip()
        or DEFAULT_PRIMARY_CHANNEL_ID
    )
    telegram_target = os.environ.get("TELEGRAM_TARGET", DEFAULT_TELEGRAM_TARGET).strip() or DEFAULT_TELEGRAM_TARGET
    if not telegram_target:
        raise RuntimeError("Missing GitHub Actions secret TELEGRAM_TARGET")
    env_author_id = os.environ.get("DISCORD_AUTHOR_ID", "").strip()
    if env_author_id and not env_author_id.isdigit():
        raise RuntimeError("DISCORD_AUTHOR_ID must be a numeric Discord user ID")

    config = load_routing_config()
    if "discord_guild_id" in config and str(config["discord_guild_id"]) != guild_id:
        raise RuntimeError("ROUTER_CONFIG_JSON discord_guild_id does not match DISCORD_GUILD_ID")

    author_id = env_author_id or config.get("discord_author_id", "")
    state = load_state()

    # Verify Discord bot token early before opening Telegram MTProto connection.
    discord_request(discord_token, "/users/@me")

    client = TelegramClient(StringSession(session_str), api_id, api_hash, flood_sleep_threshold=0)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise RuntimeError(
                "TELEGRAM_SESSION is expired or invalid. Run generate_telegram_session.py locally and update the secret"
            )

        entity = await resolve_telegram_group(client, telegram_target, state, allow_join=not check_only)
        is_forum, discovered_topics = await fetch_telegram_topics(client, entity)
        static_routes = load_static_routes()
        numeric_static_ids = {
            spec
            for val in static_routes.values()
            for spec in ([val] if isinstance(val, str) else val)
            if spec.isdigit()
        }
        seeded_static_topics = {tid: {"name": f"Topic {tid}"} for tid in numeric_static_ids}
        topics = {**seeded_static_topics, **discovered_topics, **config["topics"]}
        effective_overrides = {**static_routes, **config["channel_overrides"]}
        print(
            f"Connected to Telegram destination ({'forum with topics' if is_forum else 'standard group'}); "
            f"static routes: {len(static_routes)}, known destinations: {len(topics)}"
        )

        if check_only:
            check_routes(
                discord_token,
                guild_id,
                topics,
                effective_overrides,
                primary_channel_id=primary_channel_id,
                is_forum=is_forum,
            )
            return

        try:
            await process_discord(
                discord_token,
                guild_id,
                client,
                entity,
                topics,
                state,
                overrides=effective_overrides,
                primary_channel_id=primary_channel_id,
                is_forum=is_forum,
                auto_create_topics=config["auto_create_topics"],
                author_id=author_id,
            )
        finally:
            save_state(state)
    finally:
        await client.disconnect()


def main():
    asyncio.run(async_main())


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
