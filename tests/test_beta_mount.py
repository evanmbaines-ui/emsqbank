"""HTTP integration checks using two temporary stores and an in-memory socket."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from web import server as main
from web.beta import server as beta


class Socket:
    def __init__(self, raw):
        self.request = io.BytesIO(raw)
        self.response = io.BytesIO()

    def makefile(self, mode, *args):
        assert mode == "rb"
        return self.request

    def sendall(self, data):
        self.response.write(data)


class MountedBeta(unittest.TestCase):
    def setUp(self):
        scope = tempfile.TemporaryDirectory()
        self.addCleanup(scope.cleanup)
        self.root = Path(scope.name)
        self.assertEqual(beta.DATA_ROOT, main.DATA_ROOT / "learner-beta")
        for app, root in [(main, self.root), (beta, self.root / "learner-beta")]:
            changes = {k: root / v.relative_to(app.DATA_ROOT) for k, v in vars(app).items()
                       if isinstance(v, Path) and (v == app.DATA_ROOT or app.DATA_ROOT in v.parents)}
            manager = patch.multiple(app, **changes)
            manager.start()
            self.addCleanup(manager.stop)
            app.ensure_data_root()
            question = app.normalize_question(dict(question_id="case", content_id="1.1.1",
                stem="Sample", options={"A":"First", "B":"Second"}, answer="A",
                citation="Example", rationale="Explanation"), 0, "test")
            app.save_json(app.QUESTION_BANK_FILE, {"questions":{"case":question},"sources":[]})
        main.save_json(main.USERS_FILE, {"users": {"one":{"anonymous_user_id":"first"}}})
        main.save_json(main.SESSIONS_FILE, {"tokens":{"original":{"email_hash":"one"}}})
        main.save_json(main.LEARNER_FILE,{"progress":{"first":{"old":{}}}})
        main.admin_token()
        self.main_files = self.snapshot()

    def snapshot(self):
        return {p.name:p.read_bytes() for p in self.root.iterdir() if p.is_file()}

    def call(self, path, body=None, token=None, admin=None, status=200):
        payload = json.dumps(body).encode() if body is not None else b""
        method = "POST" if body is not None else "GET"
        request = [f"{method} {path} HTTP/1.0", "Host: localhost", "Content-Type: application/json",
                   f"Content-Length: {len(payload)}"]
        if token:
            request.append("Authorization: Bearer " + token)
        if admin:
            request.append("X-Admin-Token: " + admin)
        sock = Socket(("\r\n".join(request)+"\r\n\r\n").encode()+payload)
        with patch.object(main.RequestHandler, "log_message", lambda *a: None):
            main.RequestHandler(sock, ("127.0.0.1", 10000), None)
        head, content = sock.response.getvalue().split(b"\r\n\r\n", 1)
        self.assertEqual(int(head.split()[1]), status, (path,head[:250],content[:80]))
        self.headers = dict(row.split(": ",1) for row in head.decode().splitlines()[1:])
        if "Content-Length" in self.headers:
            self.assertEqual(len(content), int(self.headers["Content-Length"]))
        if "application/json" in self.headers.get("Content-Type",""):
            return json.loads(content)
        return content

    def test_routes(self):
        self.call("/",status=302)
        self.assertEqual(self.headers["Location"],"/web/")
        self.assertIn(b"EMS Board Question Bank",self.call("/web/"))
        self.assertTrue(self.call("/api/health")["ok"])
        self.call("/beta",status=308)
        self.assertEqual(self.headers["Location"],"/beta/")
        self.assertIn(b"/beta/app.js",self.call("/beta/"))
        self.assertIn("noindex",self.headers["X-Robots-Tag"])
        self.assertIn(b"fetch(`/beta/api/",self.call("/beta/app.js?v=test"))
        self.assertNotIn(b"/beta/api/",self.call("/web/app.js"))
        self.assertIn(b".masthead",self.call("/beta/styles.css"))
        self.assertEqual(self.call("/beta/api/health")["site"],"beta")
        for name in ("landing-ambulance-hero.png","emsqbank-logo.png","bamc-fellowship-logo.png"):
            self.assertEqual(self.call("/beta/assets/"+name),self.call("/web/assets/"+name))
        self.assertEqual(beta.password_reset_link("abc").split("#")[0].split("/")[-2],"beta")
        for path in ("/beta/server.py","/web/beta/server.py","/beta/server_data/users.json",
                     "/beta/seed_data/question_bank.json","/web/server_data/learner-beta/question_bank.json"):
            self.call(path,status=404)
        self.assertEqual(self.snapshot(), self.main_files)

    def test_separate_accounts_sessions_grading_and_votes(self):
        self.call("/beta/api/questions",token="original",status=401)
        self.call("/beta/api/admin/summary",token="original",status=401)
        self.call("/api/me",token="original")
        for i in [1,2]:
            credentials={"email":f"pilot{i}@example.invalid","password":"local-test-only"}
            with patch.object(main,"ACCESS_CODES",{"TEST"}):
                self.call("/beta/api/register",credentials,status=403)
                signed=self.call("/beta/api/register",dict(credentials,accessCode="TEST"))
            token=self.call("/beta/api/login",credentials)["token"]
            self.call("/api/me",token=token,status=401)
            self.assertEqual(self.call("/beta/api/me",token=token)["user"],signed["user"])
            result=self.call("/beta/api/questions",token=token)
            self.assertEqual(result["mode"],"beta")
            self.assertFalse(result["progress"])
            q=result["questions"][0]
            self.assertNotIn("answer",q)
            sid=f"study-{i}"
            self.call("/beta/api/learner-session",{"action":"create","session":{"quizSessionId":sid,"questionIds":["case"]}},token)
            details={"recordId":"case","round":q["round"]}
            a=self.call("/beta/api/learner-answer",dict(details,quizSessionId=sid,selected="A"),token)
            self.assertEqual(a["answer"],"A")
            b=self.call("/beta/api/vote",dict(details,choice="nominate",reasons=["other"],note="Example concern"),token)
            self.assertEqual(b["status"], "under_review" if i==2 else "open")
        self.assertFalse(self.call("/beta/api/questions",token=token)["questions"])
        summary=self.call("/beta/api/admin/summary",admin=main.admin_token())
        self.assertEqual(summary["community"]["rounds"][0]["nominations"],2)
        self.assertEqual(self.snapshot(), self.main_files)
