#!/usr/bin/env python3
"""WIC2005 mid-semester test: check that the lecturer can reach your API and that it is yours.

    python3 selfcheck.py <your full matric number> <your base URL>
    python3 selfcheck.py 22004207 https://yourname.pythonanywhere.com

Put variant.py in the same folder. This checks ONLY the first part of the marking: that your API
answers from the internet, sends your X-Student-Id header, and passes /whoami and /proof. It
does NOT check the inventory, login, VLAN or reset endpoints: test those yourself with curl or
requests against spec. Run it from your own laptop (not from inside your host), so it goes over
the public internet the way the grader will. Uses only the Python standard library.
"""
import json
import secrets
import sys
import time
import urllib.error
import urllib.request

from variant import proof, variant


def get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "wic2005-midterm-selfcheck"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")
    except Exception as e:
        return None, {}, f"{type(e).__name__}: {e}"


def as_json(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__.split("\n\n")[1])
    matric, url = sys.argv[1], sys.argv[2].strip().rstrip("/")
    if url.endswith("/api/v1"):
        url = url[: -len("/api/v1")]
    base = url + "/api/v1"
    v = variant(matric)
    print(f"Your student id is {v['student']}, site {v['site']}, VLANs {v['vlan_range'][0]}-{v['vlan_range'][1]}")
    print(f"Checking {base} ...\n")

    ok = True

    def report(passed, name, detail=""):
        nonlocal ok
        ok &= passed
        print(f"  {'PASS' if passed else 'FAIL'}  {name}{'' if passed or not detail else '  -> ' + detail}")

    start = time.time()
    status, headers, text = get(base + "/health", timeout=90)
    took = time.time() - start
    report(status == 200 and (as_json(text) or {}).get("status") == "ok", "GET /health -> 200 {\"status\": \"ok\"}",
           f"HTTP {status}: {text[:150]}")
    if took > 20:
        print(f"        (took {took:.0f}s: your host was probably asleep; the grader waits up to 90s)")
    sid = {k.lower(): val for k, val in headers.items()}.get("x-student-id")
    report(sid == v["student"], f"X-Student-Id: {v['student']} header", f"got {sid!r}")

    status, _, text = get(base + "/whoami")
    body = as_json(text) or {}
    want = {"student": v["student"], "course": "WIC2005", "site": v["site"]}
    report(status == 200 and all(body.get(k) == val for k, val in want.items()), "GET /whoami",
           f"want {want}, got HTTP {status} {text[:150]}")

    nonce = secrets.token_hex(6)
    status, _, text = get(f"{base}/proof?nonce={nonce}")
    body = as_json(text) or {}
    report(status == 200 and body.get("proof") == proof(matric, nonce), "GET /proof?nonce=...",
           f"want proof {proof(matric, nonce)[:16]}..., got HTTP {status} {text[:150]}")

    print("\nAll reachability and identity checks pass. Now test the rest of the spec yourself."
          if ok else "\nFix the FAIL lines above before you submit.")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
