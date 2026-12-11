# WIC2005 midterm: network inventory API

A Flask REST API under `/api/v1`, built to the spec in [BRIEF.md](BRIEF.md). Every per-student value
(student id, site, VLAN range, seed devices and VLANs, login) is derived at runtime from the `MATRIC`
environment variable via `variant.py`. None of them is stored in this repository.

## Run locally (Windows PowerShell)

```powershell
python -m venv venv
.\venv\Scripts\pip install -r requirements.txt
$env:MATRIC="<your matric>"; .\venv\Scripts\python app.py   # http://127.0.0.1:5000/api/v1/health
.\venv\Scripts\python -m pytest -q                            # tests use a made-up matric
```

The app refuses to start if `MATRIC` is unset. State is in memory, so run **exactly one worker process**.

## Deploy (PythonAnywhere)

`git clone` the repo, create a virtualenv with `requirements.txt`, and point the web app's WSGI file at
`app.py`. Set the matric in the WSGI file. That file lives on the host and is never committed:

```python
import os, sys
os.environ["MATRIC"] = "<your matric>"
sys.path.insert(0, "/home/<username>/<repo-folder>")
from app import app as application
```

To update, `git pull` and reload the web app. Then check from your laptop with
`python selfcheck.py <matric> <url>`.

## Spec decisions

These are the places where the brief left room for interpretation, and how this API resolves them.

| Topic | Decision |
|---|---|
| Write check order | Rate limit (429) → token (401) → resource lookup (404) → body is a JSON object (400) → field validation (422) → conflict (409). |
| Errors | Every 4xx/5xx, including 404/405/429/500 from the framework, is JSON `{"error": "..."}` and carries `X-Student-Id`. A 405 also carries `Allow`. A 500 never shows internals. |
| Rate limit | One **global** sliding 1-second window over all paths and clients. The 11th request inside any 1 s gets 429 with `Retry-After` in whole seconds (at least 1). Requests that got 429 don't count, so a client is never locked out longer than the window. |
| Login | Wrong or missing credentials, wrong JSON types, and a non-JSON body all get 401 ("anything else → 401"). The response also includes `expires_in` (current TTL). |
| Tokens | `Authorization: Bearer <token>`, scheme case-insensitive. Default TTL is 3600 s. A token is valid while its age ≤ TTL. `lab/token-ttl` changes the TTL for existing tokens too. Expiry is worked out fresh on every request as `(now - issued_at) > current TTL` ("a token older than N seconds gets 401", read literally). Nothing is deleted, so a later TTL increase or a reset makes an older token valid again. |
| `lab/token-ttl` | `seconds` must be an integer ≥ 1 (bool, float and string get 422). A non-object body gets 400. |
| `lab/reset` | Restores deep copies of the five seed devices and two seed VLANs, clears the idempotency cache, and sets the TTL back to 3600 s. Issued tokens stay valid, because the grader reuses its token after reset. |
| `/proof` | A missing **or empty** `nonce` gets 400. The response echoes `nonce`. |
| Request bodies | Parsed as JSON whatever the `Content-Type`. Unparseable JSON or a JSON value that isn't an object (array, string, number, null) gets 400. Missing or invalid fields get 422. Unknown extra fields are ignored. |
| Device fields | `name` matches `^[a-z0-9-]{3,32}$`. `role` is one of the five roles. `ip` is a strict dotted-quad IPv4 string (no leading zeros, whitespace or CIDR). `model`, if present, must be a string (`null` gets 422). A device created without `model` has no `model` key. |
| PATCH | Accepts `ip`, `role`, `model`. A `name` different from the path name gets 422 (rename not allowed); the same name is ignored. A body with none of the three fields (`{}`, or unknown fields only) gets 422. Validation is all-or-nothing: an invalid field means nothing changes. |
| DELETE | 204 with an empty body and no `Content-Type`. |
| VLANs | `id` must be a JSON integer (bool, float or numeric string gets 422) inside the VLAN range, otherwise 422. `name` must be a non-empty string. An existing id gets 409. |
| Paging | `limit` is an integer 1–100 (default 10) and `offset` an integer ≥ 0 (default 0), written as plain digits. Anything else (`0`, `101`, `-1`, `abc`, `1.5`, empty) gets 400. An offset past the end returns empty `items` with the real `total`. Devices are sorted by name and VLANs by id. |
| Idempotency | `Idempotency-Key` on `POST /devices`, checked **after** the token. Within 10 minutes of the first use, the same key replays the first status and body exactly, whether 201 or 4xx, even if the new body differs, and creates nothing. The replay adds `Idempotent-Replayed: true`. A blank key is ignored. |
| OpenAPI | `GET /api/v1/openapi.json` returns OpenAPI 3.0.3 with full path keys (`/api/v1/...`) and `servers: [{"url": "/"}]`. |

## AI Declaration

*UM Appendix 2(b): AI Use Declaration Form for Assessments (Students)*

| Field | |
|---|---|
| Semester/Session | 2026/2027 Semester 1 |
| Student's Name | Dao Phang |
| Matric Number | (provided in the SpectrumExam submission) |
| Programme Name | Bachelor of Computer Science (Computer System and Network) |
| Course Code & Name | WIC2005 Programmable Network |
| Assignment/Assessment Title | Mid-Term – Network Inventory REST API |

- [x] I declare that part of this assignment submission contains contributions from AI software. This use is within the acceptable use set out in the Declaration Form for the Use of AI in T&L Activities [Appendix 2(a)] and in the briefing or assignment guidelines, and is consistent with good academic practice. The content can still be considered my own work. I understand that as long as my use falls under "acceptable use" as defined in the assessment guidelines, this declaration has no direct impact on the grade awarded.
- [ ] I declare that no AI software was used in completing this assignment.

I acknowledge the use of software as follows:

| No. | Item                    | Usage                                                                                                                                                                                                         | Level   |
| --- | ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------- |
| 1   | Claude Code (Anthropic) | Generating app.py, tests/, smoke\_remote.py, README and deployment steps; the student reviewed spec decisions (changed token-expiry behaviour), deployed, and verified with selfcheck.py and smoke\_remote.py | Level 3 |

Levels follow the UM AI policy: Level 1 Minimal, Level 2 Limited, Level 3 Open use, Level 4 Integrated.
