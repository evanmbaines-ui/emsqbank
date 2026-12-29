"""Exercise HTTP handlers against private temporary data, without a network port."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from web.beta import community, server as app


class CommunityTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        changes = {k: root / p.relative_to(app.DATA_ROOT) for k, p in vars(app).items()
                   if isinstance(p, Path) and (p == app.DATA_ROOT or app.DATA_ROOT in p.parents)}
        manager = patch.multiple(app, **changes)
        manager.start()
        self.addCleanup(manager.stop)
        app.ensure_data_root()
        app.save_json(app.RUNTIME_CONFIG_FILE, {"evaluation_mode": "live"})
        q = app.normalize_question(dict(question_id="sample", stem="Test question", content_id="1.2.1",
            answer="A", options={"A":"Yes", "B":"No"}, rationale="Explanation", citation="Book"), 0, "unit")
        self.bank = {"questions": {k:{**q, "record_id":k, "pool_state":k} for k in app.VALID_POOL_STATES}}
        app.save_json(app.QUESTION_BANK_FILE, self.bank)
        self.users = {str(i): {"anonymous_user_id":f"ANON-{i}", "profile":{}} for i in range(6)}
        app.save_json(app.USERS_FILE, {"users":self.users})
        app.save_json(app.SESSIONS_FILE, {"tokens":{i:{"email_hash":i} for i in self.users}})

    def request(self, path, user=0, data=None, status=200):
        h = object.__new__(app.RequestHandler)
        body = json.dumps(data).encode()
        h.headers = {"Content-Length":str(len(body))}
        if user == "admin":
            h.headers["X-Admin-Token"] = app.admin_token()
        elif user is not None:
            h.headers["Authorization"] = "Bearer "+str(user)
        h.rfile = io.BytesIO(body)
        h.path = "/api/"+path
        h.send_json = lambda value, status=200: setattr(h, "output", (value,status))
        h.log_error = lambda *args: None
        (h.do_POST if data is not None else h.do_GET)()
        result, code = h.output
        self.assertEqual(status, code, (path, str(result)[:160]))
        return result

    def question(self, user=0, rid="voting"):
        return next(q for q in self.request("questions",user)["questions"] if q["record_id"]==rid)

    def answer(self, user, rid="voting", sid="quiz"):
        q = self.question(user,rid)
        self.request("learner-session",user,{"action":"create","session":{
            "quizSessionId":sid,"questionIds":[rid],"answerOrders":{rid:["B","A"]}}})
        data = {"recordId":rid, "quizSessionId":sid, "selected":"B", "round":q["round"]}
        self.request("learner-answer",user,data)
        return data

    def vote(self, user, choice="nominate", rid="voting", sid="quiz"):
        p = self.answer(user,rid,sid)
        return self.request("vote",user,dict(p,choice=choice,reasons=["wrong_key"],note="Recheck page 4."))

    def test_two_of_four_and_restore(self):
        for i,c in enumerate(["keep","keep","nominate","nominate"]):
            result = self.vote(i,c)
            self.assertEqual(result["status"], "open" if i<3 else "under_review")
        self.assertEqual(len(self.request("questions")["questions"]),1)
        r = self.request("admin/summary","admin")["community"]["rounds"][0]
        self.assertEqual((r["total"],r["nominations"],r["status"]),(4,2,"under_review"))
        self.assertNotIn("ANON-", json.dumps(r))
        self.assertEqual(r["reasons"],{"wrong_key":2})
        p = {"recordId":"voting","round":r["round"],"action":"restore","note":"Verified source."}
        self.request("admin/resolve",0,p,401)
        self.request("admin/resolve","admin",p)
        self.request("admin/resolve","admin",p,409)
        self.assertNotEqual(self.question()["round"],r["round"])
        self.request("vote",0,dict(p,choice="keep"),409)
        self.request("vote",0,dict(p,round=self.question()["round"],choice="keep"),403)
        self.assertEqual(self.vote(0, sid="again")["status"], "open")
        rows = app.community_export()["rounds"]
        self.assertEqual(len(rows),2)
        self.assertEqual({r["status"] for r in rows},{"open","restored"})
        self.assertEqual(len(self.request("questions")["contributions"]),2)

    def test_two_of_five_and_three_of_six(self):
        for i,c in enumerate(["keep"]*3+["nominate"]*2):
            self.assertEqual(self.vote(i,c)["status"],"open")
        self.assertEqual(self.vote(5)["status"],"under_review")
        self.assertIn("under_review",app.lifecycle_registry_export()["pool_counts"])
        self.assertEqual(app.llm_feedback_export()["community"]["rounds"][0]["total"],6)

    def test_single_duplicate_and_retirement(self):
        self.assertEqual(self.vote(0,rid="accepted")["status"],"open")
        p = self.answer(0,"accepted","again")
        self.request("vote",0,dict(p,choice="keep"),409)
        self.assertEqual(self.vote(1,rid="accepted")["status"],"under_review")
        self.request("admin/resolve","admin",dict(p,action="retire",note="Replacing it."))
        self.assertEqual(app.community_export()["rounds"][0]["status"],"retired")
        self.assertEqual(len(self.request("questions")["questions"]),1)
        self.assertEqual(len(self.request("questions")["progress"]["accepted"]["history"]),2)
        self.assertEqual(app.load_json(app.QUESTION_BANK_FILE,{}),self.bank)

    def test_auth_evidence_and_validation(self):
        self.request("questions",None,status=401)
        self.request("admin/export-community",0,status=401)
        self.request("review",0,{},404)
        self.request("learner-flag",0,{},404)
        q = self.question()
        for k in ("answer","citation","rationale","votes","decision_reason"):
            self.assertNotIn(k,q)
        self.request("vote",0,{"recordId":"voting","round":q["round"],"choice":"keep"},403)
        p = self.answer(0)
        self.request("learner-answer",0,p,409)
        for changes in ({},{"choice":"unknown"},{"choice":"nominate","note":"some text"},
                        {"choice":"nominate","reasons":["wrong_key"],"note":"  "},
                        {"choice":"nominate","reasons":["bad_flag"],"note":"hello"}):
            self.request("vote",0,dict(p,**changes),400)
        self.assertEqual(self.question()["answer"],"A")
        self.assertEqual(self.request("questions",1)["contributions"],[])
        self.request("learner-session",0,{"action":"create","session":{"id":"x","questionIds":["retired"]}},409)
        self.assertFalse(app.COMMUNITY_FILE.exists())

    def test_concurrent_and_stale_requests(self):
        data = [self.answer(i) for i in range(3)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda i:self.request("vote",i,
                dict(data[i],choice="nominate",reasons=["other"],note="Needs work.")),[0,1]))
        self.assertEqual({v["status"] for v in results},{"open","under_review"})
        self.request("vote",2,dict(data[2],choice="keep"),409)
        self.assertEqual(app.community_export()["rounds"][0]["total"],2)

    def test_legacy_data_and_modes(self):
        app.save_json(app.REVIEWS_FILE,{"reviews":{"voting":{"ANON-0":{"verdict":"reject"}}}})
        app.save_json(app.LEARNER_FLAGS_FILE,{"flags":{"voting":{"ANON-0":{"comments":"Old note"}}}})
        before=[p.read_bytes() for p in (app.REVIEWS_FILE,app.LEARNER_FLAGS_FILE)]
        self.assertEqual(self.vote(0)["status"],"open")
        self.assertIn("Old note",json.dumps(app.llm_feedback_export()))
        self.assertEqual(before,[p.read_bytes() for p in (app.REVIEWS_FILE,app.LEARNER_FLAGS_FILE)])
        app.set_runtime_evaluation_mode("sandbox")
        self.assertFalse(app.community_export()["rounds"])
        self.vote(1,sid="beta")
        self.vote(2,sid="beta")
        app.set_runtime_evaluation_mode("live")
        self.assertEqual(app.community_export()["rounds"][0]["total"],1)
        self.assertEqual(len(self.request("questions")["questions"]),2)
        self.assertNotIn("Recheck",json.dumps(self.request("questions",3)))

    def test_source_revision_separates_feedback(self):
        self.vote(0)
        old=self.question()
        self.bank["questions"]["voting"]["citation"]="Revised edition"
        app.save_json(app.QUESTION_BANK_FILE,self.bank)
        self.assertNotEqual(old["round"],self.question()["round"])
        self.assertNotIn("answer",self.question())
        self.assertEqual(app.community_export()["rounds"][0]["status"],"superseded")
        self.assertEqual(self.vote(1)["status"],"open")

    def test_static_routes_and_corruption(self):
        h=object.__new__(app.RequestHandler)
        errors=[]
        h.send_error=errors.append
        for path in ("/web/server_data/users.json","/web/server.py","/web/seed_data/question_bank.json","/.git/config"):
            h.serve_static(path)
        self.assertEqual(errors,[404]*4)
        app.COMMUNITY_FILE.write_text("{")
        with self.assertRaises(ValueError):
            app.study_payload("ANON-0")
        self.assertEqual(app.COMMUNITY_FILE.read_text(),"{")


    def test_registration_existing_access_and_password_recovery(self):
        creds={"email":"someone@example.invalid","password":"practice-user"}
        with patch.object(app,"ACCESS_CODES",{"DEMO"}):
            self.request("register",None,creds,403)
            registered=self.request("register",None,dict(creds,accessCode="DEMO"))
        token=registered["token"]
        self.assertEqual(self.request("me",token)["user"]["profile"]["previousBoard"],"")
        self.vote(token)
        login=self.request("login",None,creds)
        self.assertEqual(len(self.request("questions",login["token"])["contributions"]),1)
        app.set_runtime_evaluation_mode("sandbox")
        result=self.request("request-password-reset",None,{"email":creds["email"]})
        changed=self.request("reset-password",None,{"resetCode":result["resetCode"],"password":"another-test-password"})
        self.request("me",token,status=401)
        self.assertEqual(changed["user"]["anonymousUserId"],registered["user"]["anonymousUserId"])
        app.set_runtime_evaluation_mode("live")
        self.assertEqual(len(self.request("questions",changed["token"])["contributions"]),1)

    def test_inline_import_lineage_and_source_corrections(self):
        item={"question_id":"new","content_id":"2.1","stem":"Question","options":{"A":"one","B":"two"},
              "answer":"B","rationale":"Explanation","citation":"Original","coverage_tags":{"primary":"2.1"}}
        body={"questions":[item],"sourceLabel":"demo","batchId":"test","activate":True}
        self.request("admin/import-questions",0,body,401)
        self.assertEqual(self.request("admin/import-questions","admin",body)["added"],1)
        self.vote(0,rid="new")
        self.vote(1,rid="new")
        item["citation"]="Corrected"
        body["batchId"]="v2"
        revision=self.request("admin/import-questions","admin",body)
        self.assertEqual(revision["revised_as_new_records"],1)
        self.assertNotEqual(revision["records"][0]["record_id"],"new")
        body["batchId"]="v3"
        self.assertEqual(self.request("admin/import-questions","admin",body)["skipped"],1)
        report=self.request("admin/export-llm-feedback","admin")
        self.assertEqual(report["community"]["rounds"][0]["question"]["citation"],"Original")
        revised=next(q for q in report["items"] if q["citation"]=="Corrected")
        self.assertEqual(revised["community"]["total"],0)
        self.assertEqual(revised["coverage_tags"]["primary"],"2.1")

    def test_prior_sessions_and_withdrawn_question(self):
        self.request("learner-session",0,{"action":"create","session":{"id":"stale","questionIds":["voting","accepted"]}})
        old=self.question()
        self.vote(1)
        self.vote(2)
        self.request("learner-answer",0,dict(recordId="voting",round=old["round"],selected="A",quizSessionId="stale"),409)
        self.request("learner-session",0,{"action":"pause","quizSessionId":"stale"})
        self.request("learner-session",0,{"action":"resume","quizSessionId":"stale"})
        self.request("learner-answer",0,dict(recordId="accepted",round=self.question(rid="accepted")["round"],
                                             selected="A",quizSessionId="stale"))
        summary=self.request("learner-session",0,{"action":"finish","quizSessionId":"stale"})["session"]
        self.assertEqual((summary["answeredCount"],summary["correctCount"]),(1,1))
        self.request("learner-session",0,{"action":"resume","quizSessionId":"stale"},409)
        self.assertEqual(len(self.request("questions",0)["contributions"]),0)

    def test_one_of_two_and_export_permissions(self):
        self.vote(0)
        self.vote(1,"keep")
        self.assertEqual(self.question()["record_id"],"voting")
        self.assertTrue(community.can_shuffle({"options":{"A":"yes","B":"no"},"rationale":"This one."}))
        self.assertFalse(community.can_shuffle({"rationale":"Both A and B."}))
        for path in ("summary","export-community","export-lifecycle","export-llm-feedback",
                     "export-generation-feedback","export-publication","export-concepts"):
            self.request("admin/"+path,0,status=401)
            json.dumps(self.request("admin/"+path,"admin"))

    def test_concurrent_duplicate_only_counts_once(self):
        data=dict(self.answer(0),choice="nominate",note="Check source",reasons=["other"])
        def attempt(_):
            try:
                with app.DATA_LOCK:
                    app.record_ballot("ANON-0",data)
                return 200
            except community.Problem as e:
                return e.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt,[1,2])),[200,409])
        self.assertEqual(app.community_export()["rounds"][0]["total"],1)


if __name__ == "__main__":
    unittest.main()
