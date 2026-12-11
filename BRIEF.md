1. Get your personal settings
Download midterm-files.zip (attached below) and unzip it. It contains variant.py and selfcheck.py. In that folder, run:

python3 variant.py <your full matric number>
It prints your student id (last 4 digits), site code, VLAN range, five seed devices, two seed VLANs, and your username and password. Everyone's values are different. The grader works out the same values from your matric number, so use exactly what it prints. You may import variant.py in your server instead of copying the values.

Keep your matric number private. Your API must never return it, and don't put it in a public GitHub repository. Put it in an environment variable (or the private WSGI file) on your host.

2. Host it somewhere free
The service must cost nothing and must be reachable from the public internet until the lecturer has marked it (allow until 14 December). Any language or framework is fine. Suggested hosts:

Host	Notes
PythonAnywhere (free "Beginner" account)	Easiest for Flask. Always on. URL https://<username>.pythonanywhere.com.
Render (free web service)	Deploy from a GitHub repo (it can be private). It sleeps after 15 minutes idle and takes up to a minute to wake: the grader waits 90 seconds. Start command e.g. gunicorn app:app --workers 1.
Not suitable: your laptop, a Codespace or a tunnel (they stop when you close them), and serverless hosts such as Vercel (they don't keep data between requests).

Run exactly one worker process. If your data and tokens live in memory, several workers each hold a different copy, and logins and writes will seem to "disappear".

3. What your API must do
Everything is under the base path /api/v1. Request and response bodies are JSON.

Rules for every response
Header X-Student-Id: <your student id> on every response, errors included.
Successful responses with a body have Content-Type: application/json.
Every error (4xx) has a JSON body {"error": "<a short message>"}.
Identity
Method and path	Response
GET /api/v1/health	200 {"status": "ok"}
GET /api/v1/whoami	200 {"student": "<student id>", "course": "WIC2005", "site": "<site code>"}
GET /api/v1/proof?nonce=<text>	200 {"nonce": "<text>", "proof": "<sha256 hex>"}, where proof = SHA-256 of the string <matric>:<nonce> (your full matric number in capitals, a colon, the nonce exactly as sent). No nonce → 400. The grader sends random nonces.
hashlib.sha256(f"{MATRIC}:{nonce}".encode()).hexdigest()
Login
POST /api/v1/auth/login with body {"username": "...", "password": "..."}:

your credentials from variant.py → 200 {"token": "<any string you generate>", "token_type": "Bearer"}
anything else → 401
Each login gives a new token. Earlier tokens keep working until they expire (see Token lifetime below).

Reading (GET) needs no token. Every write (POST, PATCH, DELETE, reset) needs the header Authorization: Bearer <token>. A missing or unknown token → 401.

Devices
A device is {"name": "...", "role": "...", "ip": "...", "model": "..."}:

name: lowercase letters, digits and -, 3–32 characters
role: one of core, distribution, access, edge, wireless
ip: a valid IPv4 address
model: a string (optional)
Your API starts with your five seed devices.

Method and path	Behaviour
GET /api/v1/devices?limit=&offset=	200 {"items": [...], "total": <all devices>, "limit": L, "offset": O}. Default limit 10, default offset 0. limit outside 1–100 or a negative offset → 400. Keep a stable order (e.g. by name) so pages don't overlap.
GET /api/v1/devices/{name}	200 with the device, or 404
POST /api/v1/devices	201 with the created device. Name already exists → 409. Missing or invalid field, or body not JSON → 400 or 422.
PATCH /api/v1/devices/{name}	Change any of ip, role, model → 200 with the updated device. Unknown → 404. Invalid value → 422.
DELETE /api/v1/devices/{name}	204 with no body. Unknown → 404.
VLANs
A VLAN is {"id": <integer>, "name": "<string>"}. Your API starts with your two seed VLANs.

Method and path	Behaviour
GET /api/v1/vlans	200 {"items": [...], "total": N, "limit": L, "offset": O} (same paging as devices)
POST /api/v1/vlans	201 with the VLAN. id outside your VLAN range → 422. id already exists → 409. Missing or invalid field → 400 or 422.
Reset
POST /api/v1/lab/reset (token required) → 200, and the data is back to exactly your five seed devices and two seed VLANs. The grader calls this before it starts, so leftover test data won't cost you marks.

Production features (Week 7, from the server side)
In Week 7 your client had to cope with these. Now your server provides them.

Idempotency. POST /api/v1/devices accepts an optional Idempotency-Key header. If a request arrives with a key you have already seen in the last 10 minutes, create nothing new: return the same status code and body as the first time.
Rate limit. More than 10 requests in any one second → 429 with a Retry-After header (whole seconds) and the usual JSON error.
Token lifetime. Tokens expire. The default lifetime is up to you, but at least 10 minutes. POST /api/v1/lab/token-ttl with {"seconds": N} (token required) → 200, and from then on a token older than N seconds gets 401.
OpenAPI. GET /api/v1/openapi.json → an OpenAPI 3 document describing your endpoints, like the one you read in Week 7.
4. Check before you submit
python3 selfcheck.py <your matric number> <your base URL>
Run it from your own laptop. It tests only reachability and identity. Test the rest yourself with curl or requests, as you did in Week 7. For example:

TOKEN=$(curl -s -X POST https://you.pythonanywhere.com/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"netops-4207","password":"<yours>"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
curl -i -X POST https://you.pythonanywhere.com/api/v1/devices \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"test-sw99","role":"access","ip":"10.1.2.3"}'
5. How it's marked
After 23:59 the grader calls your API over the public internet and marks it automatically out of 100: roughly 80% for the core API and 20% for the production features. It tests everything in this brief, including invalid input and edge cases, and logs every request and response as evidence. If your API can't be reached, every check fails. Don't change or redeploy your API after 23:59.

An API that answers for someone else's matric number (a shared or copied server) fails and is reported for academic misconduct review.

6. Submit (by 23:59)
On this SpectrumExam assignment, submit all three:

Online text: your base URL, e.g. https://yourname.pythonanywhere.com
File: a .zip of your server source code. It may contain your matric number, as SpectrumExam is private.