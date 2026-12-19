import os
import tempfile
import unittest
from unittest.mock import patch
from runflag import Client
from runflag.__main__ import create_app


class CommunityTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        env = patch.dict(os.environ, RUNFLAG_DB=work.name+"/test.db")
        env.start()
        self.addCleanup(env.stop)
        self.key = "local-test-key-00001"
        self.http = create_app(self.key).test_client()

    def test_local(self):
        self.assertEqual(self.http.post("/v1/traces", json={}).status_code, 401)
        self.assertEqual(self.http.get("/api/turns", headers={"Origin":"https://example.org"}).status_code,403)
        for path in ["billing","deployments","organization","console"]:
            self.assertEqual(self.http.get("/api/"+path).status_code,404)

    def test_roundtrip(self):
        packets=[]
        client=Client("http://localhost:18428",self.key)
        def collect(span,harness):
            packets.append({"resourceSpans":[{"scopeSpans":[{"spans":[dict(span)]}]}]})
        client._send=collect
        with client.turn("hello",session_id="s",user_id="local") as t:
            t.log("ok")
        self.assertTrue(packets)
        for payload in packets:
            r=self.http.post("/v1/traces",json=payload,headers={"Authorization":"Bearer "+self.key})
            self.assertEqual(r.status_code,200,r.data)
        for section in ["turns","sessions","users","analytics","batches","evaluations","activity","active","reports","prices","turns/"+t.trace_id,"insights?session_id=s"]:
            with self.subTest(section=section):
                res=self.http.get("/api/"+section)
                self.assertEqual(res.status_code,200,res.data[:200])
        self.assertEqual(self.http.post("/api/evaluations",json={"trace_id":t.trace_id,"name":"quality","score":1}).status_code,200)

    def test_project_isolation(self):
        post = lambda body,headers={}: self.http.post("/api/projects",json=body,headers=headers)
        project = post({"action":"create","name":"Search"}).json["id"]
        scope = {"X-RunFlag-Workspace":project}
        self.assertEqual(post({"action":"create","name":"Search"}).status_code,409)
        self.assertEqual(self.http.get("/api/turns",headers={"X-RunFlag-Workspace":"missing"}).status_code,404)
        key = post({"action":"issue","id":project},scope).json["value"]
        self.assertNotIn(key, self.http.get("/api/projects").text)
        self.assertEqual(post({"action":"issue","id":project},scope).status_code,409)
        packets=[]
        client=Client("http://localhost:18428",key)
        client._send=lambda span,harness: packets.append({"resourceSpans":[{"scopeSpans":[{"spans":[dict(span)]}]}]})
        with client.turn("project",session_id="s",user_id="test") as t:
            t.log("ok")
        auth={"Authorization":"Bearer "+key}
        for payload in packets:
            self.assertEqual(self.http.post("/v1/traces",json=payload,headers=auth).status_code,200)
        path="/api/turns/"+t.trace_id
        self.assertEqual(self.http.get(path,headers=scope).status_code,200)
        self.assertEqual(self.http.get(path).status_code,404)
        self.assertEqual(post({"action":"revoke","id":project},scope).status_code,200)
        self.assertEqual(self.http.post("/v1/traces",json={},headers=auth).status_code,401)
        self.assertEqual(self.http.get(path,headers=scope).status_code,200)

    def test_shared_config(self):
        with patch.dict(os.environ, RUNFLAG_PUBLIC_URL="https://traces.example.org", RUNFLAG_PROXY_SECRET=""):
            for mode in ("local", "proxy", "unknown"):
                with self.assertRaises(ValueError):
                    create_app(self.key, mode)

    def test_sso_proxy(self):
        url = "https://traces.example.org"
        with patch.dict(os.environ, RUNFLAG_PUBLIC_URL=url, RUNFLAG_PROXY_SECRET="p"*32):
            app = create_app(self.key, "proxy").test_client()
            h = {"X-RunFlag-User":"test"}
            self.assertEqual(app.get("/api/health",base_url=url,headers=h).status_code,403)
            h["X-RunFlag-Proxy"] = "p"*32
            self.assertEqual(app.get("/api/health",base_url=url,headers=h).status_code,200)
            self.assertEqual(app.get("/api/health",base_url=url,headers={**h,"Origin":"https://other.test"}).status_code,403)
            self.assertEqual(app.post("/api/prices",base_url=url,headers=h).status_code,403)
            self.assertEqual(app.post("/v1/traces",base_url=url,headers=h).status_code,401)

    def test_password(self):
        import json
        from pathlib import Path
        from werkzeug.security import generate_password_hash
        url = "https://traces.example.org"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"users.json"
            p.write_text(json.dumps({"reader":generate_password_hash("test-password")}))
            with patch.dict(os.environ, RUNFLAG_PUBLIC_URL=url, RUNFLAG_USERS_FILE=str(p)):
                app = create_app(self.key, "password").test_client()
                self.assertEqual(app.get("/api/health",base_url=url).status_code,401)
                self.assertEqual(app.get("/api/health",base_url=url,auth=("reader","bad")).status_code,401)
                self.assertEqual(app.get("/api/health",base_url=url,auth=("reader","test-password")).status_code,200)
