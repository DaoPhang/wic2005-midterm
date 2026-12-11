#!/usr/bin/env python3
"""End-to-end smoke test of the DEPLOYED API: everything selfcheck.py does not cover.

    python smoke_remote.py https://<username>.pythonanywhere.com
    python smoke_remote.py <url> --username netops-XXXX --password <password>

Credentials come from --username/--password, or else from variant.py using the MATRIC environment
variable. The matric, password and tokens are never printed. The script changes data on the
server. At the end it always sets the token TTL back to 3600 s and calls lab/reset.
It paces its own requests so it never trips the 10-requests-per-second limit except during the
deliberate burst test. Run it from your laptop so it goes over the public internet.
"""
import argparse
import os
import re
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

DEFAULT_TTL = 3600
MIN_GAP = 0.2  # seconds between request starts (5/s, half the limit)


class Api:
    def __init__(self, base):
        self.base = base
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "wic2005-midterm-smoke"
        self.last = 0.0

    def call(self, method, path, token=None, timeout=30, retry_429=True, **kw):
        wait = self.last + MIN_GAP - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last = time.monotonic()
        headers = dict(kw.pop("headers", {}) or {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        r = self.session.request(method, self.base + path, headers=headers, timeout=timeout, **kw)
        if r.status_code == 429 and retry_429:  # something else hit the limit: back off once
            print(f"        (unexpected 429 on {method} {path}; retrying after Retry-After)")
            time.sleep(int(r.headers.get("Retry-After", "1")) + 0.5)
            return self.call(method, path, token, timeout, retry_429=False, headers=headers, **kw)
        return r


class Report:
    def __init__(self):
        self.failed = 0
        self.passed = 0

    def check(self, passed, name, detail=""):
        if passed:
            self.passed += 1
        else:
            self.failed += 1
        print(f"  {'PASS' if passed else 'FAIL'}  {name}{'' if passed or not detail else '  -> ' + detail}")
        return passed


def body(r):
    try:
        return r.json()
    except ValueError:
        return None


def short(r):
    return f"HTTP {r.status_code} {r.text[:150]!r}"


def credentials(args):
    if args.username and args.password:
        return args.username, args.password, None
    if os.environ.get("MATRIC"):
        from variant import variant
        v = variant(os.environ["MATRIC"])
        return v["username"], v["password"], v
    sys.exit("Give --username and --password, or set the MATRIC environment variable.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("base_url")
    ap.add_argument("--username")
    ap.add_argument("--password")
    args = ap.parse_args()

    url = args.base_url.strip().rstrip("/")
    if url.endswith("/api/v1"):
        url = url[: -len("/api/v1")]
    api, rep = Api(url + "/api/v1"), Report()
    check = rep.check
    username, password, v = credentials(args)
    print(f"Smoke-testing {api.base} as {username}\n")

    def is_error(r, status):
        b = body(r)
        return (r.status_code == status and isinstance(b, dict) and isinstance(b.get("error"), str)
                and "x-student-id" in {k.lower() for k in r.headers})

    token = None
    try:
        # ------------------------------------------------ identity
        print("Identity and errors")
        r = api.call("GET", "/health", timeout=90)
        check(r.status_code == 200 and body(r) == {"status": "ok"}, "GET /health", short(r))
        sid = r.headers.get("X-Student-Id")
        if v:
            check(sid == v["student"], "X-Student-Id matches variant.py", f"got {sid!r}")
        r = api.call("GET", "/whoami")
        check(r.status_code == 200 and (body(r) or {}).get("student") == sid
              and (body(r) or {}).get("course") == "WIC2005", "GET /whoami agrees with header", short(r))
        nonce = secrets.token_hex(6)
        r = api.call("GET", "/proof", params={"nonce": nonce})
        b = body(r) or {}
        ok = r.status_code == 200 and b.get("nonce") == nonce and bool(re.fullmatch(r"[0-9a-f]{64}", str(b.get("proof"))))
        if v and ok:
            from variant import proof
            ok = b["proof"] == proof(os.environ["MATRIC"], nonce)
        check(ok, "GET /proof?nonce=..." + (" (value verified)" if v else " (shape only, no MATRIC)"), short(r))
        check(is_error(api.call("GET", "/proof"), 400), "GET /proof without nonce -> 400 JSON")
        check(is_error(api.call("GET", "/no-such-path"), 404), "unknown path -> 404 JSON + header")
        r = api.call("PUT", "/devices")
        check(is_error(r, 405), "PUT /devices -> 405 JSON + header", short(r))
        r = api.call("GET", "/openapi.json")
        check(r.status_code == 200 and str((body(r) or {}).get("openapi", "")).startswith("3"),
              "GET /openapi.json is OpenAPI 3", short(r))

        # ------------------------------------------------ auth
        print("\nAuth")
        check(is_error(api.call("POST", "/auth/login", json={"username": username, "password": password + "x"}), 401),
              "wrong password -> 401")
        r = api.call("POST", "/auth/login", json={"username": username, "password": password})
        token = (body(r) or {}).get("token")
        if not check(r.status_code == 200 and token and (body(r) or {}).get("token_type") == "Bearer",
                     "login -> 200 Bearer token", f"HTTP {r.status_code}"):
            print("\nCannot continue without a token.")
            return 1
        check(is_error(api.call("POST", "/lab/reset"), 401), "write without token -> 401")
        check(is_error(api.call("POST", "/lab/reset", token="not-a-token"), 401), "write with unknown token -> 401")
        check(is_error(api.call("DELETE", "/devices/no-such-device"), 401), "401 comes before 404")
        r = api.call("POST", "/lab/reset", token=token)
        check(r.status_code == 200, "POST /lab/reset -> 200", short(r))

        # ------------------------------------------------ paging
        print("\nDevices: read and paging")
        r = api.call("GET", "/devices")
        b = body(r) or {}
        check(r.status_code == 200 and b.get("total") == 5 and b.get("limit") == 10 and b.get("offset") == 0
              and len(b.get("items", [])) == 5, "GET /devices: 5 seeds, default limit 10 offset 0", short(r))
        seeds = [d["name"] for d in b.get("items", [])]
        check(seeds == sorted(seeds), "devices sorted by name")
        pages = []
        for off in (0, 2, 4):
            pages += [d["name"] for d in (body(api.call("GET", "/devices", params={"limit": 2, "offset": off})) or {}).get("items", [])]
        check(pages == seeds, "limit=2 pages cover all seeds without overlap", f"{pages}")
        for q in ({"limit": 0}, {"limit": 101}, {"limit": -1}, {"limit": "abc"}, {"offset": -1}):
            check(is_error(api.call("GET", "/devices", params=q), 400), f"GET /devices {q} -> 400")
        b = body(api.call("GET", "/devices", params={"offset": 1000})) or {}
        check(b.get("items") == [] and b.get("total") == 5, "offset past the end -> empty items")
        if seeds:
            r = api.call("GET", f"/devices/{seeds[0]}")
            check(r.status_code == 200 and (body(r) or {}).get("name") == seeds[0], "GET /devices/{seed}", short(r))
        check(is_error(api.call("GET", "/devices/no-such-device"), 404), "GET unknown device -> 404")

        # ------------------------------------------------ device CRUD
        print("\nDevices: create, update, delete")
        dev = {"name": "smoke-sw01", "role": "access", "ip": "10.99.99.1", "model": "Smoke 1"}
        r = api.call("POST", "/devices", token=token, json=dev)
        check(r.status_code == 201 and body(r) == dev, "POST /devices -> 201 with the device", short(r))
        check(is_error(api.call("POST", "/devices", token=token, json=dev), 409), "duplicate name -> 409")
        check(is_error(api.call("POST", "/devices", token=token, json={**dev, "name": "smoke-sw02", "ip": "300.1.1.1"}), 422),
              "invalid ip -> 422")
        check(is_error(api.call("POST", "/devices", token=token, json={"name": "smoke-sw02", "role": "access"}), 422),
              "missing ip -> 422")
        check(is_error(api.call("POST", "/devices", token=token, json={**dev, "name": "Smoke_SW"}), 422),
              "invalid name -> 422")
        r = api.call("POST", "/devices", token=token, data="not json", headers={"Content-Type": "application/json"})
        check(r.status_code in (400, 422) and is_error(r, r.status_code), "body not JSON -> 400/422", short(r))
        r = api.call("PATCH", "/devices/smoke-sw01", token=token, json={"ip": "10.99.99.2", "role": "edge"})
        check(r.status_code == 200 and body(r) == {**dev, "ip": "10.99.99.2", "role": "edge"}, "PATCH -> 200 updated", short(r))
        check(is_error(api.call("PATCH", "/devices/smoke-sw01", token=token, json={"role": "router"}), 422),
              "PATCH invalid role -> 422")
        check(is_error(api.call("PATCH", "/devices/no-such-device", token=token, json={"ip": "1.1.1.1"}), 404),
              "PATCH unknown -> 404")
        r = api.call("DELETE", "/devices/smoke-sw01", token=token)
        check(r.status_code == 204 and r.content == b"", "DELETE -> 204 with no body", short(r))
        check(is_error(api.call("DELETE", "/devices/smoke-sw01", token=token), 404), "DELETE again -> 404")

        # ------------------------------------------------ idempotency
        print("\nIdempotency")
        key = "smoke-" + secrets.token_hex(8)
        idem = {"name": "smoke-idem1", "role": "core", "ip": "10.99.99.3"}
        before = (body(api.call("GET", "/devices")) or {}).get("total")
        r1 = api.call("POST", "/devices", token=token, json=idem, headers={"Idempotency-Key": key})
        r2 = api.call("POST", "/devices", token=token, json=idem, headers={"Idempotency-Key": key})
        after = (body(api.call("GET", "/devices")) or {}).get("total")
        check(r1.status_code == r2.status_code == 201 and body(r1) == body(r2), "same key twice -> same 201 and body",
              f"{short(r1)} / {short(r2)}")
        check(before is not None and after == before + 1, "only one device created", f"total {before} -> {after}")
        r3 = api.call("POST", "/devices", token=token, json={**idem, "name": "smoke-idem2"}, headers={"Idempotency-Key": key})
        check(r3.status_code == 201 and body(r3) == body(r1), "same key, different body -> replays first response", short(r3))
        check(api.call("GET", "/devices/smoke-idem2").status_code == 404, "...and creates nothing")

        # ------------------------------------------------ VLANs
        print("\nVLANs")
        r = api.call("GET", "/vlans")
        items = (body(r) or {}).get("items", [])
        check(r.status_code == 200 and (body(r) or {}).get("total") == 2, "GET /vlans: 2 seeds", short(r))
        if len(items) == 2:
            lo = min(x["id"] for x in items)  # the "mgmt" seed is the bottom of the range
            r = api.call("POST", "/vlans", token=token, json={"id": lo + 1, "name": "smoke"})
            check(r.status_code == 201 and body(r) == {"id": lo + 1, "name": "smoke"}, f"POST VLAN {lo + 1} -> 201", short(r))
            check(is_error(api.call("POST", "/vlans", token=token, json={"id": lo + 1, "name": "smoke"}), 409),
                  "duplicate VLAN -> 409")
            check(is_error(api.call("POST", "/vlans", token=token, json={"id": lo - 1, "name": "x"}), 422), "below range -> 422")
            check(is_error(api.call("POST", "/vlans", token=token, json={"id": lo + 50, "name": "x"}), 422), "above range -> 422")
            check(is_error(api.call("POST", "/vlans", token=token, json={"id": True, "name": "x"}), 422), "bool id -> 422")
            check(is_error(api.call("POST", "/vlans", token=token, json={"id": str(lo + 2), "name": "x"}), 422),
                  "string id -> 422")

        # ------------------------------------------------ rate limit
        print("\nRate limit")
        time.sleep(1.5)  # empty the window first
        with ThreadPoolExecutor(max_workers=12) as pool:
            burst = list(pool.map(lambda _: requests.get(api.base + "/health", timeout=30), range(12)))
        codes = [r.status_code for r in burst]
        limited = [r for r in burst if r.status_code == 429]
        check(len(limited) >= 1, "12-request burst -> at least one 429", f"codes {codes}")
        if limited:
            r = limited[0]
            check(is_error(r, 429) and r.headers.get("Retry-After", "").isdigit(),
                  "429 has Retry-After (whole seconds), JSON error and X-Student-Id", f"{dict(r.headers)}")
            time.sleep(int(r.headers.get("Retry-After", "1")) + 0.5)
        else:
            time.sleep(1.5)
        check(api.call("GET", "/health", retry_429=False).status_code == 200, "requests succeed again after Retry-After")

        # ------------------------------------------------ token TTL
        print("\nToken TTL")
        old = token  # issued at the start of the run: well over 3 s old by now

        def fresh_login():
            r = api.call("POST", "/auth/login", json={"username": username, "password": password})
            return (body(r) or {}).get("token")

        short_lived = fresh_login()
        r = api.call("POST", "/lab/token-ttl", token=short_lived, json={"seconds": 3})
        check(r.status_code == 200, "POST /lab/token-ttl {seconds: 3} -> 200", short(r))
        check(is_error(api.call("POST", "/lab/token-ttl", token=short_lived, json={"seconds": "x"}), 422),
              "invalid seconds -> 422")
        check(is_error(api.call("POST", "/vlans", token=old, json={}), 401),
              "existing token older than 3 s -> 401 at once (TTL applies to existing tokens)")
        check(api.call("POST", "/vlans", token=short_lived, json={}).status_code == 422, "fresh token still valid")
        time.sleep(4.5)
        check(is_error(api.call("POST", "/vlans", token=short_lived, json={}), 401), "same token after 4.5 s -> 401")
        token = fresh_login()
        check(bool(token), "login again -> new token")
        r = api.call("POST", "/lab/token-ttl", token=token, json={"seconds": DEFAULT_TTL})
        check(r.status_code == 200, f"TTL back to {DEFAULT_TTL} -> 200", short(r))
        check(api.call("POST", "/vlans", token=old, json={}).status_code == 422,
              "old token valid again under the longer TTL (expiry recomputed)")
    finally:
        # ------------------------------------------------ cleanup (always)
        print("\nCleanup")
        try:
            if token:
                r = api.call("POST", "/lab/token-ttl", token=token, json={"seconds": DEFAULT_TTL})
                if r.status_code == 401:  # token expired: get a new one
                    r = api.call("POST", "/auth/login", json={"username": username, "password": password})
                    token = (body(r) or {}).get("token")
                    r = api.call("POST", "/lab/token-ttl", token=token, json={"seconds": DEFAULT_TTL})
                check(r.status_code == 200, f"TTL set back to {DEFAULT_TTL}", short(r))
                r = api.call("POST", "/lab/reset", token=token)
                check(r.status_code == 200, "lab/reset: back to the seeds", short(r))
                b = body(api.call("GET", "/devices")) or {}
                check(b.get("total") == 5, "5 seed devices after reset", f"total {b.get('total')}")
        except requests.RequestException as e:
            check(False, "cleanup", f"{type(e).__name__}: {e}")

    print(f"\n{rep.passed} passed, {rep.failed} failed")
    return 0 if rep.failed == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except requests.RequestException as e:
        sys.exit(f"Network error: {type(e).__name__}: {e}")
