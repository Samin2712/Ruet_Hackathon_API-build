# Night Watch

Night Watch is the fraud rules API for **RUET CSE Fest 2K27 · Byte City · Mission 01**. It accepts one event per request and maintains an isolated, in-memory ledger for each simulated night.

## Run locally

Use Python 3.11 or later. The Render image uses Python 3.12.

```bash
python -m venv .venv
# macOS or Linux
source .venv/bin/activate
# PowerShell
# .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1 --timeout-keep-alive 30
```

Set `ANTHROPIC_API_KEY` in the environment before starting Uvicorn to compile rule texts that are outside the bundled cache. See [.env.example](.env.example) for optional settings. Night 0 and the bundled scenarios run offline.

## API

| Method | Path | Contract |
| --- | --- | --- |
| GET | `/health` | HTTP 200 with `{"status":"ok"}` |
| POST | `/decide` | A single JSON event and its synchronous result. The response is a money decision, an acknowledgement, or a contest error code. |

The [problem statement](problem_set/Night_Watch_Problem_Statement.pdf) defines the event schemas and response codes. The [rule language](problem_set/Night_Watch_Rule_Language.pdf) defines the operators, facts, and 49 history features.

## Architecture

- FastAPI validates the raw request before looking for an existing sequence. The service buffers out-of-order events, expires gaps on the configured timer, and replays the stored response bytes for identical deliveries.
- The condition compiler sends rule text to the Anthropic API. It parses decision, reason, freeze, and stop locally, validates the returned AST, and caches successful compilations by rule text. Event payloads and memo values never go to the model.
- The decision engine evaluates the active rules in sequence order and applies funds checks, hold capacity, freezes, credits, internal transfers, and analyst verdicts. It collects the facts read by every enabled rule.
- Run one Uvicorn worker and one service instance. A process restart clears session state.

## Verify

Run the commands from the repository root with the local API running.

```bash
python -m pytest -q
python tools/replay.py --base-url http://127.0.0.1:8000 problem_set/Night_Watch_Night_0.json "tests/scenarios/*.json"
python tools/load.py --base-url http://127.0.0.1:8000
python tools/judge_check.py --base-url http://127.0.0.1:8000
```

The replay compares status, graded fields, facts, and fixture-marked duplicate response bytes. The load tool runs ten active sessions with one 30-request rush at a time. The `--parallel-rushes` option increases wave overlap.

The independent judge tool calls the two public HTTP endpoints and can target any running build. Add `--waves 20` for more shuffled rushes or `--live-compiler` to check an uncached rule on a server configured with an Anthropic key. Pytest also exercises the SDK over localhost HTTP with a simulated provider.

With an Anthropic key configured, `python tools/golden.py --burst 12` benchmarks uncached translation accuracy and latency. It reports prompt-excluded paraphrases separately.

## Render deployment

Use [render.yaml](render.yaml) and the [Dockerfile](Dockerfile) for the Git-backed deployment. The target is **My Workspace → RUET_AI_HACKATHON**. Connect the pushed build in the existing project environment and ensure the service is assigned there when reviewing the Render plan. The Blueprint specifies a paid `0.5c-512mb` instance in Singapore, one replica, `/health` checks, and auto-deploy disabled. Configure `ANTHROPIC_API_KEY` as a Render secret.

After Render reports the intended commit live, verify `GET /health`, replay all fixtures against the public HTTPS base URL, and run the load tool against the same URL. Record the deployed commit for submission. Keep the submitted deployment unchanged through **14 December 2026 at 22:00 Bangladesh time**. See the [deployment plan](docs/mission1/DEPLOY.md).

## Stack and credits

- [Python](https://www.python.org/), [FastAPI](https://fastapi.tiangolo.com/), and [Uvicorn](https://www.uvicorn.org/) serve the API.
- The [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python) compiles rule conditions with Claude Opus 5.5 and a Claude Sonnet 5.5 retry. The model IDs are configurable.
- [HTTPX](https://www.python-httpx.org/) and [pytest](https://docs.pytest.org/) power replay and tests.
- Claude Code helped create the mission plan. OpenAI Codex implemented and tested the service. The Byte City organizers supplied the specification and Night 0 practice fixture.
