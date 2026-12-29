"""Reference merchant process; bind to loopback. Terminate TLS/auth at a reviewed proxy before exposure."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from .core import Merchant, TrustError

def strict_object(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError("duplicate key")
        obj[k] = v
    return obj

def create_server(service, address=("127.0.0.1", 8403)):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, value):
            data = json.dumps(value, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def do_GET(self):
            if self.path == "/health":
                self.reply(200, {"status":"ok","mode":"local-demonstration","merchant":service.name})
            else: self.reply(404, {"error":"NOT_FOUND"})
        def do_POST(self):
            if self.path != "/v1/orders":
                self.reply(404, {"error":"NOT_FOUND"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 1 <= size <= 65536:
                    raise ValueError("invalid body size")
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("json required")
                body = json.loads(self.rfile.read(size), object_pairs_hook=strict_object)
                if not isinstance(body, dict) or set(body) != {"mandate","request"}:
                    raise ValueError("invalid request")
                bundle = service.execute(body["mandate"], body["request"])
                self.reply(200, bundle)
            except TrustError as exc:
                self.reply(409 if "CONFLICT" in str(exc) else 403, {"error":str(exc)})
            except (ValueError, KeyError, TypeError, RecursionError):
                self.reply(400, {"error":"BAD_REQUEST"})
            except Exception:
                # Do not leak storage details or acknowledge an uncertain commit.
                self.reply(503, {"error":"OUTCOME_UNKNOWN_RETRY_SAME_REQUEST"})
        def setup(self):
            super().setup()
            self.connection.settimeout(10)
        def log_message(self, *args):
            pass
    return ThreadingHTTPServer(address, Handler)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",type=Path,required=True)
    p.add_argument("--db",type=Path,required=True)
    p.add_argument("--port",type=int,default=8403)
    args=p.parse_args()
    config=json.loads(args.config.read_text(), object_pairs_hook=strict_object)
    # The config is operator-owned and never returned to clients.
    key=Ed25519PrivateKey.from_private_bytes(bytes.fromhex(config["merchant_private_key"]))
    service=Merchant(args.db,config["merchant"],key,config["issuers"])
    with create_server(service,("127.0.0.1",args.port)) as server:
        print(f"Local demonstration merchant at http://127.0.0.1:{args.port}",flush=True)
        server.serve_forever()
if __name__ == "__main__":
    main()
