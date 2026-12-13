import hmac
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

import server


class StudyAndCommunityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = self.enterContext(server.database(Path(temporary.name) / "test.sqlite3"))
        server.bootstrap(self.db)
        self.admin = server.add_user(self.db, "organizer", "administrator", "admin")
        self.student = server.add_user(self.db, "student", "student-pass", "student")
        self.peer = server.add_user(self.db, "another", "another-pass", "student")

    def profile(self, user, name, contact, visible=True):
        return server.save_profile(self.db, user, {
            "name": name, "contact": contact, "skills": "Python", "role": "Разработчик",
            "direction": "Программирование", "visible": visible, "dating": visible,
        })["id"]

    def test_expiring_qr_and_code_and_awards(self):
        server.enroll(self.db, self.student, {"course": "python"})
        server.enroll(self.db, self.peer, {"course": "python"})
        server.add_lesson(self.db, self.admin, {"course": "python", "title": "Урок", "starts": 100})
        server.toggle_lesson(self.db, self.admin, {"lesson": 1, "open": True})
        with patch.object(server, "now", return_value=100):
            code, qr = server.credentials(self.db, 1, 100 // server.PERIOD)
            issued = server.issue_code(self.db, self.admin, {"lesson": 1})
            self.assertEqual(issued["expires"], 120)
            self.assertEqual(issued["code"], code)
            self.assertTrue(issued["qr"].startswith("data:image/svg+xml;base64,"))
            server.checkin(self.db, self.student, {"lesson": 1, "value": qr})
            self.assertEqual(server.checkin(self.db, self.student, {"lesson": 1, "value": code})["message"],
                             "Посещение уже подтверждено.")
        with patch.object(server, "now", return_value=120):
            for expired in (code, qr):
                with self.assertRaises(server.Invalid):
                    server.checkin(self.db, self.peer, {"lesson": 1, "value": expired})
            fresh = server.issue_code(self.db, self.admin, {"lesson": 1})["code"]
            self.assertNotEqual(fresh, code)
            server.checkin(self.db, self.peer, {"lesson": 1, "value": fresh})
        server.add_task(self.db, self.admin, {
            "course": "python", "title": "Домашняя работа", "instructions": "Текст", "due": 100,
        })
        server.submit(self.db, self.student, {"task": 1, "answer": "Решение"})
        with self.assertRaises(server.Invalid):
            server.submit(self.db, self.student, {"task": 1, "answer": "Дубликат"})
        review = {"task": 1, "student": self.student["id"], "status": "Требует исправления"}
        server.review(self.db, self.admin, review)
        server.submit(self.db, self.student, {"task": 1, "answer": "Исправлено"})
        review["status"] = "Принято"
        server.review(self.db, self.admin, review)
        server.review(self.db, self.admin, review)
        result = server.state(self.db, self.student)
        self.assertEqual(result["tasks"][0]["status"], "Принято")
        self.assertEqual([x["points"] for x in result["ranking"] if x["id"] == self.student["id"]], [35])
        self.assertEqual(len(result["lessons"]), 1)

    def test_consent_privacy_and_team(self):
        self_id = self.profile(self.student, "Моя анкета", "@my_contact")
        peer_id = self.profile(self.peer, "Напарник", "@peer_contact")
        self.profile(self.peer, "Скрытая анкета", "@private", visible=False)
        directory = server.state(self.db, self.student)["directory"]
        self.assertEqual([profile["id"] for profile in directory], [peer_id])
        self.assertNotIn("contact", directory[0])
        server.request_contact(self.db, self.student, {
            "sender_profile": self_id, "receiver_profile": peer_id, "mode": "dating",
        })
        self.assertEqual(server.state(self.db, self.student)["requests"][0]["contact"], "")
        with self.assertRaises(server.Invalid):
            server.respond(self.db, self.student, {"id": 1, "decision": "accepted"})
        server.respond(self.db, self.peer, {"id": 1, "decision": "accepted"})
        self.assertEqual(server.state(self.db, self.student)["requests"][0]["contact"], "@peer_contact")
        server.respond(self.db, self.peer, {"id": 1, "decision": "withdrawn"})
        self.assertEqual(server.state(self.db, self.student)["requests"][0]["contact"], "")
        server.create_team(self.db, self.peer, {"event": "hackathon", "title": "ITAM", "looking_for": "Дизайнер"})
        server.request_contact(self.db, self.student, {
            "sender_profile": self_id, "receiver_profile": peer_id, "mode": "join", "team": 1,
        })
        server.respond(self.db, self.peer, {"id": 2, "decision": "accepted"})
        self.assertEqual(server.state(self.db, self.student)["teams"][0]["members"], 2)

    def test_request_history_is_personal_and_profile_deletion_closes_requests(self):
        source = self.profile(self.student, "Моя анкета", "@my_contact")
        target = self.profile(self.peer, "Напарник", "@peer_contact")
        details = {"sender_profile": source, "receiver_profile": target, "mode": "contact"}
        server.request_contact(self.db, self.student, details)
        incoming = server.requests_for(self.db, self.peer["id"])
        self.assertEqual(incoming[0]["sender"], self.student["id"])
        self.assertEqual(incoming[0]["status"], "pending")
        server.clear_requests(self.db, self.peer, {})
        self.assertEqual(server.requests_for(self.db, self.peer["id"]), incoming)

        server.respond(self.db, self.peer, {"id": incoming[0]["id"], "decision": "declined"})
        server.clear_requests(self.db, self.peer, {})
        self.assertEqual(server.requests_for(self.db, self.peer["id"]), [])
        self.assertEqual(server.requests_for(self.db, self.student["id"])[0]["status"], "declined")

        server.request_contact(self.db, self.student, details)
        with self.assertRaises(server.Invalid):
            server.delete_profile(self.db, self.peer, {"id": source})
        server.delete_profile(self.db, self.student, {"id": source})
        self.assertEqual(server.state(self.db, self.student)["profiles"], [])
        self.assertEqual(server.state(self.db, self.peer)["directory"], [])
        closed = server.requests_for(self.db, self.peer["id"])[0]
        self.assertEqual((closed["peer"], closed["status"], closed["contact"]), ("Удалённая анкета", "withdrawn", ""))

    def test_move_organizer_profile_without_changing_request_participants(self):
        movable = self.profile(self.admin, "Анкета без запросов", "")
        linked = self.profile(self.admin, "Анкета с запросом", "")
        receiver = self.profile(self.peer, "Напарник", "")
        server.request_contact(self.db, self.admin, {
            "sender_profile": linked, "receiver_profile": receiver, "mode": "contact",
        })
        server.transfer_organizer_profiles(self.db, self.admin, self.student)
        self.assertEqual([p["id"] for p in server.state(self.db, self.student)["profiles"]], [movable])
        self.assertEqual([p["id"] for p in server.state(self.db, self.admin)["profiles"]], [linked])
        self.assertEqual(server.requests_for(self.db, self.peer["id"])[0]["sender"], self.admin["id"])
        with self.assertRaises(server.Invalid):
            server.transfer_organizer_profiles(self.db, self.admin, self.student)

    def test_legacy_import_preserves_multiple_owned_profiles(self):
        import_data = {"legacy": "old-id", "name": "Старая анкета", "direction": ""}
        first = server.save_profile(self.db, self.student, import_data)
        self.assertEqual(server.save_profile(self.db, self.student, import_data), first)
        other = self.profile(self.student, "Вторая анкета", "")
        self.assertNotEqual(first["id"], other)
        self.assertEqual(len(server.state(self.db, self.student)["profiles"]), 2)
        with self.assertRaises(server.Invalid):
            server.save_profile(self.db, self.peer, {"id": first["id"], "name": "Чужая", "direction": ""})

    def test_guest_has_no_password_and_can_save_studies(self):
        guest = server.add_guest(self.db)
        another = server.add_guest(self.db)
        server.enroll(self.db, guest, {"course": "python"})
        self.assertNotEqual(guest["id"], another["id"])
        self.assertEqual(self.db.execute("SELECT password FROM users WHERE id=?", (guest["id"],)).fetchone()[0], "")
        self.assertEqual(server.state(self.db, guest)["user"], guest)
        self.assertEqual(server.state(self.db, guest)["enrollments"], ["python"])
        self.assertEqual(server.state(self.db, another)["enrollments"], [])

    def test_telegram_signed_session_and_device_independent_identity(self):
        token = "test-token"
        data = {"auth_date": "1000", "signature": "sample", "user": '{"id":12345}'}
        secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
        canonical = "\n".join(f"{key}={value}" for key, value in sorted(data.items())).encode()
        data["hash"] = hmac.digest(secret, canonical, "sha256").hex()
        signed = urlencode(data)
        with patch.object(server, "now", return_value=1010):
            telegram_id = server.telegram_identity(signed, token)
            self.assertEqual(telegram_id, 12345)
            with self.assertRaises(server.Invalid):
                server.telegram_identity(urlencode({**data, "user": '{"id":54321}'}), token)
            with self.assertRaises(server.Invalid):
                server.telegram_identity(signed + "&auth_date=1000", token)
        with patch.object(server, "now", return_value=1601):
            with self.assertRaises(server.Invalid):
                server.telegram_identity(signed, token)
        first = server.telegram_user(self.db, telegram_id)
        server.enroll(self.db, first, {"course": "python"})
        second = server.telegram_user(self.db, telegram_id)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(server.state(self.db, second)["enrollments"], ["python"])

    def test_created_activities_are_usable_from_student_and_organizer_flows(self):
        fields = {"title": "Новая активность", "description": "Описание", "room": "Б-401"}
        course = server.create_activity(self.db, self.admin, {
            **fields, "kind": "course", "schedule": "Среда, 18:00",
        })["id"]
        event = server.create_activity(self.db, self.admin, {
            **fields, "kind": "event", "starts": 1800000000,
        })["id"]
        server.enroll(self.db, self.student, {"course": course})
        server.save_plan(self.db, self.student, {"event": event, "saved": True})
        server.add_lesson(self.db, self.admin, {"course": course, "title": "Занятие", "starts": 1800000000})
        server.add_task(self.db, self.admin, {
            "course": course, "title": "Задание", "instructions": "Инструкция", "due": 1800001000,
        })
        server.set_goal(self.db, self.admin, {"course": course, "visits": 1, "tasks": 1})
        result = server.state(self.db, self.student)
        self.assertEqual([(item["id"], item["kind"]) for item in result["catalog"]], [(course, "course"), (event, "event")])
        self.assertEqual(result["enrollments"], [course])
        self.assertEqual(result["plans"], [event])
        self.assertEqual(result["lessons"][0]["course"], course)
        self.assertEqual(result["tasks"][0]["course"], course)
        self.assertEqual(result["goals"][0]["course"], course)
        with self.assertRaises(server.Invalid):
            server.enroll(self.db, self.student, {"course": event})

    def test_history_clear_affects_only_existing_entries_and_can_be_reversed(self):
        for student in (self.student, self.peer):
            server.enroll(self.db, student, {"course": "python"})
        for label in ("Первое", "Второе"):
            server.add_lesson(self.db, self.admin, {"course": "python", "title": label, "starts": 100})
        for student in (self.student, self.peer):
            server.mark_visit(self.db, self.admin, {"lesson": 1, "student": student["id"]})
        server.visit_history(self.db, self.student, {"hidden": True})
        server.mark_visit(self.db, self.admin, {"lesson": 2, "student": self.student["id"]})
        result = server.state(self.db, self.student)
        self.assertEqual([lesson["history_hidden"] for lesson in result["lessons"]], [1, 0])
        self.assertEqual(server.state(self.db, self.peer)["lessons"][0]["history_hidden"], 0)
        self.assertEqual(len(server.state(self.db, self.admin)["admin"]["visits"]), 3)
        self.assertEqual(next(p["points"] for p in result["ranking"] if p["id"] == self.student["id"]), 20)
        server.visit_history(self.db, self.student, {"hidden": False})
        self.assertEqual([x["history_hidden"] for x in server.state(self.db, self.student)["lessons"]], [0, 0])

    def test_organizer_reset_is_explicit_and_isolated_by_section(self):
        server.enroll(self.db, self.student, {"course": "python"})
        server.add_lesson(self.db, self.admin, {"course": "python", "title": "Урок", "starts": 100})
        server.toggle_lesson(self.db, self.admin, {"lesson": 1, "open": True})
        server.mark_visit(self.db, self.admin, {"lesson": 1, "student": self.student["id"]})
        server.visit_history(self.db, self.student, {"hidden": True})
        server.add_task(self.db, self.admin, {
            "course": "python", "title": "Практика", "instructions": "Инструкция", "due": 200,
        })
        server.submit(self.db, self.student, {"task": 1, "answer": "Решение"})
        server.set_goal(self.db, self.admin, {"course": "python", "visits": 1, "tasks": 1})
        server.create_activity(self.db, self.admin, {
            "kind": "course", "title": "Курс", "description": "Описание", "schedule": "Среда", "room": "Б-401",
        })
        self.profile(self.student, "Моя анкета", "")

        with self.assertRaises(server.Invalid):
            server.reset_history(self.db, self.admin, {"sections": ["summary"]})
        with self.assertRaises(server.Invalid):
            server.reset_history(self.db, self.admin, {"sections": ["visits", "unknown"], "confirmed": True})
        self.assertEqual(len(server.state(self.db, self.admin)["admin"]["visits"]), 1)

        server.reset_history(self.db, self.admin, {"sections": ["visits"], "confirmed": True})
        result = server.state(self.db, self.admin)
        self.assertEqual(result["admin"]["visits"], [])
        self.assertEqual(result["admin"]["lessons"], [])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM hidden_visits").fetchone()[0], 0)
        self.assertEqual(len(result["admin"]["queue"]), 1)
        server.add_lesson(self.db, self.admin, {"course": "python", "title": "Новое занятие", "starts": 120})
        new_lesson = server.state(self.db, self.admin)["admin"]["lessons"][0]["id"]
        self.assertGreater(new_lesson, 1)
        server.toggle_lesson(self.db, self.admin, {"lesson": new_lesson, "open": True})

        server.reset_history(self.db, self.admin, {"sections": ["summary"], "confirmed": True})
        result = server.state(self.db, self.admin)
        self.assertEqual(result["admin"]["students"], [])
        self.assertEqual(result["admin"]["queue"], [])
        self.assertEqual(len(result["admin"]["tasks"]), 1)
        self.assertEqual(len(result["goals"]), 1)
        self.assertEqual(result["admin"]["lessons"][0]["checkin_open"], 0)

        server.reset_history(self.db, self.admin, {"sections": ["tasks", "certificates"], "confirmed": True})
        result = server.state(self.db, self.admin)
        self.assertEqual(result["admin"]["tasks"], [])
        self.assertEqual(result["goals"], [])
        self.assertEqual(len(result["catalog"]), 1)
        self.assertEqual(len(result["admin"]["lessons"]), 1)
        self.assertEqual(len(server.state(self.db, self.student)["profiles"]), 1)


if __name__ == "__main__":
    unittest.main()
