# Avaira decision gateway

The gateway's HTTP `POST /execute` authenticates a request, checks replay and circuit-breaker state, and calls the on-chain gate using read-only `eth_call`. It does not broadcast transactions.

## Require post-quantum request signatures

Use a current patched **Node.js 24 LTS** runtime (ML-DSA support was introduced in [Node.js 24.6](https://nodejs.org/docs/latest-v24.x/api/crypto.html#cryptogeneratekeypairsynctype-options)). In required mode every `/execute` request needs **both** its existing HMAC-SHA256 and a [NIST FIPS 204 ML-DSA-65](https://csrc.nist.gov/pubs/fips/204/final) signature; the gateway uses the Node/OpenSSL implementation and does not implement the primitive itself. An invalid or missing signature or unknown agent is rejected before nonce consumption or any chain call.

1. Give each agent an independent ML-DSA-65 signing key generated in its authorized signer. Store the private key with the agent's protections, preferably in a signer that supports ML-DSA and does not expose its key. The gateway only needs the agent's public key. Keep the existing derived per-agent HMAC key separate; do not give agents the installation seed.
2. Verify each new public key through operator-controlled enrollment. Mount a read-only JSON file with the canonical decimal agent IDs mapped to their SPKI `PUBLIC KEY` PEM strings. Use normal JSON newline escapes in each PEM value. Do not place private keys in the file, and do not accept a key from the HTTP request.
3. Set `GATEWAY_PQ_MODE=required`, `GATEWAY_PQ_PUBLIC_KEYS_FILE=/path/to/public-keys.json`, and `GATEWAY_PQ_AUDIENCE=<unique-deployment-id>`. Give each deployment a distinct audience, including staging and production, and configure the same value on its clients. A missing, partial, empty, or invalid required configuration stops `serve` before it listens. Absence of all three variables (or explicit `off` without trust settings) preserves the existing HMAC-only mode; it is not a secure fallback for a deployment meant to require ML-DSA.
4. Point agents at the HTTPS gateway via a trusted TLS-terminating proxy that permits the 4,412-character `x-avaira-pq-signature` header. Do not log authentication headers. Check `/health` reports `execute_auth=hmac+ml-dsa-65` on every instance before cutting over. Test that both signatures are required in staging. To rotate a key, coordinate the agent signer and the mounted public key and restart the gateway; it trusts one key per agent at a time. Do not switch to `off` to recover a failed rotation.

After installing and building the dependencies as shown below, load these settings and the existing `GATEWAY_SEED` and `GATEWAY_ADMIN_SEED` from your deployment's secret/configuration store, and run `npm --prefix services/gateway start` from the repository root. Set `GATEWAY_MANIFEST` and `GATEWAY_RPC_URL` for the intended target; the defaults point at testnet.

Server-side agent example, using `gatewayExecuteHeaders` from [`src/client.ts`](src/client.ts):

```ts
import { randomUUID } from "node:crypto";
import { gatewayExecuteHeaders } from "./src/client.js";

// Get these from your agent registry, signer, and deployment configuration.
const request = {
  agentId, intentHash, envelopeHash, action,
  nonce: randomUUID(), timestamp: Date.now(),
};
const headers = gatewayExecuteHeaders(request, agentHmacKey, { audience, privateKey });
const response = await fetch(`${gatewayHttpsUrl}/execute`, {
  method: "POST", headers, body: JSON.stringify(request),
});
```

Use the same request object for signing and JSON serialization. The PQ payload is UTF-8 `AVAIRA-GATEWAY-EXECUTE-ML-DSA-65-V1`, NUL, the configured audience, NUL, the gateway's existing [canonical HMAC input](src/auth.ts), NUL, then the full `JSON.stringify(request.action ?? {})`. The HMAC input binds the agent/intent/envelope, nonce, timestamp, and serialized action hash. Timestamps are integer epoch milliseconds; use a fresh nonce for every new request. The PQ header is the raw ML-DSA-65 signature in unpadded base64url. Existing `x-avaira-signature` remains a 64-character HMAC hex digest.

## Scope and production caveats

- This upgrades authentication of `/execute` calls **to the gateway only**. The direct chain call, Solidity contracts, EIP-712 permits, wallets/validators, and administrator reset authentication are unchanged. The response itself is not a PQ-signed receipt. This is not encryption, a TLS/ML-KEM upgrade, or a claim of a fully post-quantum network or FIPS-validated deployment.
- Replay tracking covers the full timestamp acceptance window in the current process. It does not survive restarts or coordinate across replicas. For multi-instance production, use a shared atomic, durable nonce store and consistent settings before relying on cross-instance replay rejection.
- Run gateway checks on Node 24: `npm ci --prefix sdk/typescript`, `npm --prefix sdk/typescript run build`, `npm ci --prefix services/gateway`, `npm --prefix services/gateway run typecheck`, and `npm --prefix services/gateway test`. Tests use generated temporary test keys and a local chain stub; they do not need funds, production keys, or a live chain.
