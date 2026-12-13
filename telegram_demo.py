"""Run the ITAM Telegram test deployment with a separate local database."""
import argparse
import getpass
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / ".local"
EXPECTED_BOT = "itam_team_demo_bot"
STATIC_DEMO = "https://alinaunique657-del.github.io/itam-mini-app/"
TUNNEL_URL = re.compile(r"https://(?:[a-z0-9-]+\.)+(?:trycloudflare\.com|lhr\.life|lhr\.rocks)\b")
OPEN_LABEL = "Открыть Мой ITAM"


class TunnelUnavailable(RuntimeError):
    pass


def json_request(url, data=None, headers=None, timeout=8):
    if data is not None:
        headers = {"Content-Type": "application/json", **(headers or {})}
    request = Request(url, headers=headers or {}, data=json.dumps(data).encode() if data is not None else None)
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def telegram(token, method, data=None):
    try:
        fields = {key: json.dumps(value) if isinstance(value, dict) else value
                  for key, value in (data or {}).items()}
        request = Request(
            f"https://api.telegram.org/bot{token}/{method}?_itam={time.time_ns()}",
            headers={"Content-Type": "application/x-www-form-urlencoded", "Cache-Control": "no-cache, no-store"},
            data=urlencode(fields).encode(),
        )
        with urlopen(request, timeout=10) as response:
            result = json.load(response)
    except HTTPError as error:
        raise RuntimeError(f"Telegram {method} вернул HTTP {error.code}.") from None
    except (URLError, TimeoutError, ValueError):
        raise RuntimeError(f"Не удалось выполнить {method} в Telegram.") from None
    if not result.get("ok"):
        raise RuntimeError(f"Telegram отклонил {method}.")
    return result["result"]


def wait_for(check, description, timeout=50, error_type=RuntimeError):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except (URLError, TimeoutError, OSError, ValueError):
            pass
        time.sleep(1)
    raise error_type(description)


def temporary_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def terminate(process):
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def start(stack, name, args, folder, env=None):
    log = LOCAL / (name + ".log")
    stream = stack.enter_context(log.open("wb"))
    process = subprocess.Popen(args, cwd=folder, env=env, stdin=subprocess.DEVNULL,
                               stdout=stream, stderr=subprocess.STDOUT,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    stack.callback(terminate, process)
    return process, log


def prepare_database():
    sys.path.insert(0, str(LOCAL / "deps"))
    import server

    path = LOCAL / "telegram.sqlite3"
    credentials = LOCAL / "telegram-organizer.txt"
    with server.database(path) as db:
        server.bootstrap(db)
        if not server.one(db, "SELECT id FROM users WHERE role='admin'"):
            password = secrets.token_urlsafe(27)
            server.add_user(db, "organizer", password, "admin")
            server.add_lesson(db, None, {"course": "python", "title": "Демо-занятие Python", "starts": server.now() + 1800})
            server.add_task(db, None, {"course": "python", "title": "Практика по циклам",
                                     "instructions": "Опиши решение или приложи ссылку.", "due": server.now() + 86400})
            server.set_goal(db, None, {"course": "python", "visits": 1, "tasks": 1})
            credentials.write_text("Логин: organizer\nПароль: " + password + "\n", encoding="utf-8")
    return path, credentials


def public_session_available(url):
    state = json_request(url + "/api/state", timeout=20)
    return state.get("auth_mode") == "telegram" and state.get("user") is None


def menu_url(menu):
    return menu.get("web_app", {}).get("url", "").rstrip("/")


def web_menu(url):
    return {"type": "web_app", "text": OPEN_LABEL, "web_app": {"url": url.rstrip("/") + "/"}}


def confirm_menu(token, url):
    last_error = None

    def set_and_verify():
        nonlocal last_error
        try:
            telegram(token, "setChatMenuButton", {"menu_button": web_menu(url)})
            if menu_url(telegram(token, "getChatMenuButton")) == url.rstrip("/"):
                return True
            last_error = "Telegram пока возвращает прежний адрес."
        except RuntimeError as error:
            last_error = str(error)
        return False

    try:
        wait_for(set_and_verify, "Telegram не подтвердил адрес общего меню.", timeout=15)
    except RuntimeError as error:
        raise RuntimeError(f"{error} {last_error}") from None


def serve_demo(args, token, path, credentials):
    port = temporary_port()
    with ExitStack() as stack:
        if args.localhost_run_ssh:
            empty_config = LOCAL / "empty-ssh-config"
            empty_config.touch(exist_ok=True)
            command = [
                str(args.localhost_run_ssh), "-F", str(empty_config), "-T", "-o", "BatchMode=yes",
                "-o", "PubkeyAuthentication=no", "-o", "StrictHostKeyChecking=yes",
                "-o", f"UserKnownHostsFile={LOCAL / 'localhost-run-known-hosts'}",
                "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3",
                "-o", "ExitOnForwardFailure=yes", "-R", f"80:127.0.0.1:{port}", "nokey@localhost.run",
            ]
        else:
            command = [str(LOCAL / "cloudflared.exe"), "tunnel", "--protocol", "http2", "--url", f"http://127.0.0.1:{port}"]
        tunnel, log = start(stack, "telegram-tunnel", command, ROOT)

        def tunnel_address():
            if tunnel.poll() is not None:
                raise TunnelUnavailable("HTTPS-туннель завершился. Проверь .local/telegram-tunnel.log.")
            addresses = TUNNEL_URL.findall(log.read_text(encoding="utf-8", errors="replace"))
            return next((url for url in reversed(addresses) if url != "https://api.trycloudflare.com"), None)

        url = wait_for(tunnel_address, "Туннель не выдал HTTPS-адрес за 50 секунд.", error_type=TunnelUnavailable)
        print("Получен HTTPS-адрес:", url, flush=True)
        server_env = dict(os.environ, BOT_TOKEN=token, PYTHONPATH=str(LOCAL / "deps"), PYTHONIOENCODING="utf-8")
        origin, _ = start(stack, "telegram-server", [
            sys.executable, "-u", str(ROOT / "server.py"), "--port", str(port),
            "--db", str(path), "--public-url", url
        ], ROOT, server_env)
        print("Проверяю доступность Mini App через HTTPS…", flush=True)
        wait_for(lambda: public_session_available(url), "Публичный HTTPS-адрес Mini App не отвечает.", timeout=75,
                 error_type=TunnelUnavailable)

        print("Mini App доступно. Сверяю кнопку меню в Telegram…", flush=True)
        previous = telegram(token, "getChatMenuButton")
        if TUNNEL_URL.fullmatch(menu_url(previous)):
            previous = web_menu(STATIC_DEMO)

        def restore_menu():
            try:
                current = telegram(token, "getChatMenuButton")
                if menu_url(current) == url:
                    telegram(token, "setChatMenuButton", {"menu_button": previous})
            except RuntimeError as error:
                print("Не удалось вернуть предыдущую кнопку:", error, file=sys.stderr)

        stack.callback(restore_menu)
        chat_menu_mode = "1"
        try:
            confirm_menu(token, url)
        except RuntimeError as error:
            if args.menu_only:
                raise
            chat_menu_mode = "web-app"
            print(f"{error} Кнопку личного чата обновит /start.", flush=True)
        polling = None
        if not args.menu_only:
            bot_repo = ROOT.parent / "itam-bot-demo"
            bot_env = dict(os.environ, BOT_TOKEN=token, MINI_APP_URL=url + "/", ITAM_SYNC_CHAT_MENU=chat_menu_mode,
                           PYTHONPATH=str(LOCAL / "telegram-bot-deps"), PYTHONIOENCODING="utf-8")
            polling, polling_log = start(stack, "telegram-bot", [
                sys.executable, "-u", "-c",
                "import asyncio,logging,bot; logging.basicConfig(level=logging.INFO); asyncio.run(bot.main())"
            ], bot_repo, bot_env)

        if chat_menu_mode == "web-app":
            print(f"Отправь /start боту @{EXPECTED_BOT}, чтобы обновить кнопку в чате.", flush=True)
        else:
            print(f"Кнопка @{EXPECTED_BOT} обновлена: {url}", flush=True)
        print(f"Данные организатора: {credentials}", flush=True)
        next_check = time.monotonic() + 40
        failures = 0
        while origin.poll() is None:
            if tunnel.poll() is not None:
                raise TunnelUnavailable("HTTPS-туннель отключился.")
            if polling and (polling.poll() is not None or
                            "TelegramConflictError" in polling_log.read_text(encoding="utf-8", errors="replace")):
                raise RuntimeError("Обработчик /start остановился. Проверь .local/telegram-bot.log и другие копии бота.")
            if time.monotonic() >= next_check:
                if tunnel_address() != url:
                    raise TunnelUnavailable("Туннель сменил HTTPS-адрес.")
                try:
                    available = public_session_available(url)
                except (OSError, ValueError):
                    available = False
                failures = 0 if available else failures + 1
                if failures >= 3:
                    raise TunnelUnavailable("Публичный HTTPS-адрес перестал отвечать.")
                next_check = time.monotonic() + 40
            time.sleep(2)
        raise RuntimeError("Веб-сервер остановился. Проверь .local/telegram-server.log.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--menu-only", action="store_true", help="Обновить кнопку меню без запуска polling")
    parser.add_argument("--localhost-run-ssh", type=Path, help="Путь к ssh.exe для временного адреса localhost.run")
    args = parser.parse_args()
    LOCAL.mkdir(exist_ok=True)
    tunnel_binary = LOCAL / "cloudflared.exe"
    known_hosts = LOCAL / "localhost-run-known-hosts"
    if args.localhost_run_ssh and not known_hosts.is_file():
        raise RuntimeError("Проверь SSH-ключ localhost.run и сохрани его в .local/localhost-run-known-hosts.")
    if not args.localhost_run_ssh and not tunnel_binary.is_file():
        raise RuntimeError("Помести проверенный cloudflared.exe в .local.")
    if not args.menu_only and not (LOCAL / "telegram-bot-deps" / "aiogram").is_dir():
        raise RuntimeError("Установи зависимости бота в .local/telegram-bot-deps.")
    token = os.environ.get("BOT_TOKEN") or getpass.getpass("Токен Telegram (скрытый ввод): ")
    account = telegram(token, "getMe")
    if account.get("username", "").lower() != EXPECTED_BOT:
        raise RuntimeError("Токен принадлежит другому боту. Настройки не изменены.")
    if not args.menu_only and telegram(token, "getWebhookInfo").get("url"):
        raise RuntimeError("У бота есть webhook. Применяй --menu-only для сохранения webhook.")
    path, credentials = prepare_database()
    for attempt in range(3):
        try:
            serve_demo(args, token, path, credentials)
            return
        except TunnelUnavailable as error:
            if attempt == 2:
                raise
            print(f"{error} Подключаюсь заново ({attempt + 2}/3)…", flush=True)
            time.sleep(3)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
