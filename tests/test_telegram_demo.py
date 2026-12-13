import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import telegram_demo


class TelegramDemoTest(unittest.TestCase):
    def test_retries_when_telegram_still_reports_the_old_menu(self):
        new_url = "https://new.app.lhr.life"
        new_menu = telegram_demo.web_menu(new_url)
        old_menu = telegram_demo.web_menu("https://old.app.lhr.life")
        with patch.object(telegram_demo, "telegram", side_effect=[True, old_menu, True, new_menu]) as telegram:
            with patch.object(telegram_demo.time, "sleep"):
                telegram_demo.confirm_menu("test-token", new_url)

        self.assertEqual(telegram.call_args_list, [
            call("test-token", "setChatMenuButton", {"menu_button": new_menu}),
            call("test-token", "getChatMenuButton"),
        ] * 2)

    def test_does_not_start_polling_before_menu_confirmation(self):
        tunnel_log = Mock()
        tunnel_log.read_text.return_value = "https://new.app.lhr.life"
        tunnel = Mock()
        tunnel.poll.return_value = None
        args = SimpleNamespace(localhost_run_ssh=None, menu_only=False)
        with (
            patch.object(telegram_demo, "temporary_port", return_value=8080),
            patch.object(telegram_demo, "start", side_effect=[(tunnel, tunnel_log), (Mock(), None)]) as start,
            patch.object(telegram_demo, "public_session_available", return_value=True),
            patch.object(telegram_demo, "telegram", return_value={"type": "default"}),
            patch.object(telegram_demo, "confirm_menu", side_effect=RuntimeError("menu mismatch")),
        ):
            with self.assertRaisesRegex(RuntimeError, "menu mismatch"):
                telegram_demo.serve_demo(args, "test-token", Path("state.db"), Path("credentials.txt"))

        self.assertEqual([entry.args[1] for entry in start.call_args_list], ["telegram-tunnel", "telegram-server"])
