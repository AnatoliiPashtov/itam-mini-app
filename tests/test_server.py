import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
