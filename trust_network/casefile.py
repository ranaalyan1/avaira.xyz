"""Portable reconciliation case CLI. Config/trust/expected challenge are separate inputs.

Each observer runs against its own database and reads only the specific challenged
order, then exports a signed observation. The verifier receives public evidence
but no database credentials. Historical verification explicitly selects as-of time.
"""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import time
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from .core import TrustError, require
from .reconcile import Anchor, Challenge, SourceReader, new_challenge, reconcile
from .server import strict_object

def load(path):
    return json.loads(path.read_text(),object_pairs_hook=strict_object)

def save(path,obj):
    path.write_text(json.dumps(obj,indent=2)+"\n")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    challenge=sub.add_parser("challenge",help="Create verifier-owned challenge")
    challenge.add_argument("--receipt",type=Path,required=True)
    challenge.add_argument("--trust",type=Path,required=True)
    challenge.add_argument("--out",type=Path,required=True)
    observe=sub.add_parser("observe",help="Query one source using source-owned config")
    observe.add_argument("--config",type=Path,required=True)
    observe.add_argument("--challenge",type=Path,required=True)
    observe.add_argument("--out",type=Path,required=True)
    verify=sub.add_parser("verify",help="Independently reconcile receipt and signed source evidence")
    verify.add_argument("--receipt",type=Path,required=True)
    verify.add_argument("--trust",type=Path,required=True)
    verify.add_argument("--challenge",type=Path,required=True)
    verify.add_argument("--observation",type=Path,action="append",required=True)
    verify.add_argument("--historical-as-of",type=int,help="Explicit historical verification clock; not current status")
    verify.add_argument("--out",type=Path)
    a=p.parse_args()
    try:
        if a.command=="challenge":
            trust=load(a.trust)
            c=new_challenge(load(a.receipt),trust["issuers"],trust["merchants"],int(time.time()))
            save(a.out,asdict(c))
        elif a.command=="observe":
            # Config is source operator controlled. Never pass it to an investigator.
            cfg=load(a.config)
            require(set(cfg)=={"role","source","db","private_key"},"BAD_SOURCE_CONFIG")
            key=Ed25519PrivateKey.from_private_bytes(bytes.fromhex(cfg["private_key"]))
            reader=SourceReader(cfg["role"],cfg["source"],cfg["db"],key,lambda:int(time.time()))
            save(a.out,reader.observe(Challenge(**load(a.challenge))))
        else:
            trust=load(a.trust)
            anchors={role:Anchor(**v) for role,v in trust["anchors"].items()}
            now=a.historical_as_of if a.historical_as_of is not None else int(time.time())
            result=reconcile(load(a.receipt),Challenge(**load(a.challenge)),[load(x) for x in a.observation],
                trust["issuers"],trust["merchants"],anchors,now)
            result["verification_mode"]="historical_snapshot" if a.historical_as_of is not None else "fresh_challenge"
            if a.out:save(a.out,result)
            print(json.dumps(result,indent=2))
    except (ValueError,KeyError,TypeError,OSError,TrustError) as exc:
        p.exit(1,f"Case could not be verified: {exc}\n")
if __name__=="__main__":main()
