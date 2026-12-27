import createClient from "openapi-fetch";
import type { components, paths } from "../api/generated/schema";

/** The client gives a pair of numbers as a list, so the names of the types say the same. */
type Lists<T> = T extends readonly (infer Item)[] ? Lists<Item>[] : T extends object ? { [Key in keyof T]: Lists<T[Key]> } : T;
export type Schemas = Lists<components["schemas"]>;

/** Every failure on a screen has this shape, also when the application cannot be reached. */
export class Problem extends Error {
  constructor(
    readonly code: string,
    message: string,
    readonly action = "",
    readonly traceId: string | null = null,
  ) {
    super(message);
  }
}

export const LOGIN_EXPIRED = "LOGIN_EXPIRED";
const CONFIRM_NEEDED = "ACCESS_CONFIRM_NEEDED";
const WAIT = 60_000;
const AWAY = 60_000;

let lastUse = Date.now();
for (const kind of ["pointerdown", "keydown", "wheel", "touchstart"]) {
  addEventListener(kind, () => (lastUse = Date.now()), { passive: true, capture: true });
}

const expired = new Set<() => void>();
/** Tells when the server no longer knows this login. */
export function onExpired(tell: () => void): () => void {
  expired.add(tell);
  return () => expired.delete(tell);
}

let ask: (() => Promise<boolean>) | null = null;
let asking: Promise<boolean> | null = null;
/** Names what asks the person for a new code from the phone. */
export function onConfirm(how: () => Promise<boolean>): () => void {
  ask = how;
  return () => { ask = null; };
}
/** Several requests at once ask only once. */
export function askCode(): Promise<boolean> {
  asking ??= (ask?.() ?? Promise.resolve(false)).finally(() => { asking = null; });
  return asking;
}

/** A change that needs a new code waits for it and is then sent again with the same key. */
async function send(request: Request): Promise<Response> {
  if (request.method === "GET") return once(request);
  const again = request.clone();
  const reply = await once(request);
  if (reply.status !== 403) return reply;
  const { code } = (await reply.clone().json()) as { code?: string };
  return code === CONFIRM_NEEDED && (await askCode()) ? once(again) : reply;
}

async function once(request: Request): Promise<Response> {
  // A page that nobody uses must not keep the login alive.
  if (Date.now() - lastUse > AWAY) request.headers.set("X-Background", "1");
  try {
    return await fetch(request, { signal: AbortSignal.any([request.signal, AbortSignal.timeout(WAIT)]) });
  } catch (error) {
    if (request.signal.aborted) throw error;
    throw new Problem("NOT_REACHED", "The application cannot be reached.", "Check that it is running and try again.");
  }
}

export const api = createClient<paths>({ baseUrl: location.origin, fetch: send });

type Reply<T> = { data?: T; error?: unknown; response: Response };

function named(error: unknown, status: number): Problem {
  if (typeof error === "object" && error !== null && "code" in error && "message" in error) {
    const { code, message, action, trace_id } = error as Schemas["FailedRequest"];
    return new Problem(code, message, action, trace_id);
  }
  return new Problem("NO_ANSWER", `The application gave no useful answer (${String(status)}).`, "Try again soon.");
}

/** The answer itself, or a `Problem`. */
export async function ok<T>(call: Promise<Reply<T>>): Promise<T> {
  const { data, error, response } = await call;
  if (response.ok) return data as T;
  const problem = named(error, response.status);
  if (problem.code === LOGIN_EXPIRED) for (const tell of expired) tell();
  throw problem;
}
