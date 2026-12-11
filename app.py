"""WIC2005 midterm: network inventory REST API under /api/v1.

The matric number comes only from the MATRIC environment variable and is never returned,
logged or printed. Every per-student value comes from variant.py.
State lives in memory behind one lock, so run exactly ONE worker process.
"""
import copy
import hmac
import ipaddress
import math
import os
import re
import secrets
import threading
import time
from collections import deque
from functools import wraps

from flask import Blueprint, Flask, Response, jsonify, request
from werkzeug.exceptions import HTTPException

import variant as variant_mod


def _load_identity():
    matric = variant_mod.normalise(os.environ.get("MATRIC", ""))
    if not matric:
        raise RuntimeError("MATRIC environment variable is not set")
    try:
        v = variant_mod.variant(matric)
    except ValueError:
        # variant()'s own message contains the matric: replace it, and drop the chained context.
        raise RuntimeError("MATRIC must contain at least 4 digits") from None
    return matric, v


_MATRIC, V = _load_identity()
STUDENT_ID = V["student"]
VLAN_MIN, VLAN_MAX = V["vlan_range"]
ROLES = tuple(variant_mod.ROLES)

DEFAULT_TOKEN_TTL = 3600       # seconds
IDEMPOTENCY_WINDOW = 600       # seconds (10 minutes)
RATE_WINDOW = 1.0              # seconds
NAME_RE = re.compile(r"[a-z0-9-]{3,32}")
INT_RE = re.compile(r"-?[0-9]+")

# Indirection so tests can swap in a fake clock.
clock = time.monotonic


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.tokens = {}       # token -> issued_at (clock())
        self.hits = deque()    # timestamps of requests accepted by the rate limiter
        self.restore()

    def restore(self):
        """Back to exactly the seeds. Caller holds the lock (or is __init__). Tokens survive."""
        self.devices = {d["name"]: d for d in copy.deepcopy(V["devices"])}
        self.vlans = {x["id"]: x for x in copy.deepcopy(V["vlans"])}
        self.idempotency = {}  # key -> (stored_at, status, body, headers)
        self.token_ttl = DEFAULT_TOKEN_TTL

    def wipe(self):
        """Full reset including tokens and rate limiter (used by tests). Caller holds the lock."""
        self.restore()
        self.tokens.clear()
        self.hits.clear()


STATE = State()


def reset_state():
    """Test helper: fresh seeds, no tokens, empty rate-limit window."""
    with STATE.lock:
        STATE.wipe()


app = Flask(__name__)
app.config["RATE_LIMIT_PER_SECOND"] = 10
app.json.sort_keys = False
api = Blueprint("api", __name__, url_prefix="/api/v1")


# ---------------------------------------------------------------- helpers

def respond(status, body, headers=None):
    resp = jsonify(body)
    resp.status_code = status
    for k, val in (headers or {}).items():
        resp.headers[k] = val
    return resp


def error(status, message, headers=None):
    return respond(status, {"error": message}, headers)


def json_object():
    """The request body as a dict, or None if it is not a JSON object."""
    data = request.get_json(force=True, silent=True)
    return data if isinstance(data, dict) else None


def int_param(name, default):
    raw = request.args.get(name)
    if raw is None:
        return default
    return int(raw) if INT_RE.fullmatch(raw) else None


def paginate(items):
    limit, offset = int_param("limit", 10), int_param("offset", 0)
    if limit is None or not 1 <= limit <= 100:
        return error(400, "limit must be an integer from 1 to 100")
    if offset is None or offset < 0:
        return error(400, "offset must be a non-negative integer")
    return respond(200, {"items": items[offset:offset + limit], "total": len(items),
                         "limit": limit, "offset": offset})


def require_token(view):
    """401 unless Authorization: Bearer <live token>. Runs before any lookup or validation."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return error(401, "missing or malformed Authorization: Bearer token")
        now = clock()
        with STATE.lock:
            issued = STATE.tokens.get(token)
            ttl = STATE.token_ttl
        if issued is None:
            return error(401, "unknown token")
        # Worked out fresh on every request against the CURRENT ttl (literal brief reading),
        # so a later TTL increase or reset makes an older token valid again.
        if now - issued > ttl:
            return error(401, "token expired")
        return view(*args, **kwargs)
    return wrapper


def device_out(d):
    out = {"name": d["name"], "role": d["role"], "ip": d["ip"]}
    if "model" in d:
        out["model"] = d["model"]
    return out


def valid_ipv4(value):
    if not isinstance(value, str):
        return False
    try:
        ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return True


def field_error(field, value):
    """Error message if value is invalid for this device field, else None."""
    if field == "name":
        if not (isinstance(value, str) and NAME_RE.fullmatch(value)):
            return "name must be 3-32 characters of lowercase letters, digits and -"
    elif field == "role":
        if not (isinstance(value, str) and value in ROLES):
            return "role must be one of " + ", ".join(ROLES)
    elif field == "ip":
        if not valid_ipv4(value):
            return "ip must be a valid IPv4 address"
    elif field == "model":
        if not isinstance(value, str):
            return "model must be a string"
    return None


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


# ---------------------------------------------------------------- cross-cutting hooks

@app.before_request
def rate_limit():
    limit = app.config["RATE_LIMIT_PER_SECOND"]
    now = clock()
    with STATE.lock:
        hits = STATE.hits
        while hits and hits[0] <= now - RATE_WINDOW:
            hits.popleft()
        if len(hits) >= limit:
            retry = max(1, math.ceil(hits[0] + RATE_WINDOW - now))
            return error(429, f"rate limit exceeded: at most {limit} requests per second",
                         {"Retry-After": str(retry)})
        hits.append(now)
    return None


@app.after_request
def student_header(resp):
    resp.headers["X-Student-Id"] = STUDENT_ID
    return resp


@app.errorhandler(HTTPException)
def http_error(e):
    resp = error(e.code or 500, (e.name or "error").lower())
    for k, val in e.get_headers():
        if k.lower() != "content-type":  # keep e.g. Allow on 405
            resp.headers[k] = val
    return resp


@app.errorhandler(Exception)
def unhandled_error(e):
    app.logger.exception("unhandled error")
    return error(500, "internal server error")


# ---------------------------------------------------------------- identity

@api.get("/health")
def health():
    return respond(200, {"status": "ok"})


@api.get("/whoami")
def whoami():
    return respond(200, {"student": STUDENT_ID, "course": V["course"], "site": V["site"]})


@api.get("/proof")
def proof():
    nonce = request.args.get("nonce")
    if not nonce:
        return error(400, "nonce query parameter is required")
    return respond(200, {"nonce": nonce, "proof": variant_mod.proof(_MATRIC, nonce)})


# ---------------------------------------------------------------- auth

@api.post("/auth/login")
def login():
    data = json_object() or {}
    username, password = data.get("username"), data.get("password")
    if not (isinstance(username, str) and isinstance(password, str)):
        return error(401, "invalid credentials")
    user_ok = hmac.compare_digest(username.encode(), V["username"].encode())
    pass_ok = hmac.compare_digest(password.encode(), V["password"].encode())
    if not (user_ok and pass_ok):
        return error(401, "invalid credentials")
    token = secrets.token_urlsafe(32)
    with STATE.lock:
        STATE.tokens[token] = clock()
        ttl = STATE.token_ttl
    return respond(200, {"token": token, "token_type": "Bearer", "expires_in": ttl})


# ---------------------------------------------------------------- devices

@api.get("/devices")
def list_devices():
    with STATE.lock:
        items = [device_out(STATE.devices[n]) for n in sorted(STATE.devices)]
    return paginate(items)


@api.get("/devices/<name>")
def get_device(name):
    with STATE.lock:
        d = STATE.devices.get(name)
        out = device_out(d) if d else None
    return respond(200, out) if out else error(404, "device not found")


def _create_device(data):
    """(status, body, headers) for a create. Caller holds the lock."""
    if data is None:
        return 400, {"error": "body must be a JSON object"}, {}
    for field in ("name", "role", "ip"):
        if field not in data:
            return 422, {"error": f"missing field: {field}"}, {}
    for field in ("name", "role", "ip", "model"):
        if field in data:
            msg = field_error(field, data[field])
            if msg:
                return 422, {"error": msg}, {}
    if data["name"] in STATE.devices:
        return 409, {"error": "device already exists"}, {}
    device = {"name": data["name"], "role": data["role"], "ip": data["ip"]}
    if "model" in data:
        device["model"] = data["model"]
    STATE.devices[device["name"]] = device
    return 201, device_out(device), {"Location": f"/api/v1/devices/{device['name']}"}


@api.post("/devices")
@require_token
def create_device():
    key = request.headers.get("Idempotency-Key", "").strip()
    data = json_object()
    with STATE.lock:
        now = clock()
        if key:
            expired = [k for k, entry in STATE.idempotency.items()
                       if now - entry[0] >= IDEMPOTENCY_WINDOW]
            for k in expired:
                del STATE.idempotency[k]
            cached = STATE.idempotency.get(key)
            if cached:
                _, status, body, headers = cached
                return respond(status, copy.deepcopy(body),
                               {**headers, "Idempotent-Replayed": "true"})
        status, body, headers = _create_device(data)
        if key:
            # deep copy: a later PATCH must not change what a replay returns
            STATE.idempotency[key] = (now, status, copy.deepcopy(body), dict(headers))
    return respond(status, body, headers)


@api.patch("/devices/<name>")
@require_token
def update_device(name):
    with STATE.lock:
        device = STATE.devices.get(name)
        if device is None:
            return error(404, "device not found")
        data = json_object()
        if data is None:
            return error(400, "body must be a JSON object")
        if "name" in data and data["name"] != name:
            return error(422, "name cannot be changed")
        changes = {}
        for field in ("ip", "role", "model"):
            if field in data:
                msg = field_error(field, data[field])
                if msg:
                    return error(422, msg)
                changes[field] = data[field]
        if not changes:
            return error(422, "provide at least one of: ip, role, model")
        device.update(changes)
        out = device_out(device)
    return respond(200, out)


@api.delete("/devices/<name>")
@require_token
def delete_device(name):
    with STATE.lock:
        if STATE.devices.pop(name, None) is None:
            return error(404, "device not found")
    resp = Response(status=204)
    del resp.headers["Content-Type"]
    return resp


# ---------------------------------------------------------------- VLANs

@api.get("/vlans")
def list_vlans():
    with STATE.lock:
        items = [dict(STATE.vlans[i]) for i in sorted(STATE.vlans)]
    return paginate(items)


@api.post("/vlans")
@require_token
def create_vlan():
    data = json_object()
    if data is None:
        return error(400, "body must be a JSON object")
    for field in ("id", "name"):
        if field not in data:
            return error(422, f"missing field: {field}")
    vid, vname = data["id"], data["name"]
    if not is_int(vid):
        return error(422, "id must be an integer")
    if not (isinstance(vname, str) and vname.strip()):
        return error(422, "name must be a non-empty string")
    if not VLAN_MIN <= vid <= VLAN_MAX:
        return error(422, f"id must be in your VLAN range {VLAN_MIN}-{VLAN_MAX}")
    with STATE.lock:
        if vid in STATE.vlans:
            return error(409, "VLAN already exists")
        vlan = {"id": vid, "name": vname}
        STATE.vlans[vid] = vlan
        out = dict(vlan)
    return respond(201, out, {"Location": "/api/v1/vlans"})


# ---------------------------------------------------------------- lab

@api.post("/lab/reset")
@require_token
def lab_reset():
    with STATE.lock:
        STATE.restore()
        counts = {"devices": len(STATE.devices), "vlans": len(STATE.vlans)}
    return respond(200, {"status": "reset", **counts})


@api.post("/lab/token-ttl")
@require_token
def lab_token_ttl():
    data = json_object()
    if data is None:
        return error(400, "body must be a JSON object")
    seconds = data.get("seconds")
    if not (is_int(seconds) and seconds >= 1):
        return error(422, "seconds must be an integer >= 1")
    with STATE.lock:
        STATE.token_ttl = seconds
    return respond(200, {"seconds": seconds})


# ---------------------------------------------------------------- OpenAPI

def _openapi():
    def err(desc):
        return {"description": desc, "content": {"application/json": {
            "schema": {"$ref": "#/components/schemas/Error"}}}}

    def ok(desc, ref=None, schema=None):
        s = schema or {"$ref": f"#/components/schemas/{ref}"}
        return {"description": desc, "content": {"application/json": {"schema": s}}}

    def body(ref):
        return {"required": True, "content": {"application/json": {
            "schema": {"$ref": f"#/components/schemas/{ref}"}}}}

    secured = [{"bearerAuth": []}]
    paging = [
        {"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1, "maximum": 100, "default": 10}},
        {"name": "offset", "in": "query", "schema": {"type": "integer", "minimum": 0, "default": 0}},
    ]
    name_param = [{"name": "name", "in": "path", "required": True, "schema": {"type": "string"}}]
    p = "/api/v1"
    return {
        "openapi": "3.0.3",
        "info": {"title": "WIC2005 network inventory API", "version": "1.0.0",
                 "description": "Every response carries an X-Student-Id header. "
                                "Errors are JSON {\"error\": \"...\"}. More than 10 requests "
                                "in one second gets 429 with Retry-After."},
        "servers": [{"url": "/"}],
        "paths": {
            f"{p}/health": {"get": {"summary": "Health check", "responses": {
                "200": ok("Service is up", schema={"type": "object", "properties": {"status": {"type": "string"}}})}}},
            f"{p}/whoami": {"get": {"summary": "Student identity", "responses": {"200": ok("Identity", "WhoAmI")}}},
            f"{p}/proof": {"get": {
                "summary": "Proof of ownership: SHA-256 of <MATRIC>:<nonce>",
                "parameters": [{"name": "nonce", "in": "query", "required": True, "schema": {"type": "string"}}],
                "responses": {"200": ok("Proof", "Proof"), "400": err("Missing nonce")}}},
            f"{p}/auth/login": {"post": {
                "summary": "Log in and get a bearer token", "requestBody": body("Login"),
                "responses": {"200": ok("Token", "Token"), "401": err("Invalid credentials")}}},
            f"{p}/devices": {
                "get": {"summary": "List devices (sorted by name)", "parameters": paging,
                        "responses": {"200": ok("Page of devices", schema={"$ref": "#/components/schemas/DevicePage"}),
                                      "400": err("Bad limit or offset")}},
                "post": {"summary": "Create a device", "security": secured,
                         "parameters": [{"name": "Idempotency-Key", "in": "header", "required": False,
                                         "schema": {"type": "string"},
                                         "description": "Repeat within 10 minutes replays the first response"}],
                         "requestBody": body("Device"),
                         "responses": {"201": ok("Created", "Device"), "400": err("Body not JSON"),
                                       "401": err("Missing, unknown or expired token"),
                                       "409": err("Name already exists"), "422": err("Invalid field")}}},
            f"{p}/devices/{{name}}": {
                "get": {"summary": "Get one device", "parameters": name_param,
                        "responses": {"200": ok("Device", "Device"), "404": err("Unknown device")}},
                "patch": {"summary": "Change ip, role and/or model", "security": secured,
                          "parameters": name_param, "requestBody": body("DevicePatch"),
                          "responses": {"200": ok("Updated", "Device"), "400": err("Body not JSON"),
                                        "401": err("Missing, unknown or expired token"),
                                        "404": err("Unknown device"), "422": err("Invalid value")}},
                "delete": {"summary": "Delete a device", "security": secured, "parameters": name_param,
                           "responses": {"204": {"description": "Deleted"},
                                         "401": err("Missing, unknown or expired token"),
                                         "404": err("Unknown device")}}},
            f"{p}/vlans": {
                "get": {"summary": "List VLANs (sorted by id)", "parameters": paging,
                        "responses": {"200": ok("Page of VLANs", schema={"$ref": "#/components/schemas/VlanPage"}),
                                      "400": err("Bad limit or offset")}},
                "post": {"summary": "Create a VLAN (id must be in your VLAN range)", "security": secured,
                         "requestBody": body("Vlan"),
                         "responses": {"201": ok("Created", "Vlan"), "400": err("Body not JSON"),
                                       "401": err("Missing, unknown or expired token"),
                                       "409": err("id already exists"), "422": err("Invalid field or id out of range")}}},
            f"{p}/lab/reset": {"post": {
                "summary": "Restore the seed devices and VLANs", "security": secured,
                "responses": {"200": ok("Reset", schema={"type": "object"}),
                              "401": err("Missing, unknown or expired token")}}},
            f"{p}/lab/token-ttl": {"post": {
                "summary": "Set token lifetime in seconds (applies to existing tokens)", "security": secured,
                "requestBody": body("TokenTtl"),
                "responses": {"200": ok("New TTL", "TokenTtl"), "400": err("Body not JSON"),
                              "401": err("Missing, unknown or expired token"), "422": err("Invalid seconds")}}},
            f"{p}/openapi.json": {"get": {"summary": "This document",
                                          "responses": {"200": ok("OpenAPI document", schema={"type": "object"})}}},
        },
        "components": {
            "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}},
            "schemas": {
                "Error": {"type": "object", "required": ["error"], "properties": {"error": {"type": "string"}}},
                "WhoAmI": {"type": "object", "properties": {
                    "student": {"type": "string"}, "course": {"type": "string"}, "site": {"type": "string"}}},
                "Proof": {"type": "object", "properties": {"nonce": {"type": "string"}, "proof": {"type": "string"}}},
                "Login": {"type": "object", "required": ["username", "password"], "properties": {
                    "username": {"type": "string"}, "password": {"type": "string", "format": "password"}}},
                "Token": {"type": "object", "properties": {
                    "token": {"type": "string"}, "token_type": {"type": "string", "enum": ["Bearer"]},
                    "expires_in": {"type": "integer"}}},
                "Device": {"type": "object", "required": ["name", "role", "ip"], "properties": {
                    "name": {"type": "string", "pattern": "^[a-z0-9-]{3,32}$"},
                    "role": {"type": "string", "enum": list(ROLES)},
                    "ip": {"type": "string", "format": "ipv4"},
                    "model": {"type": "string"}}},
                "DevicePatch": {"type": "object", "minProperties": 1, "properties": {
                    "role": {"type": "string", "enum": list(ROLES)},
                    "ip": {"type": "string", "format": "ipv4"},
                    "model": {"type": "string"}}},
                "DevicePage": {"type": "object", "properties": {
                    "items": {"type": "array", "items": {"$ref": "#/components/schemas/Device"}},
                    "total": {"type": "integer"}, "limit": {"type": "integer"}, "offset": {"type": "integer"}}},
                "Vlan": {"type": "object", "required": ["id", "name"], "properties": {
                    "id": {"type": "integer", "minimum": VLAN_MIN, "maximum": VLAN_MAX},
                    "name": {"type": "string", "minLength": 1}}},
                "VlanPage": {"type": "object", "properties": {
                    "items": {"type": "array", "items": {"$ref": "#/components/schemas/Vlan"}},
                    "total": {"type": "integer"}, "limit": {"type": "integer"}, "offset": {"type": "integer"}}},
                "TokenTtl": {"type": "object", "required": ["seconds"],
                             "properties": {"seconds": {"type": "integer", "minimum": 1}}},
            },
        },
    }


OPENAPI = _openapi()


@api.get("/openapi.json")
def openapi():
    return respond(200, OPENAPI)


app.register_blueprint(api)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), threaded=True)
