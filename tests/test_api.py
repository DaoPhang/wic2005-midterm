import hashlib
import os
import subprocess
import sys

import pytest

import app as app_module
from conftest import DUMMY_MATRIC, ROOT

API = "/api/v1"


def assert_error(r, status):
    assert r.status_code == status, (r.status_code, r.get_data(as_text=True))
    assert r.is_json, r.content_type
    body = r.get_json()
    assert isinstance(body, dict) and set(body) == {"error"}
    assert isinstance(body["error"], str) and body["error"]
    assert r.headers.get("X-Student-Id") == app_module.STUDENT_ID


def sorted_devices(v):
    return sorted(v["devices"], key=lambda d: d["name"])


def new_device(name="test-sw99", **extra):
    d = {"name": name, "role": "access", "ip": "10.1.2.3"}
    d.update(extra)
    return d


# ================================================================ identity & headers

def test_health(client, v):
    r = client.get(f"{API}/health")
    assert r.status_code == 200
    assert r.get_json() == {"status": "ok"}
    assert r.headers["X-Student-Id"] == v["student"]
    assert r.content_type.startswith("application/json")


def test_whoami(client, v):
    r = client.get(f"{API}/whoami")
    assert r.status_code == 200
    assert r.get_json() == {"student": v["student"], "course": "WIC2005", "site": v["site"]}


@pytest.mark.parametrize("nonce", ["abc123", "a b&c=d", "ünïcødé", "x" * 500, "0", ":"])
def test_proof_matches_sha256_of_uppercased_matric(client, nonce):
    r = client.get(f"{API}/proof", query_string={"nonce": nonce})
    assert r.status_code == 200
    expected = hashlib.sha256(f"{DUMMY_MATRIC.upper()}:{nonce}".encode()).hexdigest()
    assert r.get_json() == {"nonce": nonce, "proof": expected}


@pytest.mark.parametrize("qs", ["", "?nonce=", "?other=1"])
def test_proof_without_nonce_is_400(client, qs):
    assert_error(client.get(f"{API}/proof{qs}"), 400)


def test_unknown_path_404_json_with_header(client):
    assert_error(client.get(f"{API}/nope"), 404)
    assert_error(client.get("/"), 404)
    assert_error(client.get(f"{API}/devices/"), 404)  # trailing slash is not a route


@pytest.mark.parametrize("method,path", [
    ("put", "/devices"), ("delete", "/devices"), ("put", "/devices/x-sw1"),
    ("delete", "/vlans"), ("patch", "/vlans"), ("post", "/health"), ("get", "/auth/login"),
    ("get", "/lab/reset"), ("post", "/openapi.json"),
])
def test_wrong_method_405_json_with_header(client, method, path):
    r = getattr(client, method)(API + path)
    assert_error(r, 405)
    assert r.headers.get("Allow")


def test_500_is_json_with_header_and_no_traceback(client, monkeypatch):
    def boom():
        raise RuntimeError("secret internals")
    monkeypatch.setitem(app_module.app.view_functions, "api.health", boom)
    r = client.get(f"{API}/health")
    assert_error(r, 500)
    assert "secret internals" not in r.get_data(as_text=True)


def test_matric_never_appears_in_any_response(client, auth, v):
    reqs = [
        client.get(f"{API}/health"), client.get(f"{API}/whoami"),
        client.get(f"{API}/proof?nonce=zz"), client.get(f"{API}/proof"),
        client.get(f"{API}/openapi.json"), client.get(f"{API}/devices"), client.get(f"{API}/vlans"),
        client.get(f"{API}/nope"), client.put(f"{API}/devices"),
        client.post(f"{API}/auth/login", json={"username": "x", "password": "y"}),
        client.post(f"{API}/auth/login", json={"username": v["username"], "password": v["password"]}),
        client.post(f"{API}/devices", headers=auth, json={"name": "BAD"}),
        client.post(f"{API}/vlans", headers=auth, json={"id": 1, "name": "x"}),
        client.post(f"{API}/lab/reset", headers=auth),
    ]
    for r in reqs:
        blob = r.get_data(as_text=True) + str(dict(r.headers))
        for form in (DUMMY_MATRIC, DUMMY_MATRIC.upper()):
            assert form not in blob, r.request.path


def test_every_response_has_student_header(client, auth):
    for r in (client.get(f"{API}/devices/nope"), client.delete(f"{API}/devices/nope"),
              client.post(f"{API}/devices", data="x"),
              client.delete(f"{API}/devices/{app_module.V['devices'][0]['name']}", headers=auth)):
        assert r.headers.get("X-Student-Id") == app_module.STUDENT_ID


# ================================================================ startup safety

def _import_app(env_matric):
    env = {k: val for k, val in os.environ.items() if k != "MATRIC"}
    if env_matric is not None:
        env["MATRIC"] = env_matric
    return subprocess.run([sys.executable, "-c", "import app"], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)


def test_refuses_to_start_without_matric():
    r = _import_app(None)
    assert r.returncode != 0
    assert "MATRIC environment variable is not set" in r.stderr


def test_short_matric_error_does_not_echo_value():
    r = _import_app("secretab12")
    assert r.returncode != 0
    assert "at least 4 digits" in r.stderr
    assert "secretab12" not in r.stderr.lower()


# ================================================================ login & auth

def test_login_success(client, v):
    r = client.post(f"{API}/auth/login", json={"username": v["username"], "password": v["password"]})
    assert r.status_code == 200
    body = r.get_json()
    assert body["token_type"] == "Bearer"
    assert isinstance(body["token"], str) and len(body["token"]) >= 16


def test_each_login_new_token_and_old_ones_keep_working(client, login):
    t1, t2 = login(), login()
    assert t1 != t2
    for t in (t1, t2):
        r = client.post(f"{API}/vlans", headers={"Authorization": f"Bearer {t}"}, json={"id": 1, "name": "x"})
        assert r.status_code == 422  # got past auth


@pytest.mark.parametrize("payload", [
    {"username": "netops-0000", "password": "wrong"},
    "WRONG_PASSWORD",
    "WRONG_USERNAME",
    {},
    {"username": None, "password": None},
    {"username": 123, "password": 456},
    ["a", "b"],
])
def test_login_bad_credentials_401(client, v, payload):
    if payload == "WRONG_PASSWORD":
        payload = {"username": v["username"], "password": v["password"] + "x"}
    elif payload == "WRONG_USERNAME":
        payload = {"username": v["username"].upper(), "password": v["password"]}
    assert_error(client.post(f"{API}/auth/login", json=payload), 401)


def test_login_non_json_401(client):
    assert_error(client.post(f"{API}/auth/login", data="not json", content_type="text/plain"), 401)
    assert_error(client.post(f"{API}/auth/login"), 401)


WRITES = [
    ("post", "/devices", {"json": {"name": "abc", "role": "core", "ip": "1.1.1.1"}}),
    ("patch", "/devices/{seed}", {"json": {"ip": "1.1.1.1"}}),
    ("delete", "/devices/{seed}", {}),
    ("post", "/vlans", {"json": {"id": 1, "name": "x"}}),
    ("post", "/lab/reset", {}),
    ("post", "/lab/token-ttl", {"json": {"seconds": 60}}),
]


@pytest.mark.parametrize("method,path,kw", WRITES)
@pytest.mark.parametrize("header", [None, "Bearer", "Bearer nonsense", "Basic abc", "nonsense"])
def test_writes_need_valid_token(client, v, method, path, kw, header):
    headers = {"Authorization": header} if header else {}
    path = path.format(seed=v["devices"][0]["name"])
    assert_error(getattr(client, method)(API + path, headers=headers, **kw), 401)


def test_bearer_scheme_case_insensitive(client, login):
    r = client.post(f"{API}/lab/reset", headers={"Authorization": f"bearer {login()}"})
    assert r.status_code == 200


def test_reads_need_no_token(client, v):
    for path in ("/health", "/whoami", "/proof?nonce=a", "/devices",
                 f"/devices/{v['devices'][0]['name']}", "/vlans", "/openapi.json"):
        assert client.get(API + path).status_code == 200, path


# ================================================================ check order

def test_401_before_404(client):
    assert_error(client.patch(f"{API}/devices/does-not-exist", json={"ip": "1.1.1.1"}), 401)
    assert_error(client.delete(f"{API}/devices/does-not-exist"), 401)


def test_401_before_400_and_422_and_409(client, v):
    assert_error(client.post(f"{API}/devices", data="garbage"), 401)
    assert_error(client.post(f"{API}/devices", json={"name": "X"}), 401)
    assert_error(client.post(f"{API}/devices", json=v["devices"][0]), 401)
    assert_error(client.post(f"{API}/vlans", json=v["vlans"][0]), 401)
    assert_error(client.post(f"{API}/lab/token-ttl", data="garbage"), 401)


def test_404_before_400_and_422(client, auth):
    assert_error(client.patch(f"{API}/devices/does-not-exist", headers=auth, data="garbage"), 404)
    assert_error(client.patch(f"{API}/devices/does-not-exist", headers=auth, json={"ip": "bad"}), 404)


def test_422_before_409(client, auth, v):
    dup = dict(v["devices"][0], ip="999.1.1.1")
    assert_error(client.post(f"{API}/devices", headers=auth, json=dup), 422)


def test_429_before_401(client, clock, rate_limited):
    for _ in range(10):
        client.get(f"{API}/health")
    assert_error(client.post(f"{API}/devices", json={}), 429)


# ================================================================ devices: read & paging

def test_list_devices_defaults_and_seeds(client, v):
    r = client.get(f"{API}/devices")
    assert r.status_code == 200
    body = r.get_json()
    assert body == {"items": sorted_devices(v), "total": 5, "limit": 10, "offset": 0}


def test_get_each_seed_device(client, v):
    for d in v["devices"]:
        r = client.get(f"{API}/devices/{d['name']}")
        assert r.status_code == 200
        assert r.get_json() == d


def test_get_unknown_device_404(client):
    assert_error(client.get(f"{API}/devices/nope-nope"), 404)


def test_paging_no_overlap_and_stable_order(client, auth):
    for i in range(20):
        client.post(f"{API}/devices", headers=auth, json=new_device(f"zz-{i:02d}"))
    seen = []
    for offset in range(0, 25, 3):
        body = client.get(f"{API}/devices?limit=3&offset={offset}").get_json()
        assert body["total"] == 25 and body["limit"] == 3 and body["offset"] == offset
        seen += [d["name"] for d in body["items"]]
    assert seen == sorted(seen) and len(seen) == len(set(seen)) == 25


@pytest.mark.parametrize("qs,status", [
    ("limit=1", 200), ("limit=100", 200), ("offset=0", 200), ("offset=4", 200), ("limit=05", 200),
    ("limit=0", 400), ("limit=101", 400), ("limit=-1", 400), ("limit=abc", 400), ("limit=1.5", 400),
    ("limit=", 400), ("limit=+5", 400), ("limit= 5", 400), ("limit=1e2", 400),
    ("offset=-1", 400), ("offset=abc", 400), ("offset=", 400), ("offset=2.0", 400),
])
@pytest.mark.parametrize("resource", ["devices", "vlans"])
def test_paging_validation(client, resource, qs, status):
    r = client.get(f"{API}/{resource}?{qs}")
    if status == 400:
        assert_error(r, 400)
    else:
        assert r.status_code == 200


@pytest.mark.parametrize("resource,total", [("devices", 5), ("vlans", 2)])
def test_offset_past_end_returns_empty_page(client, resource, total):
    body = client.get(f"{API}/{resource}?offset=50&limit=5").get_json()
    assert body == {"items": [], "total": total, "limit": 5, "offset": 50}


def test_limit_slices(client, v):
    body = client.get(f"{API}/devices?limit=2&offset=4").get_json()
    assert body["items"] == sorted_devices(v)[4:6] and body["total"] == 5


# ================================================================ devices: create

def test_create_device(client, auth):
    d = new_device(model="Juniper EX4300")
    r = client.post(f"{API}/devices", headers=auth, json=d)
    assert r.status_code == 201
    assert r.get_json() == d
    assert r.content_type.startswith("application/json")
    assert client.get(f"{API}/devices/{d['name']}").get_json() == d
    assert client.get(f"{API}/devices").get_json()["total"] == 6


def test_create_device_without_model_has_no_model_key(client, auth):
    d = new_device()
    r = client.post(f"{API}/devices", headers=auth, json=d)
    assert r.status_code == 201 and r.get_json() == d


def test_create_device_ignores_unknown_fields(client, auth):
    r = client.post(f"{API}/devices", headers=auth, json=new_device(colour="red"))
    assert r.status_code == 201 and "colour" not in r.get_json()


@pytest.mark.parametrize("name", ["abc", "a" * 32, "core-rt-99", "123", "---"])
def test_create_device_valid_names(client, auth, name):
    assert client.post(f"{API}/devices", headers=auth, json=new_device(name)).status_code == 201


@pytest.mark.parametrize("role", ["core", "distribution", "access", "edge", "wireless"])
def test_create_device_every_role(client, auth, role):
    r = client.post(f"{API}/devices", headers=auth, json=new_device(f"dev-{role}", role=role))
    assert r.status_code == 201


@pytest.mark.parametrize("ip", ["0.0.0.0", "255.255.255.255", "192.168.1.1"])
def test_create_device_valid_ips(client, auth, ip):
    assert client.post(f"{API}/devices", headers=auth, json=new_device(ip=ip)).status_code == 201


def test_create_duplicate_device_409(client, auth, v):
    assert_error(client.post(f"{API}/devices", headers=auth, json=v["devices"][0]), 409)
    client.post(f"{API}/devices", headers=auth, json=new_device())
    assert_error(client.post(f"{API}/devices", headers=auth, json=new_device(ip="1.1.1.1")), 409)


@pytest.mark.parametrize("missing", ["name", "role", "ip"])
def test_create_device_missing_field_422(client, auth, missing):
    d = new_device()
    del d[missing]
    assert_error(client.post(f"{API}/devices", headers=auth, json=d), 422)


@pytest.mark.parametrize("field,value", [
    ("name", "ab"), ("name", "a" * 33), ("name", "Core-RT01"), ("name", "sw_01"), ("name", "sw 01"),
    ("name", "sw.01"), ("name", ""), ("name", 123), ("name", None), ("name", ["abc"]), ("name", True),
    ("role", "router"), ("role", "Core"), ("role", ""), ("role", 1), ("role", None), ("role", ["core"]),
    ("ip", "256.1.1.1"), ("ip", "1.2.3"), ("ip", "1.2.3.4.5"), ("ip", "abc"), ("ip", ""),
    ("ip", " 1.2.3.4"), ("ip", "1.2.3.4 "), ("ip", "01.2.3.4"), ("ip", "::1"), ("ip", "1.2.3.4/24"),
    ("ip", 167772161), ("ip", None), ("ip", ["1.2.3.4"]),
    ("model", 123), ("model", None), ("model", ["x"]), ("model", {"a": 1}), ("model", True),
])
def test_create_device_invalid_field_422(client, auth, field, value):
    r = client.post(f"{API}/devices", headers=auth, json=new_device(**{field: value}))
    assert_error(r, 422)
    assert client.get(f"{API}/devices").get_json()["total"] == 5


@pytest.mark.parametrize("data,ctype", [
    ("not json", "application/json"), ("{bad", "application/json"), ("", "application/json"),
    ("name=abc", "application/x-www-form-urlencoded"), ("[1, 2]", "application/json"),
    ('"string"', "application/json"), ("null", "application/json"), ("42", "application/json"),
])
def test_create_device_body_not_json_object_400(client, auth, data, ctype):
    assert_error(client.post(f"{API}/devices", headers=auth, data=data, content_type=ctype), 400)


# ================================================================ devices: patch

@pytest.mark.parametrize("change", [
    {"ip": "172.16.0.1"}, {"role": "wireless"}, {"model": "Arista 7050"},
    {"ip": "172.16.0.2", "role": "edge", "model": ""},
])
def test_patch_device(client, auth, v, change):
    seed = v["devices"][0]
    r = client.patch(f"{API}/devices/{seed['name']}", headers=auth, json=change)
    assert r.status_code == 200
    assert r.get_json() == {**seed, **change}
    assert client.get(f"{API}/devices/{seed['name']}").get_json() == {**seed, **change}


def test_patch_same_name_is_ignored(client, auth, v):
    seed = v["devices"][0]
    r = client.patch(f"{API}/devices/{seed['name']}", headers=auth, json={"name": seed["name"], "ip": "9.9.9.9"})
    assert r.status_code == 200 and r.get_json()["ip"] == "9.9.9.9"


@pytest.mark.parametrize("body", [
    {"ip": "300.1.1.1"}, {"ip": 5}, {"ip": None}, {"role": "router"}, {"role": None}, {"model": 5},
    {"model": None}, {"name": "new-name"}, {"name": "new-name", "ip": "1.1.1.1"}, {}, {"colour": "red"},
    {"ip": "1.1.1.1", "role": "bogus"},
])
def test_patch_invalid_422_and_nothing_changes(client, auth, v, body):
    seed = v["devices"][0]
    assert_error(client.patch(f"{API}/devices/{seed['name']}", headers=auth, json=body), 422)
    assert client.get(f"{API}/devices/{seed['name']}").get_json() == seed


@pytest.mark.parametrize("data", ["garbage", "", "[]", '"ip"'])
def test_patch_non_object_400(client, auth, v, data):
    r = client.patch(f"{API}/devices/{v['devices'][0]['name']}", headers=auth, data=data,
                     content_type="application/json")
    assert_error(r, 400)


def test_patch_unknown_404(client, auth):
    assert_error(client.patch(f"{API}/devices/nope-nope", headers=auth, json={"ip": "1.1.1.1"}), 404)


# ================================================================ devices: delete

def test_delete_device(client, auth, v):
    name = v["devices"][0]["name"]
    r = client.delete(f"{API}/devices/{name}", headers=auth)
    assert r.status_code == 204
    assert r.get_data() == b""
    assert "Content-Type" not in r.headers
    assert r.headers["X-Student-Id"] == v["student"]
    assert_error(client.get(f"{API}/devices/{name}"), 404)
    assert_error(client.delete(f"{API}/devices/{name}", headers=auth), 404)
    assert client.get(f"{API}/devices").get_json()["total"] == 4


def test_delete_unknown_404(client, auth):
    assert_error(client.delete(f"{API}/devices/nope-nope", headers=auth), 404)


# ================================================================ VLANs

def test_list_vlans_seeds(client, v):
    body = client.get(f"{API}/vlans").get_json()
    assert body == {"items": sorted(v["vlans"], key=lambda x: x["id"]), "total": 2, "limit": 10, "offset": 0}


def test_vlan_paging(client, auth, v):
    lo = v["vlan_range"][0]
    for vid in (lo + 1, lo + 2, lo + 3):
        client.post(f"{API}/vlans", headers=auth, json={"id": vid, "name": f"v{vid}"})
    body = client.get(f"{API}/vlans?limit=2&offset=1").get_json()
    assert [x["id"] for x in body["items"]] == [lo + 1, lo + 2]
    assert body["total"] == 5 and body["limit"] == 2 and body["offset"] == 1


@pytest.mark.parametrize("delta", [1, 25, 49])
def test_create_vlan_in_range(client, auth, v, delta):
    vid = v["vlan_range"][0] + delta
    if vid in {x["id"] for x in v["vlans"]}:
        pytest.skip("seed id")
    r = client.post(f"{API}/vlans", headers=auth, json={"id": vid, "name": "lab"})
    assert r.status_code == 201
    assert r.get_json() == {"id": vid, "name": "lab"}
    assert {"id": vid, "name": "lab"} in client.get(f"{API}/vlans?limit=100").get_json()["items"]


def test_vlan_range_boundaries(client, auth, v):
    lo, hi = v["vlan_range"]
    assert hi == lo + 49
    assert_error(client.post(f"{API}/vlans", headers=auth, json={"id": lo - 1, "name": "x"}), 422)
    assert_error(client.post(f"{API}/vlans", headers=auth, json={"id": hi + 1, "name": "x"}), 422)
    assert client.post(f"{API}/vlans", headers=auth, json={"id": hi, "name": "x"}).status_code == 201


@pytest.mark.parametrize("seed_index", [0, 1])
def test_create_duplicate_vlan_409(client, auth, v, seed_index):
    assert_error(client.post(f"{API}/vlans", headers=auth, json=v["vlans"][seed_index]), 409)


@pytest.mark.parametrize("body", [
    {"name": "x"}, {"id": "IN_RANGE"}, {"id": True, "name": "x"}, {"id": False, "name": "x"},
    {"id": "STR", "name": "x"}, {"id": "FLOAT", "name": "x"}, {"id": None, "name": "x"},
    {"id": [1], "name": "x"}, {"id": "IN_RANGE", "name": ""}, {"id": "IN_RANGE", "name": "   "},
    {"id": "IN_RANGE", "name": 5}, {"id": "IN_RANGE", "name": None}, {"id": -1, "name": "x"},
    {"id": 0, "name": "x"}, {"id": 4095, "name": "x"},
])
def test_create_vlan_invalid_422(client, auth, v, body):
    lo = v["vlan_range"][0]
    body = dict(body)
    if body.get("id") == "IN_RANGE":
        body["id"] = lo + 5
    elif body.get("id") == "STR":
        body["id"] = str(lo + 5)
    elif body.get("id") == "FLOAT":
        body["id"] = float(lo + 5)
    assert_error(client.post(f"{API}/vlans", headers=auth, json=body), 422)
    assert client.get(f"{API}/vlans").get_json()["total"] == 2


def test_vlan_bool_id_rejected_even_if_range_allowed_it(client, auth, monkeypatch):
    # True == 1 numerically; make the range include 0-1 to prove the type check is what rejects it.
    monkeypatch.setattr(app_module, "VLAN_MIN", 0)
    r = client.post(f"{API}/vlans", headers=auth, json={"id": True, "name": "x"})
    assert_error(r, 422)
    assert "integer" in r.get_json()["error"]


@pytest.mark.parametrize("data", ["garbage", "", "[]", "7"])
def test_create_vlan_non_object_400(client, auth, data):
    assert_error(client.post(f"{API}/vlans", headers=auth, data=data, content_type="application/json"), 400)


# ================================================================ idempotency

def post_dev(client, auth, body, key=None):
    headers = dict(auth)
    if key is not None:
        headers["Idempotency-Key"] = key
    return client.post(f"{API}/devices", headers=headers, json=body)


def test_idempotency_replays_first_response(client, auth):
    r1 = post_dev(client, auth, new_device(), "k1")
    r2 = post_dev(client, auth, new_device(), "k1")
    assert r1.status_code == r2.status_code == 201
    assert r1.get_json() == r2.get_json()
    assert r2.headers["X-Student-Id"] == app_module.STUDENT_ID
    assert client.get(f"{API}/devices").get_json()["total"] == 6
    # without the key the same body is a plain duplicate
    assert_error(post_dev(client, auth, new_device()), 409)


def test_idempotency_same_key_different_body_replays_and_creates_nothing(client, auth):
    first = post_dev(client, auth, new_device("dev-aaa"), "k1")
    second = post_dev(client, auth, new_device("dev-bbb"), "k1")
    assert second.status_code == 201 and second.get_json() == first.get_json()
    assert_error(client.get(f"{API}/devices/dev-bbb"), 404)


def test_idempotency_different_keys_are_independent(client, auth):
    assert post_dev(client, auth, new_device(), "k1").status_code == 201
    assert_error(post_dev(client, auth, new_device(), "k2"), 409)


def test_idempotency_replays_first_error_too(client, auth):
    assert_error(post_dev(client, auth, new_device(ip="bad"), "k1"), 422)
    assert_error(post_dev(client, auth, new_device(), "k1"), 422)
    assert_error(client.get(f"{API}/devices/test-sw99"), 404)


def test_idempotency_replay_body_unaffected_by_later_patch(client, auth):
    first = post_dev(client, auth, new_device(), "k1").get_json()
    client.patch(f"{API}/devices/test-sw99", headers=auth, json={"ip": "8.8.8.8"})
    assert post_dev(client, auth, new_device(), "k1").get_json() == first


def test_idempotency_window_is_10_minutes(client, auth, clock):
    assert post_dev(client, auth, new_device(), "k1").status_code == 201
    client.delete(f"{API}/devices/test-sw99", headers=auth)
    clock.advance(599)
    assert post_dev(client, auth, new_device(), "k1").status_code == 201  # replay...
    assert_error(client.get(f"{API}/devices/test-sw99"), 404)              # ...created nothing
    clock.advance(2)  # 601 s after the first request: key forgotten
    assert post_dev(client, auth, new_device(), "k1").status_code == 201
    assert client.get(f"{API}/devices/test-sw99").status_code == 200


def test_idempotency_auth_checked_before_replay(client, auth):
    post_dev(client, auth, new_device(), "k1")
    assert_error(client.post(f"{API}/devices", headers={"Idempotency-Key": "k1"}, json=new_device()), 401)


def test_reset_clears_idempotency_cache(client, auth):
    post_dev(client, auth, new_device(), "k1")
    client.post(f"{API}/lab/reset", headers=auth)
    assert post_dev(client, auth, new_device(), "k1").status_code == 201
    assert client.get(f"{API}/devices/test-sw99").status_code == 200


def test_blank_idempotency_key_is_ignored(client, auth):
    assert post_dev(client, auth, new_device(), "").status_code == 201
    assert_error(post_dev(client, auth, new_device(), ""), 409)


# ================================================================ rate limit

def test_rate_limit_11th_request_in_one_second_is_429(client, clock, rate_limited):
    for _ in range(10):
        assert client.get(f"{API}/health").status_code == 200
        clock.advance(0.05)
    r = client.get(f"{API}/health")
    assert_error(r, 429)
    assert r.headers["Retry-After"].isdigit() and int(r.headers["Retry-After"]) >= 1


def test_rate_limit_sliding_window(client, clock, rate_limited):
    for _ in range(5):
        client.get(f"{API}/health")          # t = 0
    clock.advance(0.5)
    for _ in range(5):
        client.get(f"{API}/health")          # t = 0.5
    clock.advance(0.4)
    assert_error(client.get(f"{API}/health"), 429)       # t = 0.9: 10 in window
    clock.advance(0.11)
    assert client.get(f"{API}/health").status_code == 200  # t = 1.01: first five aged out


def test_rate_limit_recovers_after_retry_after(client, clock, rate_limited):
    for _ in range(10):
        client.get(f"{API}/health")
    r = client.get(f"{API}/health")
    assert_error(r, 429)
    clock.advance(int(r.headers["Retry-After"]))
    assert client.get(f"{API}/health").status_code == 200


def test_rate_limit_is_global_across_paths(client, clock, rate_limited, v):
    paths = ["/health", "/whoami", "/devices", "/vlans", "/openapi.json"]
    for i in range(10):
        client.get(API + paths[i % len(paths)])
    assert_error(client.get(f"{API}/vlans"), 429)
    assert_error(client.get(f"{API}/devices/{v['devices'][0]['name']}"), 429)


def test_429_on_unknown_path_has_header(client, clock, rate_limited):
    for _ in range(10):
        client.get(f"{API}/nope")
    assert_error(client.get(f"{API}/nope"), 429)


def test_rejected_requests_do_not_extend_the_block(client, clock, rate_limited):
    for _ in range(10):
        client.get(f"{API}/health")
    for _ in range(20):
        client.get(f"{API}/health")  # all 429
    clock.advance(1.01)
    assert client.get(f"{API}/health").status_code == 200


# ================================================================ token TTL

def test_default_ttl_is_3600(client, login, clock):
    t = login()
    h = {"Authorization": f"Bearer {t}"}
    clock.advance(3600)
    assert client.post(f"{API}/lab/reset", headers=h).status_code == 200
    clock.advance(1)
    assert_error(client.post(f"{API}/lab/reset", headers=h), 401)


def test_set_ttl_applies_to_existing_tokens(client, login, clock):
    old = {"Authorization": f"Bearer {login()}"}
    clock.advance(10)
    new = {"Authorization": f"Bearer {login()}"}
    r = client.post(f"{API}/lab/token-ttl", headers=new, json={"seconds": 5})
    assert r.status_code == 200 and r.get_json()["seconds"] == 5
    assert_error(client.post(f"{API}/lab/reset", headers=old), 401)  # 10 s old > 5
    assert client.post(f"{API}/lab/token-ttl", headers=new, json={"seconds": 5}).status_code == 200
    clock.advance(6)
    assert_error(client.post(f"{API}/lab/reset", headers=new), 401)


def test_new_tokens_follow_new_ttl(client, login, clock):
    client.post(f"{API}/lab/token-ttl", headers={"Authorization": f"Bearer {login()}"}, json={"seconds": 3})
    h = {"Authorization": f"Bearer {login()}"}
    clock.advance(3)
    assert client.post(f"{API}/vlans", headers=h, json={}).status_code == 422  # still valid at exactly 3 s
    clock.advance(1)
    assert_error(client.post(f"{API}/vlans", headers=h, json={}), 401)


def test_expiry_is_recomputed_so_ttl_increase_revives_old_token(client, login, clock):
    old = {"Authorization": f"Bearer {login()}"}
    clock.advance(10)
    fresh = {"Authorization": f"Bearer {login()}"}
    client.post(f"{API}/lab/token-ttl", headers=fresh, json={"seconds": 5})
    assert_error(client.post(f"{API}/vlans", headers=old, json={}), 401)  # 10 s old > 5
    client.post(f"{API}/lab/token-ttl", headers=fresh, json={"seconds": 20})
    assert client.post(f"{API}/vlans", headers=old, json={}).status_code == 422  # 10 s old <= 20: valid again


def test_reset_revives_token_expired_under_short_ttl(client, login, clock):
    old = {"Authorization": f"Bearer {login()}"}
    clock.advance(10)
    fresh = {"Authorization": f"Bearer {login()}"}
    client.post(f"{API}/lab/token-ttl", headers=fresh, json={"seconds": 5})
    assert_error(client.post(f"{API}/vlans", headers=old, json={}), 401)
    assert client.post(f"{API}/lab/reset", headers=fresh).status_code == 200  # TTL back to 3600
    assert client.post(f"{API}/vlans", headers=old, json={}).status_code == 422


@pytest.mark.parametrize("body", [
    {}, {"seconds": 0}, {"seconds": -5}, {"seconds": "60"}, {"seconds": 1.5}, {"seconds": 60.0},
    {"seconds": True}, {"seconds": None}, {"seconds": [60]},
])
def test_token_ttl_invalid_422(client, auth, body):
    assert_error(client.post(f"{API}/lab/token-ttl", headers=auth, json=body), 422)


@pytest.mark.parametrize("data", ["garbage", "", "[]", "60"])
def test_token_ttl_non_object_400(client, auth, data):
    assert_error(client.post(f"{API}/lab/token-ttl", headers=auth, data=data, content_type="application/json"), 400)


def test_login_reports_expires_in(client, auth, v):
    client.post(f"{API}/lab/token-ttl", headers=auth, json={"seconds": 120})
    r = client.post(f"{API}/auth/login", json={"username": v["username"], "password": v["password"]})
    assert r.get_json()["expires_in"] == 120


# ================================================================ reset

def test_reset_restores_exact_seeds(client, auth, v):
    first = v["devices"][0]["name"]
    client.post(f"{API}/devices", headers=auth, json=new_device())
    client.patch(f"{API}/devices/{first}", headers=auth, json={"ip": "9.9.9.9", "model": "changed"})
    client.delete(f"{API}/devices/{v['devices'][1]['name']}", headers=auth)
    client.post(f"{API}/vlans", headers=auth, json={"id": v["vlan_range"][0] + 1, "name": "x"})
    r = client.post(f"{API}/lab/reset", headers=auth)
    assert r.status_code == 200 and r.is_json
    assert client.get(f"{API}/devices").get_json()["items"] == sorted_devices(v)
    assert client.get(f"{API}/vlans").get_json()["items"] == sorted(v["vlans"], key=lambda x: x["id"])


def test_reset_uses_deep_copies(client, auth, v):
    name = v["devices"][0]["name"]
    for _ in range(2):
        client.patch(f"{API}/devices/{name}", headers=auth, json={"ip": "9.9.9.9"})
        client.post(f"{API}/lab/reset", headers=auth)
        assert client.get(f"{API}/devices/{name}").get_json() == v["devices"][0]
    assert app_module.V["devices"] == v["devices"] and app_module.V["vlans"] == v["vlans"]


def test_reset_keeps_tokens(client, auth):
    client.post(f"{API}/lab/reset", headers=auth)
    assert client.post(f"{API}/lab/reset", headers=auth).status_code == 200


def test_reset_restores_default_ttl(client, login, clock):
    h = {"Authorization": f"Bearer {login()}"}
    client.post(f"{API}/lab/token-ttl", headers=h, json={"seconds": 5})
    assert client.post(f"{API}/lab/reset", headers=h).status_code == 200
    clock.advance(60)
    assert client.post(f"{API}/lab/reset", headers=h).status_code == 200


# ================================================================ OpenAPI

def test_openapi_document(client):
    r = client.get(f"{API}/openapi.json")
    assert r.status_code == 200 and r.content_type.startswith("application/json")
    doc = r.get_json()
    assert doc["openapi"].startswith("3.0")
    assert doc["info"]["title"] and doc["info"]["version"]
    expected = {
        "/api/v1/health": {"get"}, "/api/v1/whoami": {"get"}, "/api/v1/proof": {"get"},
        "/api/v1/auth/login": {"post"}, "/api/v1/devices": {"get", "post"},
        "/api/v1/devices/{name}": {"get", "patch", "delete"}, "/api/v1/vlans": {"get", "post"},
        "/api/v1/lab/reset": {"post"}, "/api/v1/lab/token-ttl": {"post"}, "/api/v1/openapi.json": {"get"},
    }
    assert {p: set(ops) for p, ops in doc["paths"].items()} == expected
    assert doc["components"]["securitySchemes"]["bearerAuth"]["scheme"] == "bearer"


def test_openapi_covers_every_flask_route():
    doc_paths = set(app_module.OPENAPI["paths"])
    for rule in app_module.app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        assert rule.rule.replace("<name>", "{name}") in doc_paths, rule.rule
