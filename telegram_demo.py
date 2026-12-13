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
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / ".local"
EXPECTED_BOT = "itam_team_demo_bot"
STATIC_DEMO = "https://alinaunique657-del.github.io/itam-mini-app/"
TUNNEL_URL = re.compile(r"https://(?:[a-z0-9-]+\.)+(?:trycloudflare\.com|lhr\.life|lhr\.rocks)\b")


def json_request(url, data=None, headers=None):
    if data is not None:
        headers = {"Content-Type": "application/json", **(headers or {})}
    request = Request(url, headers=headers or {}, data=json.dumps(data).encode() if data is not None else None)
    with urlopen(request, timeout=8) as response:
        return json.load(response)


def telegram(token, method, data=None):
    try:
        result = json_request(f"https://api.telegram.org/bot{token}/{method}", data if data is not None else {},
                              {"Cache-Control": "no-cache, no-store"})
    except HTTPError as error:
        raise RuntimeError(f"Telegram {method} вернул HTTP {error.code}.") from None
    except (URLError, TimeoutError, ValueError):
        raise RuntimeError(f"Не удалось выполнить {method} в Telegram.") from None
    if not result.get("ok"):
        raise RuntimeError(f"Telegram отклонил {method}.")
    return result["result"]


def wait_for(check, description, timeout=50):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except (URLError, TimeoutError, OSError, ValueError):
            pass
        time.sleep(1)
    raise RuntimeError(description)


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


def verify_public(url):
    state = json_request(url + "/api/state")
    if state.get("auth_mode") != "telegram" or state.get("user") is not None:
        return False
    with urlopen(url + "/", timeout=10) as response:
        page = response.read(200_000)
    if b'data-itam-server="true"' not in page or b"</html>" not in page:
        return False
    try:
        json_request(url + "/api/guest", {}, {"Origin": url})
    except HTTPError as error:
        return error.code == 403
    return False


def menu_url(menu):
    return menu.get("web_app", {}).get("url", "").rstrip("/")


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
    port = temporary_port()
    with ExitStack() as stack:
        if args.localhost_run_ssh:
            empty_config = LOCAL / "empty-ssh-config"
            empty_config.touch(exist_ok=True)
            command = [
                str(args.localhost_run_ssh), "-F", str(empty_config), "-T", "-o", "BatchMode=yes",
                "-o", "PubkeyAuthentication=no", "-o", "StrictHostKeyChecking=yes",
                "-o", f"UserKnownHostsFile={known_hosts}", "-o", "ServerAliveInterval=20",
                "-o", "ExitOnForwardFailure=yes", "-R", f"80:127.0.0.1:{port}", "nokey@localhost.run",
            ]
        else:
            command = [str(tunnel_binary), "tunnel", "--protocol", "http2", "--url", f"http://127.0.0.1:{port}"]
        tunnel, log = start(stack, "telegram-tunnel", command, ROOT)

        def tunnel_address():
            if tunnel.poll() is not None:
                raise RuntimeError("HTTPS-туннель завершился. Проверь .local/telegram-tunnel.log.")
            text = log.read_text(encoding="utf-8", errors="replace")
            return next((url for url in TUNNEL_URL.findall(text) if url != "https://api.trycloudflare.com"), None)

        url = wait_for(tunnel_address, "Туннель не выдал HTTPS-адрес за 50 секунд.")
        print("Получен HTTPS-адрес:", url, flush=True)
        server_env = dict(os.environ, BOT_TOKEN=token, PYTHONPATH=str(LOCAL / "deps"), PYTHONIOENCODING="utf-8")
        origin, _ = start(stack, "telegram-server", [
            sys.executable, "-u", str(ROOT / "server.py"), "--port", str(port),
            "--db", str(path), "--public-url", url
        ], ROOT, server_env)
        wait_for(lambda: verify_public(url), "HTTPS-проверка Telegram-версии не прошла.")
        polling = None
        if not args.menu_only:
            bot_repo = ROOT.parent / "itam-bot-demo"
            bot_env = dict(os.environ, BOT_TOKEN=token, MINI_APP_URL=url,
                           PYTHONPATH=str(LOCAL / "telegram-bot-deps"), PYTHONIOENCODING="utf-8")
            polling, polling_log = start(stack, "telegram-bot", [
                sys.executable, "-u", "-c",
                "import asyncio,logging,bot; logging.basicConfig(level=logging.INFO); asyncio.run(bot.main())"
            ], bot_repo, bot_env)
        previous = telegram(token, "getChatMenuButton")
        if TUNNEL_URL.fullmatch(menu_url(previous)):
            previous = {"type": "web_app", "text": "Открыть Мой ITAM", "web_app": {"url": STATIC_DEMO}}
        def restore_menu():
            try:
                current = telegram(token, "getChatMenuButton")
                if menu_url(current) == url:
                    telegram(token, "setChatMenuButton", {"menu_button": previous})
            except RuntimeError as error:
                print("Не удалось вернуть предыдущую кнопку:", error, file=sys.stderr)

        try:
            telegram(token, "setChatMenuButton", {
                "menu_button": {"type": "web_app", "text": "Открыть Мой ITAM", "web_app": {"url": url + "/"}}
            })
            stack.callback(restore_menu)
            wait_for(lambda: menu_url(telegram(token, "getChatMenuButton")) == url,
                     "Telegram не подтвердил новый адрес кнопки меню.", timeout=40)
            print(f"Кнопка @{EXPECTED_BOT} обновлена: {url}", flush=True)
        except RuntimeError as error:
            if args.menu_only:
                raise
            current = telegram(token, "getChatMenuButton")
            print(f"{error} Сейчас меню: {current.get('type')}, {urlsplit(menu_url(current)).hostname}.", flush=True)
            print("Продолжаю подключение через /start.", flush=True)
        print(f"Данные организатора: {credentials}", flush=True)
        while tunnel.poll() is None and origin.poll() is None:
            if polling:
                if polling.poll() is not None or "TelegramConflictError" in polling_log.read_text(encoding="utf-8", errors="replace"):
                    terminate(polling)
                    polling = None
                    print("Отдельный обработчик /start остановлен. Кнопка меню остаётся активной.", flush=True)
            time.sleep(2)
        raise RuntimeError("Локальный сервер или HTTPS-туннель остановился.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
