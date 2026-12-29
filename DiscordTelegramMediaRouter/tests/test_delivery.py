import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import requests
from telethon import errors as tg_errors, types

import media_router as router


class FakeBadPhotoError(tg_errors.BadRequestError):
    def __init__(self):
        super().__init__(None, "PHOTO_INVALID_DIMENSIONS")


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        self.state_patch = patch.object(router, "STATE_FILE", self.tmp_path / "router_state.enc")
        self.state_patch.start()
        self.addCleanup(self.state_patch.stop)
        self.env_patch = patch.dict(
            os.environ,
            {
                "TELEGRAM_SESSION": "test-session-secret",
                "TELEGRAM_API_HASH": "test-api-hash",
            },
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.state = router.default_state()

    def test_pagination_returns_every_message_in_order_and_cursor_for_resume(self):
        first = [{"id": str(n)} for n in range(250, 150, -1)]
        second = [{"id": str(n)} for n in range(150, 99, -1)]
        with patch.object(router, "discord_request", side_effect=[first, second]) as api:
            messages = router.get_new_messages("token", "channel", "100")
        self.assertEqual([int(m["id"]) for m in messages], list(range(100, 251)))
        self.assertEqual(api.call_args_list[1].args[2]["before"], "151")

    async def test_partial_attachment_failure_retries_only_unsent_attachment(self):
        self.state["channels"]["10"] = cursor = {"last_message_id": "100", "last_attachment_index": 0}
        ch = {"id": "10", "name": "WTJ"}
        message = {
            "id": "101",
            "attachments": [
                {"filename": "photo.png", "url": "https://cdn.discordapp.com/attachments/1/2/photo.png"},
                {"filename": "video.mp4", "url": "https://cdn.discordapp.com/attachments/1/2/video.mp4"},
            ],
        }
        client = MagicMock()
        entity = SimpleNamespace(id=777, forum=True)

        with patch.object(router, "get_new_messages", return_value=[message]), \
             patch.object(router, "send_media", new=AsyncMock(side_effect=[None, RuntimeError("upload failed")])):
            with self.assertRaisesRegex(RuntimeError, "upload failed"):
                await router.process_channel("d", client, entity, self.state, ch, "20", cursor)

        self.assertEqual(router.load_state()["channels"]["10"], {"last_message_id": "101", "last_attachment_index": 1})

        send_mock = AsyncMock()
        with patch.object(router, "get_new_messages", return_value=[message]), \
             patch.object(router, "send_media", new=send_mock):
            await router.process_channel("d", client, entity, self.state, ch, "20", cursor)

        self.assertEqual(send_mock.call_count, 1)
        self.assertEqual(send_mock.call_args.args[3]["filename"], "video.mp4")
        self.assertEqual(cursor["last_attachment_index"], 2)

    async def test_multi_topic_delivery_downloads_once_and_resumes_only_unsent_topic(self):
        cursor = {"last_message_id": "100", "last_attachment_index": 0}
        self.state["channels"]["1280004592729325568"] = cursor
        ch = {"id": "1280004592729325568", "name": "media-archive-channel"}
        message = {
            "id": "101",
            "content": "December 25 — **photo** 🎄",
            "attachments": [{"filename": "photo.jpg", "url": "https://cdn.discordapp.com/attachments/1/2/photo.jpg"}],
        }

        def fake_download(item, dest_dir):
            p = dest_dir / item["filename"]
            p.write_bytes(b"img-bytes")
            return p

        client = MagicMock()
        # First topic ("61") succeeds, second topic ("777") fails transiently.
        client.send_file = AsyncMock(side_effect=[None, RuntimeError("temporary failure")])
        with patch.object(router, "get_new_messages", return_value=[message]), \
             patch.object(router, "download_media_to_file", side_effect=fake_download) as dl_mock:
            with self.assertRaisesRegex(RuntimeError, "temporary failure"):
                await router.process_channel("d", client, SimpleNamespace(id=1), self.state, ch, ["61", "777"], cursor)

        self.assertEqual(dl_mock.call_count, 1)
        self.assertEqual(
            router.load_state()["channels"]["1280004592729325568"],
            {"last_message_id": "101", "last_attachment_index": 0, "last_target_index": 1},
        )

        # Resume sends ONLY to the second topic ("777") without re-sending to "61".
        client2 = MagicMock()
        client2.send_file = AsyncMock()
        with patch.object(router, "get_new_messages", return_value=[message]), \
             patch.object(router, "download_media_to_file", side_effect=fake_download):
            await router.process_channel("d", client2, SimpleNamespace(id=1), self.state, ch, ["61", "777"], cursor)

        self.assertEqual(client2.send_file.await_count, 1)
        self.assertEqual(client2.send_file.await_args.kwargs["reply_to"], 777)
        self.assertEqual(client.send_file.await_args_list[0].kwargs["caption"], "December 25 — **photo** 🎄")
        self.assertEqual(client2.send_file.await_args.kwargs["caption"], "December 25 — **photo** 🎄")
        self.assertIsNone(client2.send_file.await_args.kwargs["parse_mode"])
        self.assertEqual(
            router.load_state()["channels"]["1280004592729325568"],
            {"last_message_id": "101", "last_attachment_index": 1},
        )

    async def test_first_channel_run_skips_history(self):
        latest = {"id": "100", "attachments": [{"filename": "old.png"}]}
        send_mock = AsyncMock()
        with patch.object(router, "discord_request", return_value=[latest]), \
             patch.object(router, "send_media", new=send_mock):
            await router.process_channel("d", MagicMock(), SimpleNamespace(), self.state, {"id": "10", "name": "WTJ"}, "20", None)
        send_mock.assert_not_called()
        self.assertEqual(self.state["channels"]["10"], {"last_message_id": "100", "last_attachment_index": 1})

    async def test_author_filter_forwards_only_matching_discord_user(self):
        cursor = {"last_message_id": "100", "last_attachment_index": 0}
        self.state["channels"]["10"] = cursor
        messages = [
            {"id": "101", "author": {"id": "999"}, "attachments": [{"filename": "other.png", "url": "u1"}]},
            {"id": "102", "author": {"id": "42"}, "attachments": [{"filename": "mine.png", "url": "u2"}]},
        ]
        send_mock = AsyncMock()
        with patch.object(router, "get_new_messages", return_value=messages), \
             patch.object(router, "send_media", new=send_mock):
            await router.process_channel("d", MagicMock(), SimpleNamespace(), self.state, {"id": "10", "name": "WTJ"}, "20", cursor, author_id="42")
        self.assertEqual(send_mock.call_count, 1)
        self.assertEqual(send_mock.call_args.args[3]["filename"], "mine.png")
        self.assertEqual(cursor["last_message_id"], "102")

    async def test_unmatched_channel_keeps_cursor_while_primary_and_matched_process(self):
        topics = {"1": {"name": "General"}, "20": {"name": "WTJ"}}
        self.state["channels"]["11"] = {"last_message_id": "100", "last_attachment_index": 1}
        channels = [
            {"id": router.DEFAULT_PRIMARY_CHANNEL_ID, "name": "lobby"},
            {"id": "10", "name": "WTJ"},
            {"id": "11", "name": "unmatched"},
        ]
        proc_mock = AsyncMock(return_value=0)
        with patch.object(router, "list_channels", return_value=channels), \
             patch.object(router, "process_channel", new=proc_mock):
            await router.process_discord("d", "guild", MagicMock(), SimpleNamespace(), topics, self.state)
        self.assertEqual(proc_mock.call_count, 2)
        self.assertEqual(self.state["channels"]["11"]["last_message_id"], "100")

    async def test_resolve_telegram_group_uses_invite_and_caches_peer_id(self):
        fake_chat = SimpleNamespace(id=123456789, title="Topics Group", forum=True)
        already = types.ChatInviteAlready.__new__(types.ChatInviteAlready)
        already.chat = fake_chat

        client = AsyncMock()
        client.return_value = already
        entity = await router.resolve_telegram_group(client, "https://t.me/+ExampleTestInvite123", self.state, allow_join=True)
        self.assertIs(entity, fake_chat)
        self.assertEqual(self.state["telegram_peer_id"], 123456789)

        # Subsequent call uses cached PeerChannel via get_entity instead of CheckChatInviteRequest.
        client2 = AsyncMock()
        client2.get_entity = AsyncMock(return_value=fake_chat)
        entity2 = await router.resolve_telegram_group(client2, "https://t.me/+ExampleTestInvite123", self.state, allow_join=False)
        self.assertIs(entity2, fake_chat)
        client2.get_entity.assert_awaited_once()
        client2.assert_not_awaited()

    async def test_fetch_telegram_topics_discovers_all_forum_topics(self):
        entity = SimpleNamespace(id=123, forum=True)
        topic_wtj = SimpleNamespace(id=20, title="WTJ", top_message=200)
        topic_sports = SimpleNamespace(id=30, title="Sports", top_message=300)
        client = AsyncMock(return_value=SimpleNamespace(topics=[topic_wtj, topic_sports], messages=[]))

        is_forum, topics = await router.fetch_telegram_topics(client, entity)
        self.assertTrue(is_forum)
        self.assertEqual(topics["20"]["name"], "WTJ")
        self.assertEqual(topics["30"]["name"], "Sports")
        self.assertEqual(topics["1"]["name"], "General")

    async def test_send_media_routes_custom_topics_and_general_and_falls_back_to_document(self):
        def fake_download(item, dest_dir):
            p = dest_dir / item["filename"]
            p.write_bytes(b"media-bytes")
            return p

        client = MagicMock()
        client.send_file = AsyncMock(side_effect=[FakeBadPhotoError(), None])
        with patch.object(router, "download_media_to_file", side_effect=fake_download):
            await router.send_media(
                client,
                SimpleNamespace(id=1),
                "20",
                {"filename": "photo.heic", "_kind": "photo", "_caption": "Photo date"},
                is_forum=True,
            )
        self.assertEqual(client.send_file.await_count, 2)
        self.assertEqual(client.send_file.await_args_list[0].kwargs["reply_to"], 20)
        self.assertFalse(client.send_file.await_args_list[0].kwargs["force_document"])
        self.assertTrue(client.send_file.await_args_list[1].kwargs["force_document"])
        self.assertTrue(all(call.kwargs["caption"] == "Photo date" for call in client.send_file.await_args_list))

        # Built-in General topic ("1") uses reply_to=None.
        client_gen = MagicMock()
        client_gen.send_file = AsyncMock()
        with patch.object(router, "download_media_to_file", side_effect=fake_download):
            await router.send_media(
                client_gen,
                SimpleNamespace(id=1),
                "1",
                {"filename": "clip.mp4", "_kind": "video", "_caption": "Video date"},
                is_forum=True,
            )
        self.assertIsNone(client_gen.send_file.await_args.kwargs["reply_to"])
        self.assertTrue(client_gen.send_file.await_args.kwargs["supports_streaming"])
        self.assertEqual(client_gen.send_file.await_args.kwargs["caption"], "Video date")

    async def test_oversized_media_never_sends_replacement_link_and_allows_next_file(self):
        client = MagicMock()
        client.send_file = AsyncMock()
        with patch.object(router, "download_media_to_file") as dl:
            with self.assertRaises(router.MediaTooLarge):
                await router.send_media(client, SimpleNamespace(), "20", {"filename": "big.mp4", "size": router.MAX_BYTES + 1})
        dl.assert_not_called()
        client.send_file.assert_not_awaited()

        cursor = {"last_message_id": "100", "last_attachment_index": 0}
        self.state["channels"]["10"] = cursor
        msg = {"id": "101", "attachments": [{"filename": "big.mp4"}, {"filename": "ok.png"}]}
        send_mock = AsyncMock(side_effect=[router.MediaTooLarge(), None])
        with patch.object(router, "get_new_messages", return_value=[msg]), \
             patch.object(router, "send_media", new=send_mock):
            skipped = await router.process_channel("d", client, SimpleNamespace(), self.state, {"id": "10", "name": "WTJ"}, "20", cursor)
        self.assertEqual(skipped, 1)
        self.assertEqual(send_mock.await_count, 2)
        self.assertEqual(cursor, {"last_message_id": "101", "last_attachment_index": 2})

    def test_state_is_encrypted_and_wrong_credentials_cannot_read_or_overwrite(self):
        self.state["channels"]["10"] = {"last_message_id": "555", "last_attachment_index": 1}
        router.save_state(self.state)
        encrypted = router.STATE_FILE.read_bytes()
        self.assertNotIn(b"555", encrypted)
        self.assertEqual(router.load_state(), self.state)

        with patch.dict(os.environ, {"TELEGRAM_SESSION": "other-session"}):
            with self.assertRaisesRegex(RuntimeError, "Cannot decrypt"):
                router.load_state()
            with self.assertRaisesRegex(RuntimeError, "Refusing to overwrite"):
                router.save_state(self.state)
        self.assertEqual(router.STATE_FILE.read_bytes(), encrypted)

    def test_check_routes_verifies_access_without_mutating_state(self):
        topics = {"1": {"name": "General"}, "20": {"name": "WTJ"}}
        channels = [{"id": router.DEFAULT_PRIMARY_CHANNEL_ID, "name": "general"}, {"id": "10", "name": "WTJ"}]
        with patch.object(router, "list_channels", return_value=channels), \
             patch.object(router, "discord_request", return_value=[{"id": "1"}]):
            router.check_routes("d", "987533334894772284", topics, {})
        self.assertFalse(router.STATE_FILE.exists())

    async def test_missing_secrets_lists_all_required_names(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "DISCORD_BOT_TOKEN.*TELEGRAM_API_ID.*TELEGRAM_API_HASH.*TELEGRAM_SESSION"):
                await router.async_main()


if __name__ == "__main__":
    unittest.main()
