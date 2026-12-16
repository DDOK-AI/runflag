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
