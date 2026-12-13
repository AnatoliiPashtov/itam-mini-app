"""Local ITAM HTTP API and SQLite storage."""
import argparse
import base64
import getpass
import gzip
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import qrcode
from qrcode.image.svg import SvgPathImage

ROOT = Path(__file__).resolve().parent
COURSES = ("python", "game-art", "analytics", "sql", "web", "ui")
EVENTS = ("agents", "hackathon")
DIRECTIONS = ("Программирование", "Аналитика", "Дизайн")
PERIOD = 20
COOKIE = "itam_session"
ADMIN_COOKIE = "itam_organizer"
SESSION_LIFE = 7 * 86400
GUEST_LIFE = 365 * 86400
SESSION_MODE = "guest-v1"
TELEGRAM_AUTH_MAX_AGE = 10 * 60
REVIEW_STATES = ("На проверке", "Принято", "Требует исправления")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/local.js": ("local.js", "text/javascript; charset=utf-8"),
    "/local.css": ("local.css", "text/css; charset=utf-8"),
}


class Invalid(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def now():
    return int(time.time())


def text(data, key, size=120, required=True):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > size or (required and not value.strip()):
        raise Invalid(f"Проверь поле «{key}» (до {size} символов).")
    return value.strip()


def integer(data, key, minimum=1, maximum=2**53):
    value = data.get(key)
    if type(value) is not int or not minimum <= value <= maximum:
        raise Invalid(f"Проверь поле «{key}».")
    return value


def choice(data, key, options):
    value = data.get(key)
    if value not in options:
        raise Invalid(f"Выбери значение для «{key}».")
    return value


def flag(data, key):
    return int(data.get(key) is True)


def rows(db, sql, *params):
    return [dict(row) for row in db.execute(sql, params)]


def one(db, sql, *params):
    row = db.execute(sql, params).fetchone()
    return dict(row) if row else None


@contextmanager
def database(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        with db:
            yield db
    finally:
        db.close()


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600_000)
    return salt + ":" + digest.hex()


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def add_user(db, login, password, role):
    if not re.fullmatch(r"[a-z0-9_]{3,30}", login):
        raise Invalid("Логин: 3–30 латинских букв, цифр или знаков подчёркивания.")
    if not 8 <= len(password) <= 128:
        raise Invalid("Пароль должен содержать 8–128 символов.")
    if one(db, "SELECT id FROM users WHERE login=?", login):
        raise Invalid("Такой логин уже есть.", 409)
    cursor = db.execute("INSERT INTO users(login,password,role) VALUES(?,?,?)",
                        (login, password_hash(password), role))
    return {"id": cursor.lastrowid, "login": login, "role": role}


def add_guest(db):
    login = "guest_" + secrets.token_hex(12)
    cursor = db.execute("INSERT INTO users(login,password,role) VALUES(?,?,'student')", (login, ""))
    return {"id": cursor.lastrowid, "role": "student"}


def telegram_identity(init_data, token):
    invalid = "Не удалось подтвердить сеанс Telegram. Закрой приложение и открой его через меню бота."
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True, max_num_fields=40)
        fields = dict(pairs)
        if len(pairs) != len(fields):
            raise ValueError
        signature = fields.pop("hash")
        if not re.fullmatch(r"[a-f0-9]{64}", signature):
            raise ValueError
        secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
        signed = "\n".join(f"{key}={value}" for key, value in sorted(fields.items())).encode()
        if not hmac.compare_digest(signature, hmac.digest(secret, signed, "sha256").hex()):
            raise ValueError
        age = now() - int(fields["auth_date"])
        if not -30 <= age <= TELEGRAM_AUTH_MAX_AGE:
            raise ValueError
        user = json.loads(fields["user"])
        uid = user.get("id") if isinstance(user, dict) else None
        if type(uid) is not int or not 1 <= uid < 2**52:
            raise ValueError
        return uid
    except (ValueError, KeyError) as error:
        raise Invalid(invalid, 401) from error


def telegram_user(db, telegram_id):
    existing = one(db, "SELECT user_id AS id FROM telegram_users WHERE telegram_id=?", telegram_id)
    if existing:
        return {**existing, "role": "student"}
    user = add_guest(db)
    db.execute("INSERT INTO telegram_users VALUES(?,?)", (telegram_id, user["id"]))
    return user


def new_session(db, user, cookie_name, duration):
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM logins WHERE expires<=?", (now(),))
    db.execute("INSERT INTO logins VALUES(?,?,?)", (token_hash(token), user["id"], now() + duration))
    return cookie_name, token, duration


def bootstrap(db, demo=False):
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    db.execute("INSERT OR IGNORE INTO settings VALUES('checkin_secret',?)", (secrets.token_hex(32),))
    if not demo or one(db, "SELECT value FROM settings WHERE key='seeded'"):
        return
    if one(db, "SELECT id FROM users LIMIT 1"):
        raise Invalid("Используй отдельную пустую базу для --demo.")
    add_user(db, "demo_admin", "ITAM-demo-admin", "admin")
    db.execute("INSERT INTO settings VALUES('seeded','1')")
    db.execute("INSERT INTO lessons(course,title,starts) VALUES('python','Практика по циклам',?)", (now(),))
    db.execute("INSERT INTO tasks(course,title,instructions,due) VALUES('python','Практика по циклам',?,?)",
               ("Опиши решение или приложи ссылку на учебный проект.", now() + 86400))
    db.execute("INSERT INTO goals VALUES('python',1,1)")


def get_profile(db, user, profile_id):
    profile = one(db, "SELECT * FROM profiles WHERE id=? AND owner=? AND name<>''", profile_id, user["id"])
    if not profile:
        raise Invalid("Анкета не найдена.", 404)
    return profile


def save_profile(db, user, data):
    profile_id = data.get("id")
    legacy = text(data, "legacy", 80, False) or None
    if profile_id is None and legacy:
        existing = one(db, "SELECT id FROM profiles WHERE owner=? AND legacy=?", user["id"], legacy)
        if existing:
            return existing
    photo = text(data, "photo", 350000, False)
    if photo and not re.fullmatch(r"data:image/jpeg;base64,[a-zA-Z0-9+/=]+", photo):
        raise Invalid("Фото должно быть JPEG.")
    visible = flag(data, "visible")
    params = (
        text(data, "name", 100), text(data, "group_name", 32, False), text(data, "skills", 300, False),
        text(data, "role", 60, False), choice(data, "direction", ("", *DIRECTIONS)), photo,
        text(data, "contact", 80, False), visible, visible and flag(data, "dating"),
    )
    if profile_id is not None:
        get_profile(db, user, integer(data, "id"))
        db.execute("""UPDATE profiles SET name=?,group_name=?,skills=?,role=?,direction=?,photo=?,contact=?,
                      visible=?,dating=? WHERE id=?""", (*params, profile_id))
    else:
        cursor = db.execute("""INSERT INTO profiles(owner,name,group_name,skills,role,direction,photo,contact,
                             visible,dating,legacy) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                            (user["id"], *params, legacy))
        profile_id = cursor.lastrowid
    return {"id": profile_id}


def delete_profile(db, user, data):
    profile_id = integer(data, "id")
    get_profile(db, user, profile_id)
    db.execute("""UPDATE requests SET status='withdrawn' WHERE
                  (sender_profile=? OR receiver_profile=?) AND status IN ('pending','accepted')""",
               (profile_id, profile_id))
    # Keep the identifier for both sides' request history and remove the profile contents.
    db.execute("""UPDATE profiles SET name='',group_name='',skills='',role='',direction='',photo='',contact='',
                  visible=0,dating=0,legacy=NULL WHERE id=?""", (profile_id,))
    return {"message": "Анкета удалена."}


def transfer_organizer_profiles(db, organizer, student):
    transferred = db.execute("""UPDATE profiles SET owner=?,legacy=NULL
        WHERE owner=? AND name<>'' AND NOT EXISTS (
          SELECT 1 FROM requests r WHERE r.sender_profile=profiles.id OR r.receiver_profile=profiles.id
        )""", (student["id"], organizer["id"])).rowcount
    if not transferred:
        raise Invalid("Нет анкет без истории запросов, которые можно перенести.")
    return {"message": f"Анкеты перенесены в студенческий сеанс: {transferred}."}


def catalog_item(db, data, kind):
    field, original = ("course", COURSES) if kind == "course" else ("event", EVENTS)
    item = text(data, field, 80)
    if item not in original and not one(db, "SELECT id FROM catalog_activities WHERE id=? AND kind=?", item, kind):
        raise Invalid("Курс не найден." if kind == "course" else "Мероприятие не найдено.", 404)
    return item


def create_activity(db, user, data):
    kind = choice(data, "kind", ("course", "event"))
    item = "catalog-" + secrets.token_hex(8)
    schedule = text(data, "schedule", 120) if kind == "course" else ""
    starts = integer(data, "starts", maximum=253402300799) if kind == "event" else None
    db.execute("""INSERT INTO catalog_activities(id,kind,title,description,room,schedule,starts)
                  VALUES(?,?,?,?,?,?,?)""",
               (item, kind, text(data, "title"), text(data, "description", 2000),
                text(data, "room", 120), schedule, starts))
    return {"id": item, "message": "Курс добавлен в каталог." if kind == "course" else "Мероприятие добавлено в каталог."}


def catalog(db):
    return rows(db, "SELECT * FROM catalog_activities ORDER BY rowid")


def externalize_public_images(html, assets):
    from PIL import Image

    def replace(match):
        prefix, encoded = match.groups()
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as source:
            picture = source.convert("RGB")
            bounds = (600, 600) if b"registration-photo" in prefix else (144, 144)
            picture.thumbnail(bounds, Image.Resampling.LANCZOS)
            output = io.BytesIO()
            picture.save(output, "WEBP", quality=78)
        payload = output.getvalue()
        url = "/media/" + hashlib.sha256(payload).hexdigest()[:20] + ".webp"
        assets[url] = payload, "image/webp"
        return prefix + b' loading="lazy" src="' + url.encode("ascii") + b'"'

    return re.sub(rb'(<img\b[^>]*?)\s+src="data:image/[^;"]+;base64,([a-zA-Z0-9+/=]+)"', replace, html)


def enroll(db, user, data):
    db.execute("INSERT OR IGNORE INTO enrollments VALUES(?,?)",
               (user["id"], catalog_item(db, data, "course")))


def save_plan(db, user, data):
    event = catalog_item(db, data, "event")
    if flag(data, "saved"):
        db.execute("INSERT OR IGNORE INTO plans VALUES(?,?)", (user["id"], event))
    else:
        db.execute("DELETE FROM plans WHERE user_id=? AND event=?", (user["id"], event))


def require_enrollment(db, uid, course):
    if not one(db, "SELECT 1 FROM enrollments WHERE user_id=? AND course=?", uid, course):
        raise Invalid("Сначала запишись на курс.", 403)


def credentials(db, lesson_id, bucket):
    secret = bytes.fromhex(one(db, "SELECT value FROM settings WHERE key='checkin_secret'")["value"])
    code_hash = hmac.new(secret, f"code:{lesson_id}:{bucket}".encode(), hashlib.sha256).hexdigest()
    qr_hash = hmac.new(secret, f"qr:{lesson_id}:{bucket}".encode(), hashlib.sha256).hexdigest()
    # Alternating parity guarantees that adjacent windows never display the same code.
    code = str(2 * (int(code_hash, 16) % 500_000) + bucket % 2).zfill(6)
    return code, f"ITAM:{lesson_id}:{bucket}:{qr_hash}"


def lesson_by_id(db, data):
    lesson = one(db, "SELECT * FROM lessons WHERE id=?", integer(data, "lesson"))
    if not lesson:
        raise Invalid("Занятие не найдено.", 404)
    return lesson


def issue_code(db, user, data):
    lesson = lesson_by_id(db, data)
    if not lesson["checkin_open"]:
        raise Invalid("Сначала открой чекин.")
    instant = now()
    bucket = instant // PERIOD
    code, qr = credentials(db, lesson["id"], bucket)
    image = qrcode.make(qr, image_factory=SvgPathImage, box_size=6).to_string()
    return {"code": code, "expires": (bucket + 1) * PERIOD,
            "qr": "data:image/svg+xml;base64," + base64.b64encode(image).decode()}


def checkin(db, user, data):
    lesson = lesson_by_id(db, data)
    uid = user["id"]
    require_enrollment(db, uid, lesson["course"])
    if one(db, "SELECT 1 FROM visits WHERE user_id=? AND lesson=?", uid, lesson["id"]):
        return {"message": "Посещение уже подтверждено."}
    if not lesson["checkin_open"]:
        raise Invalid("Чекин закрыт.")
    value = text(data, "value", 200)
    if not value.isascii():
        raise Invalid("Введи шесть цифр или отсканируй QR занятия.")
    code, qr = credentials(db, lesson["id"], now() // PERIOD)
    if hmac.compare_digest(value, code):
        method = "code"
    elif hmac.compare_digest(value, qr):
        method = "qr"
    else:
        raise Invalid("Код неверный или устарел. Возьми новый код у организатора.")
    db.execute("INSERT OR IGNORE INTO visits VALUES(?,?,?,?)", (uid, lesson["id"], method, now()))
    return {"message": "Посещение подтверждено."}


def add_lesson(db, user, data):
    db.execute("""INSERT INTO lessons(id,course,title,starts)
                  SELECT MAX(COALESCE(MAX(id),0),COALESCE(
                    (SELECT CAST(value AS INTEGER) FROM settings WHERE key='lesson_id_floor'),0
                  ))+1,?,?,? FROM lessons""",
               (catalog_item(db, data, "course"), text(data, "title"), integer(data, "starts")))


def toggle_lesson(db, user, data):
    lesson = lesson_by_id(db, data)
    db.execute("UPDATE lessons SET checkin_open=? WHERE id=?", (flag(data, "open"), lesson["id"]))


def mark_visit(db, user, data):
    lesson = lesson_by_id(db, data)
    student = integer(data, "student")
    require_enrollment(db, student, lesson["course"])
    db.execute("INSERT OR IGNORE INTO visits VALUES(?,?,?,?)", (student, lesson["id"], "admin", now()))


def visit_history(db, user, data):
    hide = data.get("hidden")
    if type(hide) is not bool:
        raise Invalid("Укажи, нужно ли скрыть историю.")
    uid = user["id"]
    if hide:
        db.execute("""INSERT OR IGNORE INTO hidden_visits(user_id,lesson)
                      SELECT user_id,lesson FROM visits WHERE user_id=?""", (uid,))
        return {"message": "История посещений очищена."}
    db.execute("DELETE FROM hidden_visits WHERE user_id=?", (uid,))
    return {"message": "История посещений восстановлена."}


def add_task(db, user, data):
    db.execute("INSERT INTO tasks(course,title,instructions,due) VALUES(?,?,?,?)",
               (catalog_item(db, data, "course"), text(data, "title"), text(data, "instructions", 2000),
                integer(data, "due")))


def task_by_id(db, data):
    task = one(db, "SELECT * FROM tasks WHERE id=?", integer(data, "task"))
    if not task:
        raise Invalid("Задание не найдено.", 404)
    return task


def submit(db, user, data):
    task = task_by_id(db, data)
    uid = user["id"]
    require_enrollment(db, uid, task["course"])
    existing = one(db, "SELECT status FROM submissions WHERE task=? AND user_id=?", task["id"], uid)
    if existing and existing["status"] in ("Принято", "На проверке"):
        raise Invalid("Работа уже на проверке или принята.", 409)
    db.execute("""INSERT INTO submissions VALUES(?,?,?,?,?,?)
                ON CONFLICT(task,user_id) DO UPDATE SET answer=excluded.answer,status=excluded.status,
                feedback='',submitted=excluded.submitted""",
               (task["id"], uid, text(data, "answer", 5000), "На проверке", "", now()))


def review(db, user, data):
    task = task_by_id(db, data)
    student = integer(data, "student")
    result = db.execute("UPDATE submissions SET status=?,feedback=? WHERE task=? AND user_id=?",
                        (choice(data, "status", REVIEW_STATES), text(data, "feedback", 2000, False),
                         task["id"], student))
    if not result.rowcount:
        raise Invalid("Работа не найдена.", 404)


def set_goal(db, user, data):
    db.execute("INSERT OR REPLACE INTO goals VALUES(?,?,?)",
               (catalog_item(db, data, "course"), integer(data, "visits", 0, 100),
                integer(data, "tasks", 0, 100)))


def reset_history(db, user, data):
    allowed = ("summary", "visits", "tasks", "certificates")
    selected = data.get("sections")
    if not isinstance(selected, list) or not selected or any(section not in allowed for section in selected):
        raise Invalid("Выбери разделы для очистки.")
    if data.get("confirmed") is not True:
        raise Invalid("Подтверди очистку выбранных разделов.")
    if "summary" in selected or "visits" in selected:
        db.execute("DELETE FROM visits")
    if "visits" in selected:
        # Existing QR codes and open browser tabs refer to these IDs.
        db.execute("""INSERT INTO settings(key,value)
                      SELECT 'lesson_id_floor',MAX(id) FROM lessons HAVING COUNT(*)>0
                      ON CONFLICT(key) DO UPDATE SET value=excluded.value""")
        db.execute("DELETE FROM lessons")
    elif "summary" in selected:
        db.execute("UPDATE lessons SET checkin_open=0 WHERE checkin_open=1")
    if "summary" in selected or "tasks" in selected:
        db.execute("DELETE FROM submissions")
    if "summary" in selected:
        db.execute("DELETE FROM enrollments")
    if "tasks" in selected:
        db.execute("DELETE FROM tasks")
    if "certificates" in selected:
        db.execute("DELETE FROM goals")
    return {"message": "Выбранные разделы очищены."}


def create_team(db, user, data):
    event = choice(data, "event", ("hackathon",))
    if one(db, "SELECT 1 FROM teams WHERE event=? AND owner=?", event, user["id"]):
        raise Invalid("У тебя уже есть команда для этого хакатона.", 409)
    uid = user["id"]
    cursor = db.execute("INSERT INTO teams(event,owner,title,looking_for) VALUES(?,?,?,?)",
                        (event, uid, text(data, "title"), text(data, "looking_for", 200)))
    db.execute("INSERT INTO team_members VALUES(?,?)", (cursor.lastrowid, uid))


def request_contact(db, user, data):
    sender = get_profile(db, user, integer(data, "sender_profile"))
    receiver = one(db, "SELECT * FROM profiles WHERE id=? AND visible=1", integer(data, "receiver_profile"))
    mode = choice(data, "mode", ("contact", "dating", "join"))
    if not sender["visible"] or not receiver or receiver["owner"] == user["id"]:
        raise Invalid("Для запроса обе анкеты должны быть опубликованы.")
    if mode == "dating" and not (sender["dating"] and receiver["dating"]):
        raise Invalid("Оба участника должны включить знакомство по интересам.")
    team_id = None
    if mode == "join":
        team_id = integer(data, "team")
        target = one(db, "SELECT owner FROM teams WHERE id=?", team_id)
        if not target or target["owner"] != receiver["owner"]:
            raise Invalid("Команда не найдена.", 404)
        if one(db, "SELECT 1 FROM team_members WHERE team=? AND user_id=?", team_id, user["id"]):
            raise Invalid("Ты уже в этой команде.", 409)
    duplicates = one(db, """SELECT id FROM requests WHERE mode=? AND team IS ?
                          AND ((sender=? AND receiver=?) OR (sender=? AND receiver=?))
                          AND status IN ('pending','accepted')""",
                     mode, team_id, user["id"], receiver["owner"], receiver["owner"], user["id"])
    if duplicates:
        raise Invalid("Уже есть активный запрос. Загляни в «Мои запросы».", 409)
    db.execute("""INSERT INTO requests(sender,receiver,sender_profile,receiver_profile,mode,team)
                VALUES(?,?,?,?,?,?)""",
               (user["id"], receiver["owner"], sender["id"], receiver["id"], mode, team_id))


def respond(db, user, data):
    request = one(db, "SELECT * FROM requests WHERE id=?", integer(data, "id"))
    decision = choice(data, "decision", ("accepted", "declined", "withdrawn"))
    if not request or user["id"] not in (request["sender"], request["receiver"]):
        raise Invalid("Запрос не найден.", 404)
    if decision == "withdrawn":
        if request["status"] not in ("pending", "accepted"):
            raise Invalid("Запрос уже закрыт.")
    elif request["receiver"] != user["id"] or request["status"] != "pending":
        raise Invalid("На этот запрос уже ответили или он адресован другому участнику.", 403)
    if decision == "accepted":
        profiles = rows(db, "SELECT visible,dating FROM profiles WHERE id IN (?,?)",
                        request["sender_profile"], request["receiver_profile"])
        if any(not p["visible"] or (request["mode"] == "dating" and not p["dating"]) for p in profiles):
            raise Invalid("Одна из анкет больше не доступна.")
        if request["mode"] == "join":
            db.execute("INSERT OR IGNORE INTO team_members VALUES(?,?)", (request["team"], request["sender"]))
    db.execute("UPDATE requests SET status=? WHERE id=?", (decision, request["id"]))


def requests_for(db, uid):
    return rows(db, """SELECT r.id,r.status,r.mode,r.sender,r.team,
       COALESCE(NULLIF(CASE WHEN r.sender=? THEN receiver.name ELSE sender.name END,''), 'Удалённая анкета') AS peer,
       CASE WHEN r.status='accepted' AND sender.visible AND receiver.visible
         AND (r.mode<>'dating' OR (sender.dating AND receiver.dating))
         THEN CASE WHEN r.sender=? THEN receiver.contact ELSE sender.contact END ELSE '' END AS contact
       FROM requests r JOIN profiles sender ON sender.id=r.sender_profile
       JOIN profiles receiver ON receiver.id=r.receiver_profile
       WHERE (r.sender=? OR r.receiver=?) AND NOT EXISTS (
         SELECT 1 FROM hidden_requests h WHERE h.request_id=r.id AND h.user_id=?
       ) ORDER BY r.id DESC""", uid, uid, uid, uid, uid)


def clear_requests(db, user, data):
    uid = user["id"]
    db.execute("""INSERT OR IGNORE INTO hidden_requests(user_id,request_id)
                  SELECT ?,id FROM requests WHERE (sender=? OR receiver=?)
                  AND status IN ('withdrawn','declined')""", (uid, uid, uid))
    return {"message": "История завершённых запросов очищена."}


def state(db, user):
    if not user:
        return {"user": None}
    uid = user["id"]
    result = {"user": user if user["role"] == "admin" else {"id": uid, "role": "student"}}
    result["catalog"] = catalog(db)
    result["profiles"] = rows(db, "SELECT * FROM profiles WHERE owner=? AND name<>'' ORDER BY id", uid)
    result["directory"] = rows(db, """SELECT id,name,skills,role,direction,photo,dating,owner
                                  FROM profiles WHERE visible=1 AND owner<>? ORDER BY name,id""", uid)
    result["requests"] = requests_for(db, uid)
    result["teams"] = rows(db, """SELECT t.*,COUNT(m.user_id) members,
       MAX(CASE WHEN m.user_id=? THEN 1 ELSE 0 END) joined,
       (SELECT MIN(p.id) FROM profiles p WHERE p.owner=t.owner AND p.visible=1) owner_profile
       FROM teams t LEFT JOIN team_members m ON m.team=t.id GROUP BY t.id ORDER BY t.id""", uid)
    result["enrollments"] = [r["course"] for r in rows(db, "SELECT course FROM enrollments WHERE user_id=?", uid)]
    result["plans"] = [r["event"] for r in rows(db, "SELECT event FROM plans WHERE user_id=?", uid)]
    result["lessons"] = rows(db, """SELECT l.*,v.at,v.method,h.lesson IS NOT NULL AS history_hidden
       FROM lessons l JOIN enrollments e
       ON l.course=e.course AND e.user_id=? LEFT JOIN visits v ON v.lesson=l.id AND v.user_id=e.user_id
       LEFT JOIN hidden_visits h ON h.lesson=v.lesson AND h.user_id=v.user_id
       ORDER BY l.starts,l.id""", uid)
    result["tasks"] = rows(db, """SELECT t.*,s.status,s.feedback,s.submitted FROM tasks t JOIN enrollments e
       ON t.course=e.course AND e.user_id=? LEFT JOIN submissions s ON s.task=t.id AND s.user_id=e.user_id
       ORDER BY t.due,t.id""", uid)
    result["goals"] = rows(db, "SELECT * FROM goals")
    result["ranking"] = rows(db, """WITH scored AS (
       SELECT u.id, u.login, (SELECT COUNT(*) FROM visits v WHERE v.user_id=u.id)*10
       + (SELECT COUNT(*) FROM submissions s WHERE s.user_id=u.id AND s.status='Принято')*25 AS points,
       (SELECT direction FROM profiles p WHERE p.owner=u.id AND p.visible=1 AND p.direction<>'' ORDER BY id LIMIT 1) direction
       FROM users u WHERE role='student')
       SELECT id,CASE WHEN id=? THEN 'Ты' ELSE 'Участник '||id END AS name,points,direction FROM scored
       WHERE points>0 OR direction IS NOT NULL OR id=? ORDER BY points DESC,id""", uid, uid)
    if user["role"] == "admin":
        result["admin"] = {
            "lessons": rows(db, "SELECT * FROM lessons ORDER BY starts DESC,id"),
            "tasks": rows(db, "SELECT * FROM tasks ORDER BY due,id"),
            "queue": rows(db, """SELECT s.*,'Студент №'||s.user_id AS student,t.title FROM submissions s
                               JOIN tasks t ON t.id=s.task ORDER BY submitted DESC"""),
            "students": rows(db, """SELECT user_id AS id,'Студент №'||user_id AS student,course
                                    FROM enrollments ORDER BY user_id"""),
            "visits": rows(db, """SELECT v.*,'Студент №'||v.user_id AS student,l.title FROM visits v
                                  JOIN lessons l ON l.id=v.lesson ORDER BY v.at DESC"""),
        }
    return result


STUDENT_ACTIONS = {
    "profile": save_profile, "delete-profile": delete_profile, "clear-requests": clear_requests,
    "enroll": enroll, "plan": save_plan, "checkin": checkin, "submit": submit,
    "team": create_team, "request": request_contact, "respond": respond, "visit-history": visit_history,
}
ADMIN_ACTIONS = {
    "new-activity": create_activity,
    "new-lesson": add_lesson, "toggle-lesson": toggle_lesson, "code": issue_code, "mark": mark_visit,
    "new-task": add_task, "review": review, "goal": set_goal, "reset-history": reset_history,
}


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, path, public_url=None, telegram_token=None):
        self.path = path
        self.public_url = public_url
        self.telegram_token = telegram_token
        # Serve the front end that belongs to this process until the next restart.
        self.assets = {url: ((ROOT / name).read_bytes(), kind) for url, (name, kind) in STATIC.items()}
        html, kind = self.assets["/"]
        html = html.replace(b'<html lang="ru">', b'<html lang="ru" data-itam-server="true">', 1)
        if public_url:
            html = externalize_public_images(html, self.assets)
        for endpoint in ("/", "/index.html"):
            self.assets[endpoint] = html, kind
        compressed_html = gzip.compress(html, mtime=0)
        self.gzip_assets = {"/": compressed_html, "/index.html": compressed_html}
        for endpoint in ("/local.js", "/local.css"):
            self.gzip_assets[endpoint] = gzip.compress(self.assets[endpoint][0], mtime=0)
        self.hosts = {f"{address[0]}:{address[1]}"}
        if address[0] == "127.0.0.1":
            self.hosts.add(f"localhost:{address[1]}")
        if public_url:
            self.hosts.add(urlsplit(public_url).netloc)
        self.attempts = {}
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, status=200, cookie=None, kind="application/json; charset=utf-8", gzip_body=None):
        payload = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        use_gzip = gzip_body is not None and self.accepts_gzip()
        if use_gzip:
            payload = gzip_body
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        if gzip_body is not None:
            self.send_header("Vary", "Accept-Encoding")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Cache-Control", "public, max-age=86400, immutable" if kind == "image/webp" else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.server.public_url:
            self.send_header("Strict-Transport-Security", "max-age=3600")
            self.send_header("Referrer-Policy", "no-referrer")
        if cookie is not None:
            name, token, duration = cookie
            options = "SameSite=None; Secure; Partitioned" if self.server.public_url else "SameSite=Strict"
            self.send_header("Set-Cookie", f"{name}={token}; HttpOnly; {options}; Path=/; Max-Age={duration}")
        self.end_headers()
        self.wfile.write(payload)

    def accepts_gzip(self):
        for encoding in self.headers.get("Accept-Encoding", "").split(","):
            name, _, params = encoding.partition(";")
            if name.strip().lower() == "gzip":
                if not params:
                    return True
                key, _, quality = params.partition("=")
                try:
                    return key.strip().lower() == "q" and 0 < float(quality) <= 1
                except ValueError:
                    return False
        return False

    def verify_host(self):
        if self.headers.get("Host") not in self.server.hosts:
            raise Invalid("Недопустимый адрес сайта.", 403)
        protocol = self.headers.get("X-Forwarded-Proto")
        if self.server.public_url and protocol and protocol != "https":
            raise Invalid("Для Telegram нужен HTTPS.", 403)

    def token(self, name):
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return cookie[name].value if name in cookie else ""

    def session_user(self, db, name=None):
        if name is None:
            return self.session_user(db, ADMIN_COOKIE) or self.session_user(db, COOKIE)
        token = self.token(name)
        if not token:
            return None
        user = one(db, """SELECT u.id,u.login,u.role FROM users u JOIN logins s ON s.user_id=u.id
                          WHERE s.token=? AND s.expires>?""", token_hash(token), now())
        if name == ADMIN_COOKIE and user and user["role"] != "admin":
            return None
        return user

    def do_GET(self):
        try:
            self.verify_host()
            path = urlsplit(self.path).path
            if path == "/api/state":
                with database(self.server.path) as db:
                    result = state(db, self.session_user(db))
                auth_mode = "telegram" if self.server.public_url else "guest"
                self.reply({**result, "session_mode": SESSION_MODE, "auth_mode": auth_mode})
            elif path == "/api/catalog":
                with database(self.server.path) as db:
                    result = catalog(db)
                self.reply({"activities": result})
            elif path == "/api/requests":
                with database(self.server.path) as db:
                    user = self.session_user(db)
                    if not user:
                        raise Invalid("Перезагрузи страницу, чтобы восстановить доступ.", 401)
                    result = requests_for(db, user["id"])
                self.reply({"requests": result})
            elif path in self.server.assets:
                body, kind = self.server.assets[path]
                self.reply(body, kind=kind, gzip_body=self.server.gzip_assets.get(path))
            else:
                self.reply({"error": "Страница не найдена."}, 404)
        except Invalid as error:
            self.reply({"error": str(error)}, error.status)

    def do_POST(self):
        try:
            self.verify_host()
            origin = self.headers.get("Origin")
            expected_origin = self.server.public_url or f"http://{self.headers.get('Host')}"
            if (self.server.public_url or origin) and origin != expected_origin:
                raise Invalid("Недопустимый источник запроса.", 403)
            if self.headers.get_content_type() != "application/json":
                raise Invalid("Ожидается JSON.", 415)
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 500000:
                raise Invalid("Запрос пустой или слишком большой.", 413)
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise Invalid("Ожидается объект JSON.")
            path = urlsplit(self.path).path
            if not path.startswith("/api/"):
                raise Invalid("Действие не найдено.", 404)
            action = path.removeprefix("/api/")
            cookie = None
            with database(self.server.path) as db:
                db.execute("BEGIN IMMEDIATE")
                user = self.session_user(db)
                if action == "guest":
                    if self.server.public_url:
                        raise Invalid("Открой «Мой ITAM» через меню Telegram-бота.", 403)
                    if user and user["role"] == "admin":
                        raise Invalid("Выйди из кабинета организатора для режима студента.", 409)
                    if not user:
                        self.limit(action, self.client_address[0], 60, 120)
                        user = add_guest(db)
                        cookie = new_session(db, user, COOKIE, GUEST_LIFE)
                    result = {"id": user["id"], "role": "student"}
                elif action == "telegram":
                    if not self.server.public_url:
                        raise Invalid("В локальном демо используется браузерный сеанс.", 404)
                    identity = telegram_identity(text(data, "init_data", 16000), self.server.telegram_token)
                    user = telegram_user(db, identity)
                    previous = self.session_user(db, COOKIE)
                    if not previous or previous["id"] != user["id"]:
                        cookie = new_session(db, user, COOKIE, GUEST_LIFE)
                    result = user
                elif action == "login":
                    if self.server.public_url and not user:
                        raise Invalid("Сначала открой приложение в Telegram.", 403)
                    login = text(data, "login", 30).lower()
                    password = data.get("password")
                    if not isinstance(password, str) or not 8 <= len(password) <= 128:
                        raise Invalid("Пароль должен содержать 8–128 символов.")
                    self.limit(action, self.client_address[0], 60, 30)
                    account = one(db, "SELECT * FROM users WHERE login=? AND role='admin'", login)
                    salt = account["password"].split(":", 1)[0] if account else "0" * 32
                    digest = password_hash(password, salt)
                    if not account or not hmac.compare_digest(digest, account["password"]):
                        raise Invalid("Неверный логин или пароль организатора.", 401)
                    user = {key: account[key] for key in ("id", "role", "login")}
                    db.execute("DELETE FROM logins WHERE token=?", (token_hash(self.token(ADMIN_COOKIE)),))
                    legacy = self.session_user(db, COOKIE)
                    if legacy and legacy["role"] == "admin":
                        db.execute("DELETE FROM logins WHERE token=?", (token_hash(self.token(COOKIE)),))
                    cookie = new_session(db, user, ADMIN_COOKIE, SESSION_LIFE)
                    result = user
                elif action == "logout":
                    if user and user["role"] == "admin":
                        name = ADMIN_COOKIE if self.session_user(db, ADMIN_COOKIE) else COOKIE
                        db.execute("DELETE FROM logins WHERE token=?", (token_hash(self.token(name)),))
                        cookie = (name, "", 0)
                    result = {}
                elif action == "transfer-profiles":
                    if not user or user["role"] != "admin":
                        raise Invalid("Доступно только организатору.", 403)
                    student = self.session_user(db, COOKIE)
                    if not student or student["role"] != "student":
                        student = add_guest(db)
                        cookie = new_session(db, student, COOKIE, GUEST_LIFE)
                    result = transfer_organizer_profiles(db, user, student)
                else:
                    if not user:
                        raise Invalid("Перезагрузи страницу, чтобы восстановить доступ.", 401)
                    if action in ADMIN_ACTIONS and user["role"] != "admin":
                        raise Invalid("Доступно только администратору.", 403)
                    operation = ADMIN_ACTIONS.get(action) or STUDENT_ACTIONS.get(action)
                    if not operation:
                        raise Invalid("Действие не найдено.", 404)
                    if action == "checkin":
                        self.limit(action, user["id"], PERIOD, 8)
                    result = operation(db, user, data) or {}
            self.reply(result, cookie=cookie)
        except Invalid as error:
            self.reply({"error": str(error)}, error.status)
        except (ValueError, UnicodeError):
            self.reply({"error": "Некорректный запрос."}, 400)
        except sqlite3.IntegrityError:
            self.reply({"error": "Действие конфликтует с сохранёнными данными."}, 409)

    def limit(self, action, actor, length, maximum):
        clock = now()
        hits = self.server.attempts
        for key in [key for key, entry in hits.items() if entry[0] <= clock]:
            del hits[key]
        key = (action, actor)
        until, count = hits.get(key, (clock + length, 0))
        if count >= maximum:
            raise Invalid("Слишком много попыток. Попробуй немного позже.", 429)
        hits[key] = (until, count + 1)


def main():
    parser = argparse.ArgumentParser(description="Локальный сервер «Мой ITAM»")
    parser.add_argument("--db", type=Path, default=ROOT / ".local" / "itam.sqlite3")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--demo", action="store_true", help="Добавить тестового организатора и занятие в пустую базу")
    parser.add_argument("--add-admin", metavar="LOGIN")
    parser.add_argument("--public-url", help="HTTPS-адрес за доверенным обратным прокси")
    args = parser.parse_args()
    token = os.environ.get("BOT_TOKEN")
    if args.public_url:
        url = urlsplit(args.public_url)
        if url.scheme != "https" or not url.hostname or url.username or url.path not in ("", "/") or url.query or url.fragment:
            parser.error("--public-url должен быть HTTPS-адресом без пути.")
        if args.demo or not token or args.db.resolve() in (
            (ROOT / ".local" / "demo.sqlite3").resolve(), (ROOT / ".local" / "itam.sqlite3").resolve()
        ):
            parser.error("Для Telegram укажи BOT_TOKEN и отдельную базу без --demo.")
        args.public_url = f"https://{url.netloc}"
    args.db.parent.mkdir(parents=True, exist_ok=True)
    try:
        with database(args.db) as db:
            bootstrap(db, args.demo)
            if args.public_url and one(db, "SELECT value FROM settings WHERE key='seeded'"):
                parser.error("Тестовая база с демо-паролем не подходит для Telegram.")
            if args.add_admin:
                add_user(db, args.add_admin.lower(), getpass.getpass("Пароль администратора: "), "admin")
                return
    except Invalid as error:
        parser.exit(1, str(error) + "\n")
    with Server(("127.0.0.1", args.port), args.db, args.public_url, token) as server:
        print(f"Мой ITAM: http://127.0.0.1:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
