import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from werkzeug.serving import make_server
from runflag.__main__ import create_app

SOURCE = Path(__file__).resolve().parents[1] / "hooks" / "runflag.py"


class HookTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / ("0f" * 16) / "user's files"  # a folder that looks like a destination
        self.home.mkdir(parents=True)
        env = patch.dict(os.environ, RUNFLAG_DB=str(self.home / "test.db"))
        env.start()
        self.addCleanup(env.stop)
        self.key = "test-only-runflag-12345"
        self.app = create_app(self.key)
        self.requests = []

        def capture(environ, start_response):
            self.requests.append(environ["PATH_INFO"])
            return self.app(environ, start_response)
        self.server = make_server("127.0.0.1", 0, capture)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.upper().startswith(("RUNFLAG_", "CLAUDE_", "CODEX_"))}
        self.env.update(USERPROFILE=str(self.home), HOME=str(self.home),
                        CODEX_HOME=str(self.home / ".codex"), CLAUDE_CONFIG_DIR=str(self.home / ".claude"),
                        RUNFLAG_ENDPOINT="http://127.0.0.1:"+str(self.server.server_port),
                        RUNFLAG_API_KEY=self.key)

    def cli(self, *args, ok=True):
        cmd = [sys.executable, "-I", "-S", str(SOURCE), *args]
        p = subprocess.run(cmd, env=self.env, capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(p.returncode == 0, ok, p.stderr)
        self.assertNotIn(self.key.encode(), p.stdout + p.stderr)

    def test_configuration_and_delivery(self):
        for agent, file in (("codex", ".codex/hooks.json"), ("claude-code", ".claude/settings.json")):
            path = self.home / file
            path.parent.mkdir()
            before = {"other": True, "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "keep"}]}]}}
            path.write_text(json.dumps(before))
            self.cli("install", agent, "--dry-run")
            self.assertEqual(json.loads(path.read_bytes()), before)
            self.cli("install", agent, "--profile", "full")
            self.assertIn("SubagentStop", json.loads(path.read_bytes())["hooks"])
            self.cli("install", agent)
            raw = path.read_bytes()
            self.cli("install", agent)
            self.cli("doctor", agent)
            self.assertEqual(raw, path.read_bytes())
            self.assertNotIn(self.key.encode(), raw)
            hooks = json.loads(raw)["hooks"]
            self.assertNotIn("SubagentStop", hooks)
            script = self.home / ".config" / "runflag" / ("runflag-hook-"+agent+".py")
            import hashlib
            tag = hashlib.sha256(self.env["RUNFLAG_ENDPOINT"].encode()).hexdigest()[:32]
            data = json.dumps({"session_id": agent+"-private-session", "turn_id":"123",
                               "prompt":"private-prompt", "tool_input":"private-input",
                               "tool_response":"private-output", "tool_name":"Read"})
            for event in ["UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"]:
                cmd = hooks[event][-1]["hooks"][0]
                if agent == "claude-code":
                    argv = [cmd["command"], *cmd["args"]]
                else:
                    self.assertIn(tag, cmd["command"])
                    argv = [sys.executable, "-I", "-S", str(script), "_emit", agent, event, tag]
                if agent == "codex" and os.name == "nt" and shutil.which("pwsh"):
                    self.assertIn("$si.CreateNoWindow = $true", cmd["command"])
                    argv = ["pwsh", "-NoProfile", "-NonInteractive", "-Command",
                            cmd["command"]]
                r = subprocess.run(argv, input=data.encode(), capture_output=True, env=self.env, timeout=15,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))
            self.assertEqual(self.requests, ["/v1/traces"]*4)
            self.requests.clear()
            response = self.app.test_client().get("/api/turns")
            self.assertEqual(response.status_code, 200)
            self.assertIn(agent.encode(), response.data)
            self.assertNotIn(b"private-", response.data)
            self.cli("test", agent)
            self.assertEqual(self.requests, ["/v1/traces"]*2)
            self.requests.clear()
            self.cli("remove", agent)
            self.assertFalse(script.exists())
            self.assertEqual(json.loads(path.read_bytes()), before)
            self.cli("remove", agent)

    def test_invalid_and_conflict(self):
        path = self.home / ".codex/hooks.json"
        path.parent.mkdir()
        for raw in [b"{", b'{"hooks":{},"hooks":{}}',
                    b'{"hooks":{"Stop":[{"hooks":[{"command":"runflag/live-hook.mjs"}]}]}}']:
            path.write_bytes(raw)
            self.cli("install", "codex", ok=False)
            self.assertEqual(path.read_bytes(), raw)
        path.write_text("{}")
        self.env["RUNFLAG_ENDPOINT"] = "http://example.com"
        self.cli("install", "codex", ok=False)
        self.assertEqual(path.read_text(), "{}")
