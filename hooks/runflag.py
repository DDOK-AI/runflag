"""RunFlag direct hooks for Codex and Claude Code. Python 3.10+, standard library."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import ssl
import sys
import tempfile
import time
from urllib.parse import urlsplit

AGENTS = ("codex", "claude-code")
TURNS = ("UserPromptSubmit", "Stop")
TOOLS = ("PreToolUse", "PostToolUse")
EXTRA = {
    "codex": ("SubagentStop",),
    "claude-code": ("PostToolUseFailure", "SubagentStart", "SubagentStop"),
}


def destination(url):
    u = urlsplit(url)
    if (not u.hostname or u.username is not None or u.query or u.fragment
            or u.path not in ("", "/", "/v1/traces")
            or not (u.scheme == "https" or (u.scheme == "http" and u.hostname in
                    ("localhost", "127.0.0.1", "::1")))):
        raise ValueError("Set RUNFLAG_ENDPOINT to an HTTPS origin or a loopback URL.")
    return u


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def packet(agent, event, data):
    session = data.get("session_id") or data.get("sessionId")
    if not isinstance(session, str) or not session or event not in TURNS + TOOLS + EXTRA[agent]:
        return
    if event == "Stop" and data.get("fullyIdle") is False:
        return
    phase = "start" if event == TURNS[0] else "stop" if event == "Stop" else "step"
    now = time.time_ns()
    user = os.getenv("RUNFLAG_HOOK_USER") or "local"
    if not re.fullmatch(r"[\w.-]{1,64}", user):
        user = "local"
    attrs = {"session.id": digest(session), "user.id": user,
             "gen_ai.agent.name": agent, "gen_ai.operation.name": "invoke_agent",
             "coding_agent.live": True, "coding_agent.provisional": True,
             "coding_agent.sequence": now // 1_000_000, "coding_agent.phase": phase,
             "langfuse.trace.metadata.complete": phase == "stop"}
    turn = data.get("turn_id")
    if agent == "codex" and isinstance(turn, str) and turn:
        attrs["coding_agent.canonical_id"] = digest("␟".join((agent, attrs["session.id"], turn)))

    def fields(values):
        out = []
        for k, v in values.items():
            kind = {bool: "boolValue", int: "intValue", str: "stringValue"}[type(v)]
            out.append({"key": k, "value": {kind: str(v) if type(v) is int else v}})
        return out

    info = {}
    tool = data.get("tool_name")
    if event in TOOLS + ("PostToolUseFailure",) and isinstance(tool, str) and re.fullmatch(r"[\w.:-]{1,100}", tool):
        info["gen_ai.tool.name"] = tool
    if event == "PostToolUseFailure" or data.get("error"):
        info["error.type"] = "agent_error"
    span = {"traceId": secrets.token_hex(16), "spanId": secrets.token_hex(8),
            "name": agent, "attributes": fields(attrs), "startTimeUnixNano": str(now),
            "events": [{"name": event + (" · " + tool if "gen_ai.tool.name" in info else ""),
                        "timeUnixNano": str(now), "attributes": fields(info)}]}
    if phase == "stop":
        span.update(endTimeUnixNano=str(now), status={"code": 2 if "error.type" in info else 1})
    return {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "runflag.native"}, "spans": [span]}]}]}


def send(body, target):
    u = destination(os.environ.get("RUNFLAG_ENDPOINT", ""))
    if digest(u.geturl().rstrip("/")) != target:
        raise ValueError("Endpoint changed. Review it and reinstall.")
    key = os.environ.get("RUNFLAG_API_KEY")
    if not key:
        raise ValueError("Missing RUNFLAG_API_KEY")
    if u.scheme == "https":
        ctx = ssl.create_default_context(cafile=os.getenv("RUNFLAG_CA_FILE") or None)
        conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=1.2, context=ctx)
    else:
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=1.2)
    try:
        conn.request("POST", "/v1/traces", json.dumps(body).encode(),
                     {"Content-Type": "application/json", "Authorization": "Bearer " + key,
                      "User-Agent": "RunFlag-Hooks/1"})
        status = conn.getresponse().status
        if not 200 <= status < 300:
            raise ValueError(f"Collector returned HTTP {status}")
    finally:
        conn.close()


def dispatch(agent, event, target):
    # A hook can never grant permission, deny a tool, or insert context.
    try:
        if sys.stdin is None or sys.stdin.isatty() or os.getenv("RUNFLAG_HOOKS") == "off":
            return
        raw = sys.stdin.buffer.read(4_194_305)
        if len(raw) > 4_194_304:
            while sys.stdin.buffer.read(65536):
                pass
            return
        body = packet(agent, event, json.loads(raw.decode("utf-8-sig")))
        if body:
            send(body, target)
    except Exception:
        pass


def paths(agent):
    home = Path.home()
    if agent == "codex":
        settings = Path(os.getenv("CODEX_HOME") or home / ".codex") / "hooks.json"
    else:
        settings = Path(os.getenv("CLAUDE_CONFIG_DIR") or home / ".claude") / "settings.json"
    if not settings.is_absolute():
        raise ValueError("Agent configuration directory must be absolute")
    return settings, home / ".config" / "runflag" / ("runflag-hook-" + agent + ".py")


def handler(script, agent, event, target):
    args = ["-I", "-S", str(script), "_emit", agent, event, target]
    exe = sys.executable
    cmd = {"type": "command", "timeout": 10}
    if agent == "claude-code":
        cmd.update(command=Path(exe).as_posix(), args=args)
    elif os.name == "nt":
        # Some PowerShell hosts detach console programs and leave them waiting on
        # an interactive terminal. Pass the original JSON through an explicit pipe.
        import subprocess
        program = exe.replace("'", "''")
        arguments = subprocess.list2cmdline(args).replace("'", "''")
        cmd["command"] = (
            "$si = [System.Diagnostics.ProcessStartInfo]::new(); "
            f"$si.FileName = '{program}'; $si.Arguments = '{arguments}'; "
            "$si.UseShellExecute = $false; $si.CreateNoWindow = $true; "
            "$si.RedirectStandardInput = $true; "
            "$child = [System.Diagnostics.Process]::Start($si); "
            "try { [Console]::OpenStandardInput().CopyTo($child.StandardInput.BaseStream) } "
            "finally { $child.StandardInput.Close(); "
            "if (!$child.WaitForExit(5000)) { $child.Kill() }; $child.Dispose() }"
        )
    else:
        cmd["command"] = shlex.join([exe, *args])
    return cmd


def atomic(path, content):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(content)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("Duplicate JSON keys. Resolve them before installing.")
        result[k] = v
    return result


def configure(agent, action, profile, dry):
    settings, script = paths(agent)
    if settings.is_symlink() or script.is_symlink():
        raise ValueError("Refusing to replace a symbolic link")
    raw = settings.read_bytes() if settings.exists() else None
    config = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique) if raw is not None else {}
    hooks = config.setdefault("hooks", {})
    events = TURNS + (() if profile == "turns" else TOOLS) + (EXTRA[agent] if profile == "full" else ())
    installed = []
    outside = False
    target = None
    if action != "remove":
        target = digest(destination(os.getenv("RUNFLAG_ENDPOINT", "")).geturl().rstrip("/"))
    for event in TURNS + TOOLS + EXTRA[agent]:
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            raise ValueError("Unsupported hook configuration")
        kept = []
        for group in groups:
            original = group.get("hooks", [])
            if not isinstance(original, list):
                raise ValueError("Unsupported hook group")
            others = []
            for item in original:
                args = item.get("args") or []
                text = " ".join([item.get("command", ""), *args])
                if "live-hook.mjs" in text and "runflag" in text.lower():
                    outside = True
                # A folder name can look like a destination too, so every candidate has to rebuild the whole command.
                found = next((d for d in re.findall(r"\b[0-9a-f]{32}\b", text) if item == handler(script, agent, event, d)), None)
                if found:
                    installed.append((event, found))
                else:
                    if script.name in text:
                        raise ValueError("A RunFlag command was edited. Review it manually.")
                    others.append(item)
            if len(others) == len(original):
                kept.append(group)
            elif others:
                kept.append({**group, "hooks": others})
        if action == "install" and event in events:
            kept.append({"hooks": [handler(script, agent, event, target)]})
        if kept:
            hooks[event] = kept
        elif groups:
            hooks.pop(event, None)
    if action == "doctor":
        print(agent, "registered:", ", ".join(e for e, _ in installed) or "none")
        if (not script.exists() or not os.getenv("RUNFLAG_API_KEY") or outside or
                not set(TURNS).issubset(e for e, _ in installed) or
                any(t != target for _, t in installed)):
            raise ValueError("Check installation, endpoint, write key and duplicate senders")
        return
    if action == "install" and outside:
        raise ValueError("An existing RunFlag live hook is present. Keep one sender per agent.")
    print(agent, settings, action, ", ".join(events) if action == "install" else len(installed))
    if dry or (action == "remove" and not installed):
        return
    if action == "install":
        code = Path(__file__).read_bytes()
        if not script.exists() or script.read_bytes() != code:
            atomic(script, code)
    if (settings.read_bytes() if settings.exists() else None) != raw:
        raise ValueError("Agent settings changed during setup. Retry.")
    if raw is not None and config == json.loads(raw.decode("utf-8-sig")):
        return
    atomic(settings, (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode())
    if action == "remove" and script.exists() and script.read_bytes() == Path(__file__).read_bytes():
        script.unlink()


def main():
    p = argparse.ArgumentParser(description="RunFlag user-level agent hooks")
    p.add_argument("action", choices=["install", "doctor", "test", "remove"])
    p.add_argument("agent", choices=AGENTS)
    p.add_argument("--profile", choices=["turns", "tools", "full"], default="tools")
    p.add_argument("--dry-run", action="store_true")
    opt = p.parse_args()
    if opt.action == "test":
        configure(opt.agent, "doctor", opt.profile, True)
        if not opt.dry_run:
            tag = digest(destination(os.environ["RUNFLAG_ENDPOINT"]).geturl().rstrip("/"))
            data = {"session_id": secrets.token_hex(16)}
            for event in TURNS:
                send(packet(opt.agent, event, data), tag)
            print("Collector accepted one synthetic turn.")
    else:
        configure(opt.agent, opt.action, opt.profile, opt.dry_run)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "_emit":
        dispatch(*sys.argv[2:])
    else:
        try:
            main()
        except (ValueError, OSError, TypeError, AttributeError, http.client.HTTPException) as error:
            sys.exit(str(error) if type(error) is ValueError else "Check agent settings, endpoint and network.")
