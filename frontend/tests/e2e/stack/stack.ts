import { execFile, execFileSync } from "node:child_process";
import { createHash, createHmac, randomBytes } from "node:crypto";
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { type APIRequestContext, request } from "@playwright/test";
import { sampleData } from "./sample";

/**
 * The real application for browser tests: database, Redis and API, started with Docker Compose.
 *
 * E2E_KEEP=1 leaves it running, so that the next run starts at once.
 * E2E_COMPOSE names one more Compose file, for a computer that needs its own settings.
 */
const HERE = import.meta.dirname;
const ROOT = join(HERE, "../../../..");
const FOLDER = join(HERE, "../../../node_modules/.cache/e2e");
const SAVED = join(FOLDER, "environment.json");
const PHONE = join(FOLDER, "phone");
export const ADDRESS = "http://127.0.0.1:18000";
export const PAGE = "http://127.0.0.1:4173";
export const PASSWORD = "a long test password";
const SERVICES = ["api", "research"];

export type Role = "owner" | "trader" | "viewer";
export const stateOf = (role: Role) => join(FOLDER, `${role}.json`);

function environment(): Record<string, string> {
  mkdirSync(FOLDER, { recursive: true });
  if (!existsSync(SAVED)) {
    const made = {
      POSTGRES_PASSWORD: randomBytes(16).toString("hex"),
      APP_DB_PASSWORD: randomBytes(16).toString("hex"),
      MASTER_KEY: randomBytes(32).toString("base64"),
      API_PORT: "18000",
      POSTGRES_PORT: "0",
      REDIS_PORT: "0",
    };
    writeFileSync(SAVED, JSON.stringify(made), { mode: 0o600 });
  }
  return JSON.parse(readFileSync(SAVED, "utf8")) as Record<string, string>;
}

function command(words: string[]) {
  const files = [join(ROOT, "infra/docker-compose.yml"), join(HERE, "compose.yml")];
  if (process.env.E2E_COMPOSE) files.push(process.env.E2E_COMPOSE);
  const base = ["compose", "--project-name", "quantdesk-e2e", ...files.flatMap((file) => ["--file", file])];
  return { words: [...base, ...words], settings: { env: { ...process.env, ...environment() }, maxBuffer: 1e8, encoding: "utf8" } } as const;
}

export function compose(words: string[], input = ""): string {
  const { words: all, settings } = command(words);
  return execFileSync("docker", all, { ...settings, input, stdio: ["pipe", "pipe", "pipe"] });
}

/** Runs a Python program inside the API container. */
export const python = (program: string) => compose(["exec", "-T", "api", "python", "-"], program);

/** The same, while the test goes on. */
export const pythonAside = (program: string) => new Promise<string>((done, fail) => {
  const { words, settings } = command(["exec", "-T", "api", "python", "-"]);
  const running = execFile("docker", words, settings, (error, output) => { if (error) fail(new Error(error.message)); else done(output); });
  running.stdin?.end(program);
});

/** Changes the database as its owner. The application itself may not do these things. */
export const database = (words: string) => compose(["exec", "-T", "postgres", "sh", "-c", 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'], words);

/** The code that a phone would show. `later` counts steps of 30 seconds. */
export function phoneCode(secret: string, later = 0): string {
  const bits = Array.from(secret, (letter) => "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".indexOf(letter).toString(2).padStart(5, "0"));
  const key = Buffer.from(bits.join("").match(/.{8}/g)?.map((byte) => parseInt(byte, 2)) ?? []);
  const step = Buffer.alloc(8);
  step.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30_000) + later));
  const hash = createHmac("sha1", key).update(step).digest();
  const start = (hash.at(-1) ?? 0) & 15;
  return String((hash.readUInt32BE(start) & 0x7fffffff) % 1_000_000).padStart(6, "0");
}

/** A browser sends a protected cookie to this computer also without HTTPS. These requests need it by hand. */
export async function headers(caller: APIRequestContext): Promise<Record<string, string>> {
  const { cookies } = await caller.storageState();
  const Cookie = cookies.map((item) => `${item.name}=${item.value}`).join("; ");
  return { Origin: PAGE, ...(Cookie ? { Cookie } : {}) };
}

export async function post(caller: APIRequestContext, path: string, data: unknown): Promise<Record<string, string>> {
  const reply = await caller.post(`${ADDRESS}/api/v1/${path}`, { data, headers: await headers(caller) });
  if (!reply.ok()) throw new Error(`${path}: ${await reply.text()}`);
  return (await reply.json()) as Record<string, string>;
}

/** Accepts an invitation and signs in. The three codes of this minute are enough for both. */
export async function join_(caller: APIRequestContext, name: string, token: string): Promise<string> {
  const started = await post(caller, "auth/invitation/start", { token });
  const secret = started.code_secret ?? "";
  const left = 30_000 - (Date.now() % 30_000);
  if (left < 5_000) await new Promise((done) => { setTimeout(done, left); }); // else the first code can be too old on arrival
  await post(caller, "auth/invitation/finish", { token, password: PASSWORD, code: phoneCode(secret, -1) });
  await post(caller, "auth/login", { name, password: PASSWORD, code: phoneCode(secret) });
  return secret;
}

export async function invite(owner: APIRequestContext, name: string, role: Role): Promise<{ token: string; user_id: string }> {
  return (await post(owner, "users", { name, role })) as { token: string; user_id: string };
}

/** A second login of the owner. The last code from the phone was a moment ago, or an hour ago. */
export const freshLogin = () => login("0 hours");
export const oldLogin = () => login("1 hour");
function login(ago: string): string {
  const token = randomBytes(32).toString("base64url");
  const hash = createHash("sha256").update(token).digest("hex");
  database(`insert into sessions (id, token_hash, user_id, created_at, last_seen_at, confirmed_at)
    select gen_random_uuid(), '${hash}', id, now(), now(), now() - interval '${ago}' from users where role = 'owner'`);
  return token;
}
export const ownerSecret = () => readFileSync(PHONE, "utf8");

async function people(): Promise<void> {
  const output = compose(["exec", "-T", "api", "python", "-m", "quantdesk.apps.api", "create-owner", "Olive"]);
  const owner = await request.newContext();
  const secret = await join_(owner, "Olive", /Token: (\S+)/.exec(output)?.[1] ?? "");
  await owner.storageState({ path: stateOf("owner") });
  for (const [name, role] of [["Tom", "trader"], ["Vera", "viewer"]] as const) {
    const person = await request.newContext();
    await join_(person, name, (await invite(owner, name, role)).token);
    await person.storageState({ path: stateOf(role) });
    await person.dispose();
  }
  await owner.dispose();
  writeFileSync(PHONE, secret, { mode: 0o600 }); // only when everybody is ready
}

/** The running system can be used again if its owner can confirm with a new code. */
async function stillGood(): Promise<boolean> {
  try {
    const caller = await request.newContext({ storageState: stateOf("owner") });
    const secret = readFileSync(PHONE, "utf8");
    for (const later of [-1, 0, 1]) {
      const data = { code: phoneCode(secret, later) };
      const reply = await caller.post(`${ADDRESS}/api/v1/auth/confirm`, { data, headers: await headers(caller) });
      if (reply.ok()) return true;
    }
  } catch {
    // not running, or never started
  }
  return false;
}

/** After all tests: the log of every container and the built pages are searched for each secret of this run. */
function noSecretStaysBehind(): void {
  const made = environment();
  const cookies = (["owner", "trader", "viewer"] as const).flatMap((role) => (JSON.parse(readFileSync(stateOf(role), "utf8")) as { cookies: { value: string }[] }).cookies.map((item) => item.value));
  const secrets = Object.entries({
    "password of the database owner": made.POSTGRES_PASSWORD, "database password": made.APP_DB_PASSWORD, "master key": made.MASTER_KEY,
    "password of a person": PASSWORD, "secret of a phone": ownerSecret(), ...Object.fromEntries(cookies.map((value, i) => [`login ${String(i + 1)}`, value])),
  });
  const built = join(HERE, "../../../dist");
  const files = readdirSync(built, { recursive: true, withFileTypes: true }).filter((file) => file.isFile()).map((file) => join(file.parentPath, file.name));
  const places = { "the logs": compose(["logs", "--no-color"]), "the built pages": files.map((file) => readFileSync(file, "latin1")).join("\n") };
  if (!places["the logs"].includes("http.request") || !places["the built pages"].includes("Sign in")) throw new Error("The search for secrets has nothing to search in.");
  if (files.some((file) => file.endsWith(".map"))) throw new Error("The built pages contain the source code.");
  const found = Object.entries(places).flatMap(([place, text]) => secrets.filter(([, secret]) => secret === undefined || secret === "" || text.includes(secret)).map(([name]) => `${name} in ${place}`));
  if (found.length) throw new Error(`Secrets stay behind: ${found.join(", ")}`);
}

export default async function start(): Promise<() => void> {
  const keep = Boolean(process.env.E2E_KEEP);
  if (!(keep && (await stillGood()))) {
    compose(["down", "--volumes"]);
    compose(["up", "--build", "--detach", "--wait", ...SERVICES]);
    sampleData();
    await people();
  }
  return () => {
    try {
      noSecretStaysBehind();
    } finally {
      if (!keep) compose(["down", "--volumes"]);
    }
  };
}
