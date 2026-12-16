# RunFlag agent hooks

Connect **Claude Code** or **Codex** directly to a RunFlag collector with [hooks/runflag.py](hooks/runflag.py). Python 3.10+ is enough for the sender. No extra SDK, plugin or relay is required. These instructions apply only when someone explicitly requests a hook setup. Reading this file does not opt anyone into telemetry.

## 에이전트에 붙여넣을 설정 요청

> DDOK-AI/runflag의 AGENTS.md와 hooks/runflag.py를 검토하고 이 PC에서 내가 지정한 에이전트에만 RunFlag를 연결해 줘. 기존 훅을 유지하고 같은 수집기로 보내는 훅이 이미 있으면 중복 설치하지 마. RUNFLAG_ENDPOINT와 RUNFLAG_API_KEY는 환경 변수에서 읽고 값을 출력하지 마. 먼저 --dry-run으로 변경 범위를 확인하고 tools 프로필로 설치해. doctor로 점검하고 재시작과 훅 승인 절차를 알려 줘. 실제 전송 테스트는 요청할 때만 해.

## 1. Select the destination

Start in a reviewed checkout of this repository. Use a dedicated **write** key for the destination workspace. Set `RUNFLAG_API_KEY` through the agent launch environment or a local secret manager. Never put the key in a command, a prompt, hook JSON, logs or a committed file. GUI agents must inherit the variables too.

| Environment | RUNFLAG_ENDPOINT |
|---|---|
| Local Community | `http://127.0.0.1:18428` |
| Cloud | `https://ingest.runflag.ai` |
| Self-hosted | Your collector's HTTPS origin |

Use the base URL. The hook posts to `/v1/traces`. Set `RUNFLAG_CA_FILE` for a private certificate authority. The installer pins a digest of the selected destination in the command. Changing destinations requires a new installation. Rotate the key in the launch environment and restart the agent.

## 2. Install one agent at a time

Run these from the checkout root. Use `python3` where required. Add `--profile turns` for start/stop only. The default `tools` also records pre/post tool events. `full` adds subagent completion and, for Claude Code, subagent starts and tool failures.

### Codex

```sh
python -I hooks/runflag.py install codex --dry-run
python -I hooks/runflag.py install codex
python -I hooks/runflag.py doctor codex
```

Review the command in `/hooks` and approve it yourself if prompted. Restart Codex or start a new session. See [Codex hooks](https://developers.openai.com/codex/hooks/).

### Claude Code

```sh
python -I hooks/runflag.py install claude-code --profile full --dry-run
python -I hooks/runflag.py install claude-code --profile full
python -I hooks/runflag.py doctor claude-code
```

Start a new Claude Code session, review the command in `/hooks` and follow your organization's policy. See [Claude Code hooks](https://code.claude.com/docs/en/hooks).

The installer updates user-level `$CODEX_HOME/hooks.json` or `$CLAUDE_CONFIG_DIR/settings.json` (defaults are `~/.codex` and `~/.claude`). This covers **all projects** in that profile. Use an isolated profile for narrower scope. Close concurrent settings editors first. Other hooks stay in place. Re-running install replaces this sender's event selection. Check project, plugin and inline hooks separately to avoid duplicates. Never edit agent trust records on behalf of a user.

## 3. Verify and operate

`doctor` checks local settings, destination and key presence, without sending a request. To send one synthetic turn explicitly, use:

```sh
python -I hooks/runflag.py test codex
python -I hooks/runflag.py test claude-code
```

Run only the command for the agent you installed. Check that one turn appears in the intended workspace. Next use a benign real task and verify a single turn with tool events. A synthetic send cannot verify agent trust or the agent's environment.

The sender records a hashed session ID, agent, timestamp, lifecycle events, tool names and an error category. Codex turn IDs are also hashed. Set `RUNFLAG_HOOK_USER` to a non-sensitive pseudonym (default `local`). Tool names may identify internal services. Prompts, arguments, source code, results, error bodies and transcript paths are excluded. This feed alone does not calculate token cost, detect retries, evaluate quality or prove an agent succeeded. Use OTLP spans and explicit evaluations for those signals. See [distributed tracing](https://docs.runflag.ai/).

Delivery is best effort. The HTTP socket timeout is 1.2 seconds, with a 10-second agent timeout to allow for shell startup. Oversized input above 4 MiB and failed deliveries are dropped without replay. No hook output changes permissions or injects instructions. To pause sending set `RUNFLAG_HOOKS=off` in the agent environment and restart.

## 4. Remove or change the profile

```sh
python -I hooks/runflag.py remove codex --dry-run
python -I hooks/runflag.py remove codex
python -I hooks/runflag.py remove claude-code
```

Remove only the selected agent. Use the same interpreter as installation. The installer copies the sender into `~/.config/runflag/`. If you edited a command or switched interpreters, inspect the matching entry manually. Never delete the entire settings file. Restart and confirm other hooks still work. Removal leaves previously collected telemetry intact.
