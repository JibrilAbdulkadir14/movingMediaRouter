import unittest

from media_router import DEFAULT_PRIMARY_CHANNEL_ID, match_topic, media_attachments, resolve_channel_route


class RoutingTests(unittest.TestCase):
    topics = {
        "1": {"name": "General"},
        "100": {"name": "WTJ"},
        "200": {"name": "Sports"},
        "300": {"name": "News"},
    }

    def test_exact(self):
        self.assertEqual(match_topic("wtj", self.topics)[0], "100")

    def test_platform_ignoring(self):
        self.assertEqual(match_topic("WTJ Discord", self.topics)[0], "100")
        self.assertEqual(match_topic("Sports Videos", self.topics)[0], "200")
        self.assertEqual(match_topic("NEWS-Telegram", self.topics)[0], "300")

    def test_no_unsafe_guesses(self):
        self.assertIsNone(match_topic("finance", self.topics)[0])
        self.assertIsNone(match_topic("WTJ", {"100": {"name": "WTJ Photos"}, "101": {"name": "WTJ Videos"}})[0])

    def test_empty_or_emoji_only_names_are_not_a_match(self):
        self.assertIsNone(match_topic("✨", {"100": {"name": "🎉"}})[0])
        self.assertIsNone(match_topic("", self.topics)[0])

    def test_primary_channel_routes_to_general_even_when_renamed(self):
        route, reason = resolve_channel_route(
            {"id": DEFAULT_PRIMARY_CHANNEL_ID, "name": "main-lobby"},
            self.topics,
            {},
        )
        self.assertEqual(route, "1")
        self.assertIn("General", reason)

        # If primary channel explicitly matches a specific topic name, that exact match wins.
        route_named, _ = resolve_channel_route(
            {"id": DEFAULT_PRIMARY_CHANNEL_ID, "name": "WTJ"},
            self.topics,
            {},
        )
        self.assertEqual(route_named, "100")

    def test_non_forum_group_routes_to_main_chat(self):
        route, _ = resolve_channel_route(
            {"id": "555", "name": "any-channel"},
            {"main": {"name": "Destination Group"}},
            {},
            is_forum=False,
        )
        self.assertEqual(route, "main")

    def test_media(self):
        message = {
            "attachments": [
                {"filename": "a.png", "content_type": "image/png"},
                {"filename": "b.mp4", "content_type": "video/mp4"},
                {"filename": "c.txt", "content_type": "text/plain"},
            ]
        }
        self.assertEqual([a["_kind"] for a in media_attachments(message)], ["photo", "video"])


if __name__ == "__main__":
    unittest.main()
