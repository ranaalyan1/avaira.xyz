"""AVAIRA Trust Network v0.1: signed, audience-bound procurement authority.

The only execution adapter is a local SQLite demonstration order book. No payments.
Keys are pinned by the receiving party, not supplied as an untrusted directory.
"""
import hashlib
import json
import re
import sqlite3
import time
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from cryptography.exceptions import InvalidSignature

VERSION = "avaira-trust/1"
MAX = 10**12
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
HEX = re.compile(r"[0-9a-f]+\Z")
FIELDS = {
    "mandate": {"v", "kind", "id", "issuer", "agent", "agent_key", "audience", "scope", "currency", "max_total", "max_order", "not_before", "expires"},
    "request": {"v", "kind", "id", "mandate", "agent", "audience", "scope", "currency", "amount", "issued_at"},
    "receipt": {"v", "kind", "issuer", "mandate", "request", "request_id", "decision", "reason", "amount", "currency", "total", "at", "order_id"},
}
class TrustError(ValueError):
    pass

def require(condition, reason):
    if not condition:
        raise TrustError(reason)

def hex_value(value, length):
    return isinstance(value, str) and len(value) == length and HEX.fullmatch(value) is not None

def ident(value):
    return isinstance(value, str) and IDENT.fullmatch(value) is not None

def integer(value, lo=0, hi=MAX):
    return type(value) is int and lo <= value <= hi

def payload(kind, **fields):
    return {"v": VERSION, "kind": kind, **fields}

def validate(p):
    require(isinstance(p, dict), "BAD_PAYLOAD")
    kind = p.get("kind")
    require(isinstance(kind, str) and kind in FIELDS, "BAD_KIND")
    require(set(p) == FIELDS[kind] and p["v"] == VERSION, "BAD_SCHEMA")
    for name, value in p.items():
        if name in {"v", "kind"}:
            continue
        if name in {"max_total", "max_order", "amount", "total"}:
            require(integer(value), "BAD_AMOUNT")
        elif name in {"not_before", "expires", "issued_at", "at"}:
            require(integer(value, 0, 4102444800), "BAD_TIME")
        elif name in {"agent_key", "mandate", "request"}:
            require(hex_value(value, 64), "BAD_DIGEST_OR_KEY")
        elif name == "currency":
            require(isinstance(value, str) and re.fullmatch("[A-Z]{3}", value), "BAD_CURRENCY")
        else:
            require(ident(value), "BAD_IDENTIFIER")
    if kind == "mandate":
        require(0 < p["max_order"] <= p["max_total"] and p["not_before"] < p["expires"], "BAD_LIMITS")
        require(p["issuer"] != p["audience"], "SAME_PARTY")
    if kind == "request":
        require(p["amount"] > 0, "BAD_AMOUNT")
    if kind == "receipt":
        require(p["decision"] in {"accepted", "refused"}, "BAD_DECISION")
    return p

def canonical(p):
    # A deliberately restricted ASCII scalar schema; not a general RFC 8785 implementation.
    validate(p)
    return json.dumps(p, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")

def digest(p):
    return hashlib.sha256(canonical(p)).hexdigest()

def public_hex(key):
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()

def sign(key, p):
    return {"payload": p, "signature": key.sign(canonical(p)).hex()}

def verify(envelope, key_hex, kind):
    require(isinstance(envelope, dict) and set(envelope) == {"payload", "signature"}, "BAD_ENVELOPE")
    p = validate(envelope["payload"])
    require(p["kind"] == kind and hex_value(key_hex, 64) and hex_value(envelope["signature"], 128), "BAD_SIGNATURE_FORMAT")
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(key_hex)).verify(bytes.fromhex(envelope["signature"]), canonical(p))
    except (InvalidSignature, ValueError) as exc:
        raise TrustError("INVALID_SIGNATURE") from exc
    return p

def authenticate(mandate, request, issuers, merchant):
    require(isinstance(mandate, dict) and isinstance(mandate.get("payload"), dict), "BAD_MANDATE")
    issuer = mandate["payload"].get("issuer")
    require(ident(issuer) and issuer in issuers, "UNKNOWN_ISSUER")
    m = verify(mandate, issuers[issuer], "mandate")
    q = verify(request, m["agent_key"], "request")
    require(m["audience"] == merchant == q["audience"], "WRONG_AUDIENCE")
    require(q["mandate"] == digest(m) and q["agent"] == m["agent"], "WRONG_DELEGATION")
    return m, q

def policy(m, q, total, at, revoked=False):
    if revoked:
        return "REVOKED"
    if not (m["not_before"] <= q["issued_at"] <= at < m["expires"]):
        return "OUTSIDE_WINDOW"
    if q["scope"] != m["scope"] or q["currency"] != m["currency"]:
        return "SCOPE_MISMATCH"
    if q["amount"] > m["max_order"]:
        return "ORDER_LIMIT"
    if total + q["amount"] > m["max_total"]:
        return "BUDGET_EXHAUSTED"
    return "OK"

class _Connection(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()

class Merchant:
    """Each merchant owns its DB and signing key; BEGIN IMMEDIATE serializes budget + order + receipt."""
    def __init__(self, path, name, signing_key, issuers, clock=lambda: int(time.time())):
        self.path, self.name, self.key, self.issuers, self.clock = str(path), name, signing_key, dict(issuers), clock
        require(ident(name), "BAD_MERCHANT")
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS merchant_identity (slot INTEGER PRIMARY KEY CHECK(slot=1), name TEXT NOT NULL, public_key TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS mandates (issuer TEXT, id TEXT, digest TEXT NOT NULL, spent INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(issuer,id));
                CREATE TABLE IF NOT EXISTS receipts (issuer TEXT, request_id TEXT, mandate_digest TEXT NOT NULL, request_digest TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(issuer,request_id));
                CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, issuer TEXT NOT NULL, amount INTEGER NOT NULL, currency TEXT NOT NULL, scope TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS revoked (issuer TEXT, id TEXT, PRIMARY KEY(issuer,id));
            """)
            db.execute("BEGIN IMMEDIATE")
            identity = db.execute("SELECT name,public_key FROM merchant_identity WHERE slot=1").fetchone()
            expected = (name, public_hex(signing_key))
            if identity:
                require(identity == expected, "MERCHANT_DB_IDENTITY_MISMATCH")
            else:
                db.execute("INSERT INTO merchant_identity VALUES (1,?,?)", expected)
    def connect(self):
        return sqlite3.connect(self.path, timeout=30, isolation_level=None, factory=_Connection)
    def revoke(self, issuer, mandate_id):
        require(issuer in self.issuers and ident(mandate_id), "BAD_REVOCATION")
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO revoked VALUES (?,?)", (issuer, mandate_id))
    def execute(self, mandate, request):
        m, q = authenticate(mandate, request, self.issuers, self.name)
        md, qd, issuer = digest(m), digest(q), m["issuer"]
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT mandate_digest,request_digest,data FROM receipts WHERE issuer=? AND request_id=?", (issuer, q["id"])).fetchone()
            if prior:
                require(prior[:2] == (md, qd), "IDEMPOTENCY_CONFLICT")
                return json.loads(prior[2])
            record = db.execute("SELECT digest,spent FROM mandates WHERE issuer=? AND id=?", (issuer, m["id"])).fetchone()
            if record:
                require(record[0] == md, "MANDATE_ID_CONFLICT")
            else:
                db.execute("INSERT INTO mandates VALUES (?,?,?,0)", (issuer, m["id"], md))
            before = record[1] if record else 0
            now = self.clock()
            revoked = db.execute("SELECT 1 FROM revoked WHERE issuer=? AND id=?", (issuer, m["id"])).fetchone() is not None
            reason = policy(m, q, before, now, revoked)
            accepted = reason == "OK"
            order_id = "order-" + qd if accepted else "none"
            total = before + q["amount"] if accepted else before
            if accepted:
                db.execute("INSERT INTO orders VALUES (?,?,?,?,?)", (order_id, issuer, q["amount"], q["currency"], q["scope"]))
                db.execute("UPDATE mandates SET spent=? WHERE issuer=? AND id=?", (total, issuer, m["id"]))
            receipt = sign(self.key, payload("receipt", issuer=self.name, mandate=md, request=qd,
                request_id=q["id"], decision="accepted" if accepted else "refused", reason=reason,
                amount=q["amount"], currency=q["currency"], total=total, at=now, order_id=order_id))
            bundle = {"mandate": mandate, "request": request, "receipt": receipt}
            db.execute("INSERT INTO receipts VALUES (?,?,?,?,?)", (issuer, q["id"], md, qd, json.dumps(bundle)))
            return bundle

def verify_bundle(bundle, issuers, merchants):
    """Offline signature and consistency verification, not proof of external fulfillment or revocation freshness."""
    require(isinstance(bundle, dict) and set(bundle) == {"mandate","request","receipt"}, "BAD_BUNDLE")
    require(isinstance(bundle["receipt"], dict) and isinstance(bundle["receipt"].get("payload"), dict), "BAD_RECEIPT")
    merchant = bundle["receipt"]["payload"].get("issuer")
    require(ident(merchant) and merchant in merchants, "UNKNOWN_MERCHANT")
    r = verify(bundle["receipt"], merchants[merchant], "receipt")
    m, q = authenticate(bundle["mandate"], bundle["request"], issuers, merchant)
    require(r["mandate"] == digest(m) and r["request"] == digest(q) and r["request_id"] == q["id"]
            and r["amount"] == q["amount"] and r["currency"] == q["currency"], "RECEIPT_MISMATCH")
    require(r["total"] <= m["max_total"], "INVALID_TOTAL")
    if r["decision"] == "accepted":
        require(r["total"] >= q["amount"] and r["order_id"] == "order-"+digest(q) and r["reason"] == "OK"
                and policy(m, q, r["total"]-q["amount"], r["at"]) == "OK", "INVALID_ACCEPTANCE")
    else:
        require(r["order_id"] == "none" and r["reason"] != "OK"
                and (r["reason"] == "REVOKED" or r["reason"] == policy(m, q, r["total"], r["at"]) != "OK"), "INVALID_REFUSAL")
    return r
