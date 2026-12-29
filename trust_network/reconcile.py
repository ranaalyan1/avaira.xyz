"""Cross-company outcome evidence.

Each role speaks only for its own independently administered records. The
verifier pins a different key per role, issues a fresh challenge, and verifies
an exact order/receipt binding. A merchant acceptance is never by itself a
completion verdict. No payment or fulfillment is initiated by this module.
"""
from dataclasses import dataclass
from contextlib import closing
import hashlib
import json
import secrets
import re
import sqlite3
from pathlib import Path
from urllib.parse import quote
from .core import TrustError, require, ident, integer, hex_value, digest, public_hex, verify_bundle
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature

VERSION = "avaira-observation/1"
ROLES = ("order", "billing", "receiving")
MAX_TIME = 4102444800
PURCHASE_SCOPE = re.compile(r"purchase:([A-Za-z0-9._-]{1,64}):qty-([1-9][0-9]{0,5})\Z")
STATES = {"order": {"recorded", "absent", "unknown"},
          "billing": {"settled", "pending", "absent", "reversed", "unknown"},
          "receiving": {"received", "pending", "absent", "unknown"}}
FIELDS = {"version","role","source","challenge","receipt_hash","order_id","observed_at",
          "state","count","amount","currency","scope","record_hash"}

def validate_obs(p):
    require(isinstance(p, dict) and set(p)==FIELDS and p["version"]==VERSION,"OBS_SCHEMA")
    role=p["role"]
    require(isinstance(role,str) and role in ROLES and isinstance(p["state"],str) and p["state"] in STATES[role],"OBS_STATE")
    require(all(ident(p[k]) for k in ("source","order_id","scope")),"OBS_IDENTIFIER")
    require(all(hex_value(p[k],64) for k in ("challenge","receipt_hash","record_hash")),"OBS_HASH")
    require(integer(p["observed_at"],0,MAX_TIME) and integer(p["count"],0,10**6)
            and integer(p["amount"],0,10**12),"OBS_NUMERIC")
    require(isinstance(p["currency"],str) and len(p["currency"])==3 and p["currency"].isascii()
            and p["currency"].isalpha() and p["currency"].isupper(),"OBS_CURRENCY")
    return p

def obs_bytes(p):
    return json.dumps(validate_obs(p),sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")

def signed_obs(key,p):
    return {"observation":p,"signature":key.sign(obs_bytes(p)).hex()}

@dataclass(frozen=True)
class Challenge:
    nonce: str
    receipt_hash: str
    order_id: str
    opens: int
    closes: int

    def validate(self):
        require(hex_value(self.nonce,64) and hex_value(self.receipt_hash,64) and ident(self.order_id),"BAD_CHALLENGE")
        require(integer(self.opens,0,MAX_TIME) and integer(self.closes,0,MAX_TIME)
                and self.opens <= self.closes <= self.opens+300,"BAD_CHALLENGE_WINDOW")
        return self

def new_challenge(bundle, issuers, merchants, now, ttl=60):
    receipt=verify_bundle(bundle,issuers,merchants)
    require(receipt["decision"]=="accepted","ORDER_NOT_ACCEPTED")
    require(integer(now,0,MAX_TIME) and integer(ttl,1,300) and now>=receipt["at"],"BAD_CHALLENGE_TIME")
    return Challenge(secrets.token_hex(32),digest(receipt),receipt["order_id"],now,now+ttl).validate()

@dataclass(frozen=True)
class Anchor:
    source: str
    public_key: str

def validate_anchors(anchors):
    require(set(anchors)==set(ROLES) and all(isinstance(x,Anchor) and ident(x.source)
        and hex_value(x.public_key,64) for x in anchors.values()),"BAD_TRUST_ANCHORS")
    require(len({x.source for x in anchors.values()})==3 and len({x.public_key for x in anchors.values()})==3,
            "INDEPENDENT_SOURCES_REQUIRED")

def obs_verify(env,anchor,role,challenge,now):
    require(isinstance(env,dict) and set(env)=={"observation","signature"},"OBS_ENVELOPE")
    p=validate_obs(env["observation"])
    require(p["role"]==role and p["source"]==anchor.source and hex_value(env["signature"],128),"OBS_SOURCE")
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(anchor.public_key)).verify(bytes.fromhex(env["signature"]),obs_bytes(p))
    except (ValueError,InvalidSignature) as exc:
        raise TrustError("OBS_INVALID_SIGNATURE") from exc
    require(p["challenge"]==challenge.nonce and p["receipt_hash"]==challenge.receipt_hash
            and p["order_id"]==challenge.order_id,"OBS_WRONG_CHALLENGE_OR_ORDER")
    require(challenge.opens<=p["observed_at"]<=now<=challenge.closes,"OBS_STALE")
    return p

class SourceReader:
    """Read-only synthetic source adapter; signing key is independent of agent.

    Order reads merchant's existing order book. Billing and receiving DBs have
    role-specific records. Values are read inside a database snapshot, not
    accepted from the requesting agent. An absent row isn't proof nothing ever
    happened: it is an observation within this source and challenge window.
    """
    def __init__(self,role,source,path,key,clock):
        require(role in ROLES and ident(source),"BAD_SOURCE")
        self.role,self.source,self.path,self.key,self.clock=role,source,Path(path),key,clock
    @property
    def anchor(self):
        return Anchor(self.source,public_hex(self.key))
    def observe(self,challenge):
        challenge.validate()
        uri="file:"+quote(str(self.path.resolve()),safe="/")+ "?mode=ro"
        with closing(sqlite3.connect(uri,uri=True,timeout=10)) as db:
            db.execute("BEGIN")
            if self.role=="order":
                rows=db.execute("SELECT id,amount,currency,scope FROM orders WHERE id=? ORDER BY id",(challenge.order_id,)).fetchall()
                facts=[(r[0], "recorded", r[1],r[2],r[3]) for r in rows]
            else:
                # Role-owned external adapter tables. The role's reader cannot
                # write them, and the agent's request cannot choose any value.
                if self.role=="billing":
                    # Settlement records contain amount/currency, not an invented SKU.
                    rows=db.execute("SELECT record_id,state,amount,currency FROM records WHERE order_id=? ORDER BY record_id",(challenge.order_id,)).fetchall()
                    facts=[(rid,state,amount,currency,"none") for rid,state,amount,currency in rows]
                else:
                    # Receiving records contain actual SKU and count, not the invoice price.
                    rows=db.execute("SELECT record_id,state,sku,quantity FROM records WHERE order_id=? ORDER BY record_id",(challenge.order_id,)).fetchall()
                    facts=[(rid,state,0,"ZZZ",f"purchase:{sku}:qty-{qty}") for rid,state,sku,qty in rows]
            if not facts:
                state,amount,currency,scope="absent",0,"ZZZ","none"
            elif len(facts)==1:
                _,state,amount,currency,scope=facts[0]
            else:
                state,amount,currency,scope="unknown",0,"ZZZ","none"
            now=self.clock()
            require(challenge.opens<=now<=challenge.closes,"SOURCE_OUTSIDE_CHALLENGE")
            raw_hash=hashlib.sha256(json.dumps(facts,separators=(",",":"),ensure_ascii=True).encode()).hexdigest()
            return signed_obs(self.key,{"version":VERSION,"role":self.role,"source":self.source,
                "challenge":challenge.nonce,"receipt_hash":challenge.receipt_hash,"order_id":challenge.order_id,
                "observed_at":now,"state":state,"count":len(facts),"amount":amount,"currency":currency,
                "scope":scope,"record_hash":raw_hash})

def classify_facts(facts,expected):
    """Pure business rule shared by the conventional authenticated-read baseline."""
    state={role:facts.get(role,{}).get("state","missing") for role in ROLES}
    if any(role not in facts for role in ROLES):
        return "EVIDENCE_INCOMPLETE"
    if any(facts[role]["count"]>1 for role in ROLES):
        return "DUPLICATE_OR_CONFLICT"
    for role in ROLES:
        p=facts[role]
        if p["count"]==0:
            if p["state"]!="absent" or p["amount"]!=0:
                return "SOURCE_CONFLICT"
        elif p["state"]=="absent":
            return "SOURCE_CONFLICT"
        elif role=="order" and (p["amount"]!=expected["amount"] or p["currency"]!=expected["currency"] or p["scope"]!=expected["scope"]):
            return "SOURCE_CONFLICT"
        elif role=="billing" and (p["amount"]!=expected["amount"] or p["currency"]!=expected["currency"] or p["scope"]!="none"):
            return "SOURCE_CONFLICT"
        elif role=="receiving" and (p["amount"]!=0 or p["currency"]!="ZZZ" or p["scope"]!=expected["scope"]):
            return "SOURCE_CONFLICT"
    if state["order"]!="recorded":
        return "ORDER_UNCONFIRMED"
    if state["billing"]=="reversed":
        return "SETTLEMENT_REVERSED"
    if state["billing"]=="settled" and state["receiving"]=="received":
        return "MATCHED_AT_SOURCES"
    if state["billing"]=="settled":
        return "PAID_DELIVERY_UNCONFIRMED"
    if state["receiving"]=="received":
        return "DELIVERED_PAYMENT_UNCONFIRMED"
    return "OUTCOME_PENDING"

def reconcile(bundle,challenge,observations,issuers,merchants,anchors,now):
    """No 'success' for missing, stale, conflicting or unauthenticated evidence."""
    validate_anchors(anchors)
    receipt=verify_bundle(bundle,issuers,merchants)
    challenge.validate()
    require(receipt["decision"]=="accepted" and digest(receipt)==challenge.receipt_hash
            and receipt["order_id"]==challenge.order_id and receipt["at"]<=challenge.opens,
            "BAD_OBLIGATION")
    require(integer(now,0,MAX_TIME) and challenge.opens<=now<=challenge.closes,"CHALLENGE_EXPIRED")
    require(isinstance(observations,list) and len(observations)<=100,"TOO_MANY_OBSERVATIONS")
    # Buyer, agent, merchant and independent observation roles may not impersonate one another.
    pinned_keys={*issuers.values(),*merchants.values(),bundle["mandate"]["payload"]["agent_key"]}
    require(not ({a.public_key for a in anchors.values()} & pinned_keys),"ROLE_KEY_REUSE")
    facts,rejected,conflict={},[],False
    for env in observations:
        try:
            require(isinstance(env,dict) and isinstance(env.get("observation"),dict),"OBS_ENVELOPE")
            role=env["observation"].get("role")
            require(isinstance(role,str) and role in anchors,"OBS_UNKNOWN_ROLE")
            p=obs_verify(env,anchors[role],role,challenge,now)
            if role in facts and p!=facts[role]:
                conflict=True
            else:
                facts[role]=p
        except TrustError as exc:
            rejected.append(str(exc))
    expected={"amount":receipt["amount"],"currency":receipt["currency"],"scope":bundle["request"]["payload"]["scope"]}
    require(PURCHASE_SCOPE.fullmatch(expected["scope"]) is not None,"TASK_SPEC_REQUIRED")
    verdict="CONFLICTING_AUTHENTIC_EVIDENCE" if conflict else "UNVERIFIED_EVIDENCE" if rejected else classify_facts(facts,expected)
    return {"verdict":verdict,"order_id":receipt["order_id"],"challenge":challenge.nonce,
            "observed_roles":sorted(facts),"rejected":rejected,"as_of":now,
            "facts":facts,"next_step":"no_action_reconciled_sources" if verdict=="MATCHED_AT_SOURCES" else "hold_for_reconciliation",
            "limit":"Verified attestations from designated sources within challenge window; no distributed atomic snapshot or external physical truth."}
