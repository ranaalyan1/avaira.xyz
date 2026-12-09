/** Server-side agent helper for signing a request before POSTing it to the gateway. */
import type { KeyObject } from "node:crypto";
import { executeTranscript, isExecuteRequest, sign, type ExecuteRequest } from "./auth.js";
import { signGatewayPostQuantumRequest } from "./post_quantum.js";

export function gatewayExecuteHeaders(
  request: ExecuteRequest,
  hmacKey: Buffer,
  postQuantum?: { audience: string; privateKey: KeyObject },
): Record<string, string> {
  if (!isExecuteRequest(request)) throw new Error("Invalid gateway execute request");
  if (hmacKey.length !== 32) throw new Error("Expected the agent's derived 32-byte HMAC key");
  const transcript = executeTranscript(request);
  // The agent only receives its derived HMAC key, not the installation seed.
  const headers: Record<string, string> = {
    "content-type": "application/json",
    "x-avaira-signature": sign(hmacKey, transcript.canonical),
  };
  if (postQuantum) {
    headers["x-avaira-pq-signature"] = signGatewayPostQuantumRequest(
      transcript, postQuantum.audience, postQuantum.privateKey,
    );
  }
  return headers;
}
