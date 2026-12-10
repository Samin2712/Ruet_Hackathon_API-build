# DEPLOY & SUBMIT

## 1. Hard requirements
- A public **HTTPS** base URL. Not localhost, not an expiring tunnel (ngrok/cloudflared quick tunnels are rejected).
- **Exactly one instance, one uvicorn worker.** State is in memory. No autoscaling, no replicas, no zero-downtime "blue/green" that runs two copies.
- **Always on**: no sleeping or scale-to-zero. A cold start is forgiven only before the first night (90 s). After that, every request must answer within 8 s.
- **Online and UNCHANGED from submission until 14 Dec 2026, 22:00 BST** (Rulebook §3.1). Changing the deployment after the deadline sets the score to zero.
  - Turn off auto-deploy-on-push right after the final deploy.
  - No commits to the deployed branch after 22:00 on 10 Dec.
- The LLM key and credits must last until 14 Dec. Set a spend alert. Most nights hit the cache, so cost is small.

## 2. Hosting choice (decide at 19:30; the team picks — D-8)
Any host that gives an always-on single container with HTTPS works. Options, in order of preference:
1. **Railway / Render (paid "starter" instance) / Fly.io (1 machine, `auto_stop_machines = false`, `min_machines_running = 1`)**: Docker or a Python buildpack, HTTPS included.
2. A small VPS (e.g. a technical-partner credit, if offered) with Caddy for automatic HTTPS in front of uvicorn.
3. Render **free** sleeps after 15 min idle. **Do not use it** unless an external pinger hits /health every 5 min, and even then it's risky.

Start command (every option):
```
uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --timeout-keep-alive 30
```
Env vars: `ANTHROPIC_API_KEY`, `COMPILER_MODEL` (default claude-opus-5-5), `COMPILER_RETRY_MODEL`, `LLM_MAX_CONCURRENCY=12`, `COMBINE_STRATEGY=severity`, `LOG_LEVEL=info`. Never commit `.env`.

Region: pick one close to the grader if known (Asia/Singapore is a safe guess for a Bangladesh grader), and close to the Anthropic API.

## 3. Deploy early
- **By 19:45**, deploy the P0 skeleton (`/health` + an ACK-everything `/decide`) to flush out hosting problems early.
- Redeploy at each phase milestone, and re-run `replay.py` against the deployed URL each time.

## 4. Logging (helps the explanation video and debugging)
One JSON line per request: session_id, seq, type, status, decision, latency_ms, and whether it was waiting on a gap. Log the compile results (rule id, cache hit/miss, latency, CROSSCHECK_FAIL). Never log secrets.

## 5. Submission checklist (form closes at 22:00 BST, 10 Dec; aim for 21:45)
- [ ] Final deploy done at or before 21:30 (code freeze). Auto-deploy disabled.
- [ ] `replay.py` on the deployed URL: all PASS.
- [ ] `/health` returns `{"status":"ok"}`.
- [ ] Repo public, or shared with the organizers. The README has:
  - setup & run
  - tech stack
  - **AI tools used** (Claude Code, Codex, and the Claude API model used for rule compilation)
  - credits for every library (FastAPI, uvicorn, anthropic, pytest, …)
- [ ] **Commit hash of the deployed version** noted (`git rev-parse HEAD`) and entered in the form.
- [ ] **Explanation video** recorded (3–5 min: architecture, ordering engine, ledger, compiler + cache + cross-checks, testing). It is only a tie-breaker, so keep it simple and record it during 21:30–21:50 while the deployment is frozen.
- [ ] Form submitted: base URL + GitHub repo + video link.
- [ ] Uptime monitor (e.g. UptimeRobot, 5-min /health) running until 14 Dec 22:00, with alerts to the team's phones. If it goes down: **restart only, never redeploy changed code.**
