import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import router_cooldown as cooldown


class CooldownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / 'router_cooldown.json'
        self.addCleanup(patch.stopall)
        patch.object(cooldown, 'COOLDOWN_FILE', self.file).start()
        self.clock = patch.object(cooldown.time, 'time', return_value=1000).start()

    def test_no_state_allows_run(self):
        self.assertEqual(cooldown.remaining(), 0)

    def test_terminal_rate_limit_persists_and_expires(self):
        with self.assertRaises(cooldown.RateLimited):
            cooldown.stop_for_rate_limit('Discord', 2)
        self.assertEqual(cooldown.remaining(), 86401)
        self.clock.return_value += 86401
        self.assertEqual(cooldown.remaining(), 0)

    def test_longer_wait_is_not_cut_short(self):
        with self.assertRaises(cooldown.RateLimited):
            cooldown.stop_for_rate_limit('Telegram', 172800)
        with self.assertRaises(cooldown.RateLimited):
            cooldown.stop_for_rate_limit('Discord', 1)
        self.assertEqual(cooldown.remaining(), 172801)
        self.assertEqual(set(json.loads(self.file.read_text())), {'until'})

    def test_bad_state_fails_closed(self):
        self.file.write_text('{"until": -42}')
        with self.assertRaises(RuntimeError):
            cooldown.remaining()

    def test_retry_after_from_headers_or_body(self):
        response = Mock(headers={'Retry-After': '120'})
        response.json.return_value = {'retry_after': 2.5}
        self.assertEqual(cooldown.discord_retry_after(response), 120)
        response.json.side_effect = ValueError
        self.assertEqual(cooldown.discord_retry_after(response), 120)
        response.headers = {'Retry-After': 'nan'}
        self.assertEqual(cooldown.discord_retry_after(response), 0)

    def test_rate_limit_codes_only(self):
        for code in [420, 429]:
            self.assertTrue(cooldown.is_telegram_rate_limit(Mock(code=code)))
        for code in [400, 401, 403, 500]:
            self.assertFalse(cooldown.is_telegram_rate_limit(Mock(code=code)))


if __name__ == '__main__':
    unittest.main()
