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

    def test_stale_global_menu_falls_back_to_private_menu(self):
        tunnel_log = Mock()
        tunnel_log.read_text.return_value = "https://new.app.lhr.life"
        tunnel = Mock()
        tunnel.poll.return_value = None
        origin = Mock()
        origin.poll.return_value = 1
        args = SimpleNamespace(localhost_run_ssh=None, menu_only=False)
        with (
            patch.object(telegram_demo, "temporary_port", return_value=8080),
            patch.object(telegram_demo, "start", side_effect=[(tunnel, tunnel_log), (origin, None), (Mock(), Mock())]) as start,
            patch.object(telegram_demo, "public_session_available", return_value=True),
            patch.object(telegram_demo, "telegram", return_value={"type": "default"}),
            patch.object(telegram_demo, "confirm_menu", side_effect=RuntimeError("menu mismatch")),
        ):
            with self.assertRaisesRegex(RuntimeError, "Веб-сервер остановился"):
                telegram_demo.serve_demo(args, "test-token", Path("state.db"), Path("credentials.txt"))

        self.assertEqual([entry.args[1] for entry in start.call_args_list], [
            "telegram-tunnel", "telegram-server", "telegram-bot",
        ])
        env = start.call_args.args[4]
        self.assertEqual(env["MINI_APP_URL"], "https://new.app.lhr.life/")
        self.assertEqual(env["ITAM_SYNC_CHAT_MENU"], "web-app")
