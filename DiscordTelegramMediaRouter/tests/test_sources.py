import json
import os
import unittest
from unittest.mock import patch

import media_router as router
from media_router import (
    discord_media_url,
    list_channels,
    load_routing_config,
    load_static_routes,
    media_attachments,
    parse_telegram_invite_hash,
    resolve_channel_route,
    resolve_channel_routes,
)


class SourceTests(unittest.TestCase):
    photo = "https://cdn.discordapp.com/attachments/123/456/photo.JPG?ex=abc&is=def&hm=signature"
    video = "https://media.discordapp.net/attachments/123/789/clip.mp4?width=960"

    def test_direct_discord_photo_and_video_urls_are_media(self):
        message = {"content": f"<{self.photo}>\n[clip]({self.video})"}
        items = media_attachments(message)
        self.assertEqual([i["_kind"] for i in items], ["photo", "video"])
        self.assertEqual(items[0]["url"], self.photo)
        self.assertEqual(items[1]["filename"], "clip.mp4")

    def test_ordinary_links_and_website_previews_are_ignored(self):
        message = {
            "content": "https://example.com/photo.jpg https://discord.com/channels/1/2/3 https://youtu.be/example",
            "embeds": [
                {
                    "url": "https://example.com",
                    "thumbnail": {"url": self.photo},
                    "image": {"url": "https://media.discordapp.net/external/proxy/photo.jpg"},
                }
            ],
        }
        self.assertEqual(media_attachments(message), [])

    def test_discord_media_in_an_image_embed_is_included(self):
        self.assertEqual(media_attachments({"embeds": [{"image": {"url": self.photo}}]})[0]["_kind"], "photo")

    def test_attachment_link_and_embed_of_same_file_are_not_duplicated(self):
        items = media_attachments(
            {
                "attachments": [{"filename": "photo.JPG", "url": self.photo}],
                "content": self.photo,
                "embeds": [{"image": {"url": self.photo.replace("cdn.discordapp.com", "media.discordapp.net")}}],
            }
        )
        self.assertEqual(len(items), 1)

    def test_non_media_and_lookalike_discord_hosts_are_rejected(self):
        for url in (
            "https://cdn.discordapp.com.evil.test/attachments/123/456/a.png",
            "https://cdn.discordapp.com@evil.test/attachments/123/456/a.png",
            "http://cdn.discordapp.com/attachments/123/456/a.png",
            "https://cdn.discordapp.com/attachments/123/456/a.txt",
            "https://media.discordapp.net/external/proxy/a.png",
            "https://cdn.discordapp.com:999/attachments/123/456/a.png",
        ):
            with self.subTest(url=url):
                self.assertIsNone(discord_media_url(url))

    def test_parse_telegram_invite_hash(self):
        self.assertEqual(parse_telegram_invite_hash("https://t.me/+ExampleTestInvite123"), "ExampleTestInvite123")
        self.assertEqual(parse_telegram_invite_hash("https://t.me/joinchat/ExampleTestInvite123/"), "ExampleTestInvite123")
        self.assertIsNone(parse_telegram_invite_hash("-1001234567890"))
        self.assertIsNone(parse_telegram_invite_hash("@public_group"))

    def test_list_channels_includes_text_announcement_and_active_topic_threads(self):
        guild_channels = [
            {"id": "987533336094339074", "name": "general", "type": 0},
            {"id": "2", "name": "Voice", "type": 2},
            {"id": "3", "name": "News", "type": 5},
        ]
        active_threads = {
            "threads": [
                {"id": "4", "name": "WTJ", "type": 11},
                {"id": "5", "name": "Sports", "type": 12},
            ]
        }
        with patch.object(router, "discord_request", side_effect=[guild_channels, active_threads]):
            channels = list_channels("tok", "987533334894772284")
        self.assertEqual([c["id"] for c in channels], ["987533336094339074", "3", "5", "4"])

    def test_explicit_id_override_beats_a_different_channel_name(self):
        topics = {"20": {"name": "Archive"}, "30": {"name": "News"}}
        self.assertEqual(resolve_channel_route({"id": "123", "name": "News"}, topics, {"123": "20"})[0], "20")
        self.assertEqual(resolve_channel_route({"id": "123", "name": "Renamed"}, topics, {"123": "20"})[0], "20")

    def test_missing_explicit_target_never_falls_back_to_another_topic(self):
        self.assertIsNone(resolve_channel_route({"id": "123", "name": "News"}, {"30": {"name": "News"}}, {"123": "20"})[0])

    def test_ordinary_names_still_match_when_no_override_exists(self):
        self.assertEqual(
            resolve_channel_route({"id": "123", "name": "Highlights"}, {"20": {"name": "Highlights 🎬"}, "30": {"name": "Tech Highlights"}}, {})[0],
            "20",
        )

    def test_static_routes_inventory(self):
        routes = load_static_routes()
        self.assertEqual(len(routes), 82)
        flat_specs = {
            spec
            for val in routes.values()
            for spec in ([val] if isinstance(val, str) else val)
        }
        self.assertEqual(len(flat_specs), 79)
        self.assertEqual(routes["987533336094339074"], "1")
        self.assertEqual(routes["1089127074788290670"], "61")
        self.assertEqual(routes["1280004592729325568"], "61")

        overrides = {**routes, "1280004592729325568": ["61", "name:Archive Highlights"]}
        topics = {"61": {"name": "Clips"}, "777": {"name": "Archive Highlights"}}
        targets, reason = resolve_channel_routes(
            {"id": "1280004592729325568", "name": "clips-archive-highlights"},
            topics,
            overrides,
        )
        self.assertEqual(targets, ["61", "777"])
        self.assertIn("2 topics", reason)

    def test_private_config_validation(self):
        config = {
            "topics": {"20": {"name": "Archive"}},
            "channel_overrides": {"123": "20"},
            "auto_create_topics": False,
            "discord_author_id": "111222333",
        }
        with patch.dict(os.environ, {"ROUTER_CONFIG_JSON": json.dumps(config)}):
            self.assertEqual(load_routing_config(), config)
        for invalid in (
            "not-json",
            "[]",
            '{"topics":[]}',
            '{"topics":{"20":{"name":""}}}',
            '{"channel_overrides":{"123":20}}',
            '{"discord_author_id":"not-numeric"}',
        ):
            with self.subTest(config=invalid), patch.dict(os.environ, {"ROUTER_CONFIG_JSON": invalid}):
                with self.assertRaises(RuntimeError):
                    load_routing_config()


if __name__ == "__main__":
    unittest.main()
