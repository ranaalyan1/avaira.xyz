/** ML-DSA-65 co-signatures for the HTTP decision gateway (NIST FIPS 204). */
import { createHash, createPublicKey, sign, verify, type KeyObject } from "node:crypto";
import { readFileSync } from "node:fs";
import { isExecutionAgentId, type ExecuteTranscript } from "./auth.js";

const ALGORITHM = "ml-dsa-65";
const DOMAIN = "AVAIRA-GATEWAY-EXECUTE-ML-DSA-65-V1\0";
const AUDIENCE = /^[A-Za-z0-9_.:-]{1,128}$/;
const SPKI_PEM = /^-----BEGIN PUBLIC KEY-----\r?\n(?:[A-Za-z0-9+/=]+\r?\n)+-----END PUBLIC KEY-----$/;
const SIGNATURE_BYTES = 3309;
const SIGNATURE_BASE64URL = /^[A-Za-z0-9_-]{4412}$/;

function validateAudience(audience: string): void {
  if (!AUDIENCE.test(audience)) throw new Error("Invalid gateway PQ deployment audience");
}

function payload(audience: string, transcript: ExecuteTranscript): Buffer {
  // The full action is signed as well: the new proof does not depend on the old
  // fixed-length body hash for collision resistance. Separators cannot occur in
  // audience/canonical fields, and JSON serialization escapes control characters.
  return Buffer.from(`${DOMAIN}${audience}\0${transcript.canonical}\0${transcript.actionJson}`, "utf8");
}

/** Operator-provisioned key trust. Request-supplied public keys are never consulted. */
export class GatewayPostQuantumPolicy {
  readonly #keys = new Map<string, KeyObject>();

  constructor(private readonly audience: string, publicKeys: unknown) {
    validateAudience(audience);
    if (publicKeys === null || typeof publicKeys !== "object" || Array.isArray(publicKeys)) {
      throw new Error("Gateway PQ key file must map agent IDs to ML-DSA-65 public PEMs");
    }
    const fingerprints = new Set<string>();
    for (const [agentId, pem] of Object.entries(publicKeys)) {
      if (!isExecutionAgentId(agentId) || typeof pem !== "string" || !SPKI_PEM.test(pem.trim())) {
        throw new Error("Gateway PQ key file has an invalid agent ID or public PEM");
      }
      let key: KeyObject;
      try {
        key = createPublicKey(pem);
      } catch {
        throw new Error(`Could not parse the PQ public key for agent ${agentId}; use a Node.js runtime with ML-DSA support`);
      }
      if (String(key.asymmetricKeyType) !== ALGORITHM) {
        throw new Error(`The PQ public key for agent ${agentId} must be ML-DSA-65`);
      }
      const fingerprint = createHash("sha256").update(key.export({ type: "spki", format: "der" })).digest("hex");
      if (fingerprints.has(fingerprint)) throw new Error("Gateway PQ public keys must be unique per agent");
      fingerprints.add(fingerprint);
      this.#keys.set(agentId, key);
    }
    if (this.#keys.size === 0) throw new Error("Required gateway PQ mode needs at least one pinned public key");
  }

  verify(agentId: string, transcript: ExecuteTranscript, presented: string): boolean {
    const key = this.#keys.get(agentId);
    if (!key || !SIGNATURE_BASE64URL.test(presented)) return false;
    const signature = Buffer.from(presented, "base64url");
    if (signature.length !== SIGNATURE_BYTES) return false;
    try {
      return verify(null, payload(this.audience, transcript), key, signature);
    } catch {
      // Unavailable crypto/provider or malformed proof: never downgrade to HMAC-only.
      return false;
    }
  }
}

/** Load deployment policy at startup; a partial configuration never means legacy mode. */
export function loadGatewayPostQuantumPolicy(env: NodeJS.ProcessEnv): GatewayPostQuantumPolicy | undefined {
  const { GATEWAY_PQ_MODE: mode, GATEWAY_PQ_AUDIENCE: audience, GATEWAY_PQ_PUBLIC_KEYS_FILE: keysFile } = env;
  if (mode === undefined || mode === "off") {
    if (audience !== undefined || keysFile !== undefined) {
      throw new Error("Gateway PQ trust settings require GATEWAY_PQ_MODE=required");
    }
    return undefined;
  }
  if (mode !== "required") throw new Error("GATEWAY_PQ_MODE must be off or required");
  if (!audience || !keysFile) throw new Error("Required gateway PQ mode needs a deployment audience and public keys file");
  let publicKeys: unknown;
  try {
    publicKeys = JSON.parse(readFileSync(keysFile, "utf8"));
  } catch {
    throw new Error("Gateway PQ public keys file must be readable JSON");
  }
  return new GatewayPostQuantumPolicy(audience, publicKeys);
}

/** Agent-side helper; use alongside the existing HMAC, never instead of it. */
export function signGatewayPostQuantumRequest(transcript: ExecuteTranscript, audience: string, key: KeyObject): string {
  validateAudience(audience);
  if (key.type !== "private" || String(key.asymmetricKeyType) !== ALGORITHM) {
    throw new Error("Gateway PQ request signing requires an ML-DSA-65 private key");
  }
  return sign(null, payload(audience, transcript), key).toString("base64url");
}
