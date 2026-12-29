"""Local demo and independent receipt verifier. No model API, wallet or network required."""
import argparse
import json
import tempfile
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from .core import Merchant, sign, payload, public_hex, digest, verify_bundle, TrustError

def demo(path):
    buyer, agent, merchant = (Ed25519PrivateKey.generate() for _ in range(3))
    issuers = {"northstar-buyer": public_hex(buyer)}
    merchants = {"forge-supplier": public_hex(merchant)}
    now = 1798538400 # fixed demo clock, not live authority
    m = sign(buyer, payload("mandate", id="procurement-001", issuer="northstar-buyer", agent="inventory-agent",
        agent_key=public_hex(agent), audience="forge-supplier", scope="purchase:cartridge", currency="USD",
        max_total=10000, max_order=6000, not_before=now-60, expires=now+3600))
    service = Merchant(path, "forge-supplier", merchant, issuers, clock=lambda: now)
    bundles = []
    for i, amount in enumerate([4000, 4000, 4000]):
        q = sign(agent, payload("request", id=f"purchase-{i+1}", mandate=digest(m["payload"]), agent="inventory-agent",
            audience="forge-supplier", scope="purchase:cartridge", currency="USD", amount=amount, issued_at=now))
        b = service.execute(m, q)
        assert verify_bundle(b, issuers, merchants) == b["receipt"]["payload"]
        assert service.execute(m, q) == b
        bundles.append(b)
    return {"warning":"Synthetic demonstration keys and local orders only; not real commerce.", "issuers": issuers,
            "merchants": merchants, "bundles": bundles}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("demo"); d.add_argument("--output", type=Path)
    v = sub.add_parser("verify"); v.add_argument("bundle", type=Path); v.add_argument("--trust", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "demo":
            with tempfile.TemporaryDirectory() as tmp:
                result = demo(Path(tmp)/"merchant.sqlite")
            text = json.dumps(result, indent=2)
            if args.output: args.output.write_text(text+"\n")
            else: print(text)
        else:
            trust = json.loads(args.trust.read_text())
            r = verify_bundle(json.loads(args.bundle.read_text()), trust["issuers"], trust["merchants"])
            print(json.dumps({"verified":True, "receipt":r}, indent=2))
    except (TrustError, ValueError, KeyError, OSError) as exc:
        parser.exit(1, f"Verification failed: {exc}\n")

if __name__ == "__main__":
    main()
