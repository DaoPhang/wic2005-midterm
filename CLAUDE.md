# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

WIC2005 midterm: a Flask REST API under `/api/v1`, graded automatically over the public internet. **BRIEF.md is the source of truth for the spec. Re-read it before you change behaviour.** It's kept **local only**: untracked and in `.gitignore`, so never `git add` it. It's still visible in commits pushed before `1f7e4fe`. Don't invent endpoints it doesn't list.

Hosted on PythonAnywhere (free tier, account already exists) with one worker, deployed by `git clone`/`git pull` from the user's GitHub repo and then reloading the web app. MATRIC is set on the host (WSGI file or `.env`), never in the repo. The host must stay reachable until 14 December.

Endpoint map (details in BRIEF.md §3):
- Identity: `GET health`, `whoami`, `proof?nonce=` (missing nonce → 400; echo `nonce` in the response).
- `POST auth/login` → `{"token", "token_type": "Bearer"}`. Each login gives a new token, and earlier tokens stay valid until they expire.
- Devices: `GET/POST devices`, `GET/PATCH/DELETE devices/{name}`.
- VLANs: `GET/POST vlans` (id must be inside `vlan_range` or it gets 422).
- Lab: `POST lab/reset` (back to exactly the seeds), `POST lab/token-ttl {"seconds": N}`.
- `GET openapi.json` returns an OpenAPI 3 document.
- GETs need no token. Every write needs `Authorization: Bearer`.
- List endpoints return `{items, total, limit, offset}`. Default limit is 10; limit outside 1–100 or a negative offset gets 400. Order is stable (devices sorted by name).
- Production features (~20% of the marks):
  - `Idempotency-Key` on `POST devices` replays the first status and body for 10 minutes.
  - More than 10 requests in any one second gets 429 with an integer `Retry-After`.
  - Token TTL defaults to at least 10 minutes. `token-ttl` applies to tokens that already exist.

The grader runs after 23:59, tests invalid input and edge cases, and calls `lab/reset` first. Never break existing tokens on reset; the grader reuses its token afterwards.

Decided by the user (don't re-ask):
- Rate limit: one **global** 1-second sliding window across all paths and clients. More than 10 requests gets 429 with `Retry-After`. Requests that get 429 don't count toward the window.
- Token TTL defaults to **3600 s**. `lab/token-ttl` applies to tokens that already exist: a token whose age is greater than N gets 401.
- `lab/reset` restores **deep copies** of the seeds from `variant()`, clears the idempotency cache, and sets TTL back to 3600. Tokens survive it.
- Idempotency: the key is checked after auth. Cache entries live for 10 minutes, and a repeated key replays **whatever** the first response was (201 or 4xx), even if the body differs.
- PATCH: `{}` or a body with only unknown fields gets 422. A `name` that differs from the current one gets 422; the same name is ignored.
- Login: a non-JSON body, missing fields or wrong types all get 401.
- `proof?nonce=` with an empty value gets 400.
- A device created without `model` has no `model` key. `model`, when given, must be a string.
- Unknown extra fields in POST bodies are ignored.
- VLAN `name` must be a non-empty string. VLAN `id` must be a real integer: bool or float gets 422.
- `token-ttl` seconds must be an integer ≥ 1, otherwise 422.
- The app refuses to start if MATRIC is unset or has fewer than 4 digits, and doesn't echo the value.
- Tests use a fake clock (`app.clock`) and a test-only `RATE_LIMIT_PER_SECOND` config setting. Production uses 10.
- `openapi.json` is OpenAPI **3.0**, with full path keys (`/api/v1/devices`) and `servers: [{"url": "/"}]`.
- Token expiry is worked out fresh on every request as `(now - issued_at) > current_ttl`, and tokens are never deleted. A later TTL increase or a reset makes an older token valid again. This reverses an earlier "delete on expiry" decision.

Further decisions are recorded in README.md under "Spec decisions".

`variant.py` and `selfcheck.py` come from the lecturer. Don't edit them: the grader derives the expected values with the same code.
- `variant(matric)` returns `student`, `course`, `site`, `vlan_range`, `devices` (5 seeds), `vlans` (2 seeds), `username`, `password`.
- `proof(matric, nonce)` is the exact value `GET /api/v1/proof?nonce=...` must return in `"proof"`.
- Its docstring says `STUDENT_MATRIC`. This project uses **`MATRIC`** instead.
- `selfcheck.py` only covers `/health` (`{"status": "ok"}`), the `X-Student-Id` header, `/whoami` (`student`, `course`, `site`) and `/proof`. Inventory, login, VLAN and reset endpoints are not checked by it. The grader waits up to 90 s for a cold host.

## Hard rules

- The matric number is read only from env var `MATRIC` (uppercased). Never hardcode, print, log, or return it from any endpoint, error message or OpenAPI doc, and never write it in a tracked file. Never ask the user to paste it into chat. `/proof` returns only the hash.
- The repo is on GitHub and **public** (the user's choice). PythonAnywhere clones it over HTTPS with no token. Before any commit, check that no tracked file contains the matric or credentials (see Commands). `.env`, the WSGI file, `venv/`, `__pycache__/` and `submission.zip` must be in `.gitignore`. Commit when it makes sense, but **push only when the user says so**.
- Get every per-student value (student id, site, VLAN range, seed devices/VLANs, username/password) by importing `variant.py`. Never copy them by hand or write them into README or tests. Tests compute expected values from `variant()`.
- In-memory state sits behind a `threading.Lock`. Run exactly one worker process.
- Every response, errors included (404, 405, 429, 500), carries the `X-Student-Id` header. Every 4xx/5xx body is JSON `{"error": "..."}`; Flask's HTML error pages must never appear. A 204 has no body. In practice: an `after_request` hook sets the header, and `errorhandler(HTTPException)` plus `errorhandler(Exception)` return JSON.
- Write endpoints check in this order: rate limit (429) → auth (401) → resource lookup (404) → body validation (400 for non-JSON, 422 for invalid fields) → conflict (409).

## Layout

`app.py` (the whole API), `variant.py`, `selfcheck.py`, `requirements.txt`, `tests/test_api.py`, `smoke_remote.py` (end-to-end check of the deployed URL beyond what selfcheck covers), `README.md` (also the public description of the API, since the brief isn't in the repo; keep its Endpoints table in sync), `BRIEF.md` (local only).

## Commands (Windows / PowerShell)

```powershell
pip install -r requirements.txt
$env:MATRIC="..."; python app.py          # the user runs this; Claude never fills in the value
pytest -q                                 # tests set a dummy MATRIC and reset rate-limiter/state between tests
pytest -q tests/test_api.py -k <name>     # single test
python selfcheck.py <matric> <url>        # the user runs this (needs the real matric)
python smoke_remote.py <url>                # creds from MATRIC env via variant.py, or --username/--password
```

`smoke_remote.py` changes live data. It paces itself to 5 requests per second except for the deliberate 12-request burst, and always ends with token-ttl 3600 plus lab/reset. Gotcha: setting the TTL below a token's current age expires that token immediately, so use a freshly issued token for TTL tests.

Secret check before committing. It lists file names only, so nothing secret gets printed. It needs `MATRIC` set in the shell; if it isn't, ask the user to run the check with `!`:

```powershell
git grep -l -i -F --cached -e $env:MATRIC
git grep -l -F --cached -e (python -c "import os,variant;print(variant.variant(os.environ['MATRIC'])['password'])")
```

Both must print nothing. If `MATRIC` isn't set in Claude's shell, fall back to listing every 4+ digit run in staged files and accounting for each one. Then ask the user to run the exact check before any push:

```bash
git grep --cached -o -I -E '[0-9]{4,}' | sort -u
```

Known innocent hits: `2005` (course), `4207`/`22004207` (the lecturer's example), `2099123` (the dummy test matric in `tests/conftest.py`), and IPs, VLAN ids and model numbers in tests and `variant.py`.

The local venv is `venv/`: run tools as `.\venv\Scripts\python -m pytest -q`. The system Python has no Flask.

## Workflow

- After any change to `app.py`, run `pytest -q` and fix failures before saying it's done.
- **When anything is unclear, ask the user before proceeding. Don't decide silently.** This covers a gap in the brief, a choice not settled above, or anything risky. Ask with a recommended option (the safest reading). Once they answer, record the decision in README.md under **"Spec decisions"**, and add it to CLAUDE.md if it's a standing rule.
- Keep this file current. When something new about the project is learned or decided, update CLAUDE.md in the same step.
- Deadline: **23:59 MYT on 2026-12-11**. No pushes or redeploys after that.
