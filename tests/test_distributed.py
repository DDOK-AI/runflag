"""Exercise W3C propagation across independent providers and an ASGI boundary."""
import os
import tempfile
import unittest
from unittest.mock import patch

from runflag import Client, register


class DistributedTrace(unittest.IsolatedAsyncioTestCase):
    async def test_remote_parent(self):
        try:
            import httpx
            from fastapi import FastAPI, Request
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
            from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
            from opentelemetry.sdk.trace import TracerProvider
        except ImportError:
            self.skipTest("Install fastapi, httpx and runflag[http]")
        from runflag.__main__ import create_app
        spans = []
        key = "test-only-local-key"
        client = Client("http://localhost:18428", key)
        client._send = lambda span, service: spans.append(dict(span))
        providers = [TracerProvider(), TracerProvider()]
        for name, provider in zip(("gateway", "worker"), providers):
            self.addCleanup(provider.shutdown)
            tracker = register("otel", scope="process", client=client, harness=name,
                               tracer_provider=provider, session_id=name, user_id="test")
            self.addCleanup(tracker.close)
        worker = FastAPI()
        FastAPIInstrumentor.instrument_app(worker, tracer_provider=providers[1],
                                           exclude_spans=["receive", "send"])

        @worker.api_route("/agent/{item}", methods=["GET", "POST"])
        async def route(request: Request):
            with providers[1].get_tracer("remote").start_as_current_span("tool"):
                return {"propagated": "traceparent" in request.headers}

        transport = httpx.ASGITransport(app=worker)
        async with httpx.AsyncClient(transport=transport, base_url="http://worker") as remote:
            HTTPXClientInstrumentor.instrument_client(remote, tracer_provider=providers[0])
            for method in ("GET", "POST"):
                spans.clear()
                with providers[0].get_tracer("api").start_as_current_span("entry"):
                    res = await remote.request(method, "/agent/secret-value?token=never-export")
                    self.assertTrue(res.json()["propagated"])
                finished = [s for s in spans if "endTimeUnixNano" in s]
                self.assertEqual(len(finished), 4)
                self.assertEqual(len({s["traceId"] for s in finished}), 1)
                self.assertEqual(finished[0]["name"], "tool")
                self.assertEqual(finished[1]["name"], method + " /agent/{item}")
                for child, parent in zip(finished, finished[1:]):
                    self.assertEqual(child["parentSpanId"], parent["spanId"])
                self.assertNotIn("never-export", str(spans))
                self.assertNotIn("secret-value", str(spans))
                with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, RUNFLAG_DB=d+"/test.db"):
                    http = create_app(key).test_client()
                    for span in finished:  # children arrive before the root
                        body = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
                        r = http.post("/v1/traces", json=body, headers={"Authorization":"Bearer "+key})
                        self.assertEqual(r.status_code, 200, r.data)
                    data = http.get("/api/turns/" + finished[0]["traceId"]).get_json()
                    for span in finished:
                        self.assertIn(span["spanId"], str(data))
