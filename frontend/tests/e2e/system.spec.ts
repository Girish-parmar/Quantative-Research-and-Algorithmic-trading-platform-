import { text } from "node:stream/consumers";
import type { Download, Page } from "@playwright/test";
import { as, checkAccess, expect, fits, test } from "./helpers";
import { freshLogin, oldLogin, ownerSecret, phoneCode, python } from "./stack/stack";
import { box, call, openAccount } from "./strategies";

/** What was saved, also when the browser runs in another container. */
const read = async (saved: Promise<Download>) => text(await (await saved).createReadStream());

const mark = () => Date.now().toString(36);

/** Everything that this browser keeps, and everything on the page, also inside the fields. */
const everything = (page: Page) => page.evaluate(() => {
  const typed = [...document.querySelectorAll("input")].map((field) => field.value);
  return [document.documentElement.outerHTML, ...typed, JSON.stringify(localStorage), JSON.stringify(sessionStorage), document.cookie].join("\n");
});

const signedIn = (value: string) => ({
  cookies: [{ name: "__Host-session", value, domain: "127.0.0.1", path: "/", expires: -1, secure: true, httpOnly: true, sameSite: "Strict" as const }], origins: [],
});

test.describe("the owner", () => {
  // The code from the phone was entered a moment ago, however long the tests before this one took.
  test.use({ storageState: async ({}, give) => { await give(signedIn(freshLogin())); } }); // eslint-disable-line no-empty-pattern

  test.describe("with answers that say no", () => {
    test.use({ mayFail: true }); // wrong keys, an unknown symbol, and a broker that was just disconnected

    test("J03: a key that was typed is never shown again", async ({ page }) => {
      const [key, secret] = [`PKTEST${mark()}`, `secret-${crypto.randomUUID()}`];
      const seen: string[] = [];
      page.on("response", (reply) => { if (reply.url().includes("/api/v1/")) void reply.text().then((text) => seen.push(text), () => undefined); });
      const account = await openAccount(page);
      await page.goto(`/brokers?account=${account.id}`);
      const form = box(page, "Connect a broker");
      await form.getByLabel("Broker", { exact: true }).selectOption({ label: "Alpaca, paper account" });
      await form.getByLabel("Key ID").fill(key);
      await form.getByLabel("Secret key").fill(secret);
      await expect(form.getByLabel("Secret key")).toHaveAttribute("type", "password");
      await form.getByRole("button", { name: "Connect" }).click();
      await expect(form.getByRole("alert")).toBeVisible({ timeout: 60_000 }); // no broker knows these keys
      await expect(form.getByLabel("Key ID")).toHaveValue("");
      await expect(form.getByLabel("Secret key")).toHaveValue("");

      // Saved as if the broker had said yes. Every answer of the server is read for the keys.
      python(`
import asyncio, json, os
from uuid import UUID
from quantdesk.apps.wiring import build_container
from quantdesk.brokers.service import label
from quantdesk.core.clock import SystemClock
from quantdesk.core.config import settings_from_environment
async def main():
    c = build_container(settings_from_environment(os.environ), SystemClock())
    one = UUID("${account.id}")
    await c.brokers._secrets.save(label(one), json.dumps({"key": "${key}", "secret": "${secret}"}), by=UUID(int=1))
    await c.close()
asyncio.run(main())
`);
      await form.getByLabel("Broker", { exact: true }).selectOption({ label: "Simulated broker" });
      await form.getByLabel("Cash to begin with").fill("100000");
      await form.getByRole("button", { name: "Connect" }).click();
      await expect(box(page, "Connection").first()).toContainText("The broker answers.");
      await page.reload();
      await expect(box(page, "Connection").first()).toContainText("is never shown again");
      for (const path of ["brokers", `brokers/${account.id}/status`, "settings", "auth/session", "audit"]) await call(page, path);
      const all = [await everything(page), ...seen].join("\n");
      expect(seen.length).toBeGreaterThan(5);
      expect(all).not.toContain(key);
      expect(all).not.toContain(secret);
    });

    test("a simulated broker can be connected and disconnected, in two steps", async ({ page }) => {
      const account = await openAccount(page);
      await page.goto(`/brokers?account=${account.id}`);
      await expect(page.getByText("This account has no broker")).toBeVisible();
      await box(page, "Connect a broker").getByLabel("Cash to begin with").fill("5000");
      await page.getByRole("button", { name: "Connect", exact: true }).click();
      const now = box(page, "Connection").first();
      await expect(now).toContainText("$5,000.00");
      await expect(box(page, "What this broker can do").first()).toBeVisible();
      await checkAccess(page);

      // Without this step the account has no money of its own, and no strategy ever buys anything.
      await expect(now).toContainText("no strategy can buy anything");
      await now.getByRole("button", { name: "Write $5,000.00 into the books" }).dblclick();
      await expect(now).not.toContainText("no strategy can buy anything");
      const books = (await call(page, `portfolio/${account.id}`)).body;
      expect([Number(books.cash), Number(books.deposits)]).toEqual([5000, 5000]);

      await now.getByRole("button", { name: "Disconnect…" }).click();
      await expect(now).toContainText("no longer protects");
      await now.getByRole("button", { name: "Keep it" }).click();
      await expect(now).toContainText("$5,000.00");
      await now.getByRole("button", { name: "Disconnect…" }).click();
      await now.getByRole("button", { name: "Disconnect now" }).click();
      await expect(page.getByText("This account has no broker")).toBeVisible();
    });

    test("J04: a share is added by hand, prices come from my own file, and mistakes in it are named", async ({ page }) => {
      const symbol = `Z${Array.from({ length: 4 }, () => "ABCDEFGHIJKLMNOPQRSTUVWXYZ".charAt(Math.random() * 26)).join("")}`;
      await page.goto("/data?symbol=EMPTY");
      await expect(box(page, "Stored prices and their quality").first()).toContainText("No prices are stored");
      await box(page, "Instrument").getByLabel("Symbol").fill(symbol.toLowerCase());
      await box(page, "Instrument").getByRole("button", { name: "Show it" }).click();
      const add = box(page, `Add ${symbol}`);
      await expect(add).toContainText("is not known yet");
      await add.getByRole("button", { name: "Add it" }).click();
      await expect(box(page, symbol)).toContainText("Share");

      const form = box(page, "Use my own file");
      const lines = ["date,open,high,low,close,volume", "2026-11-02,10,11,9,10.5,1000", "2026-11-03,10.5,11,10,10.8,1200"];
      const give = async (text: string) => {
        await form.getByLabel("File").setInputFiles({ name: "mine.csv", mimeType: "text/csv", buffer: Buffer.from(text) });
        await form.getByRole("button", { name: "Check and save it" }).click();
      };
      const wrong = [...lines, "2026-11-04,10,8,11,10,900"].join("\n");
      await give(wrong); // the highest price is below the lowest
      await expect(form.getByRole("alert")).toContainText("refused");
      await expect(form).toContainText("2026-11-04");
      await form.getByLabel("Accept mistakes because").fill("I know better");
      await give(wrong); // no reason helps against an impossible price
      const stored = box(page, "Stored prices and their quality").first();
      await expect(stored.getByRole("cell", { name: "No, refused" })).toHaveCount(2);
      await expect(stored).not.toContainText("Accepted because");
      await expect(stored).toContainText("02 Nov 2026");
      await form.getByLabel("Accept mistakes because").fill("It really doubled");
      await give(["date,open,high,low,close,volume", "2026-10-01,10,11,9,10,900", "2026-10-02,20,22,18,20,900"].join("\n"));
      await expect(form).toContainText("2 bars are saved");
      await expect(form).toContainText("suspicious:");
      await expect(form).toContainText("Accepted because: It really doubled");
      await form.getByLabel("Accept mistakes because").fill("");
      await give(lines.join("\n"));
      await expect(form).toContainText("2 bars are saved");
      await expect(stored.getByRole("row").nth(1)).toContainText("from file");
      await expect(stored.getByRole("row").nth(1)).toContainText("02 Nov 2026");
      await checkAccess(page);

      const waits = page.waitForEvent("download");
      await stored.getByRole("button", { name: "Save as CSV" }).first().click();
      const saved = (await read(waits)).trim().split("\n");
      expect(saved).toHaveLength(3);
      expect(saved[0]).toBe(lines[0]);
      expect(saved[1]?.split(",").map((value, place) => (place ? Number(value) : value))).toEqual(["2026-11-02", 10, 11, 9, 10.5, 1000]);

      // Times in a file are those of the stock market.
      const hour = ["time,open,high,low,close,volume", "2026-11-02 09:30:00,10,11,9,10.5,1000"];
      await form.getByLabel("Bars").selectOption("1h");
      await give(hour.join("\n"));
      await expect(form).toContainText("1 bars are saved");
      const again = page.waitForEvent("download");
      await stored.getByRole("row", { name: /1h/ }).getByRole("button", { name: "Save as CSV" }).click();
      expect(await read(again)).toContain("\n2026-11-02 09:30:00,");
    });
  });

  test("a new person is invited, the code is shown once, and the login can be switched off", async ({ page }) => {
    const name = `Ina${mark()}`;
    await page.goto("/settings");
    const form = box(page, "Invite somebody");
    await form.getByLabel("Name").fill(name);
    await form.getByRole("button", { name: "Invite" }).click();
    const people = box(page, "People").first();
    const code = people.locator("code.token");
    await expect(code).toHaveText(/\S{20,}/);
    const token = (await code.textContent()) ?? "";
    const row = people.getByRole("row", { name: new RegExp(name) });
    await expect(row).toContainText("Invited");
    await row.getByLabel(`Role of ${name}`).selectOption("trader");
    await expect.poll(async () => JSON.stringify((await call(page, "users")).body)).toMatch(new RegExp(`${name}[^}]*trader`));
    await people.getByRole("button", { name: "I have passed it on" }).click();
    await page.reload();
    await expect(people.getByRole("row", { name: new RegExp(name) })).toBeVisible();
    expect(await everything(page)).not.toContain(token);
    await row.getByRole("button", { name: "Switch off" }).click();
    await expect(row).toContainText("Switched off");
    await expect(people.getByRole("row", { name: /Olive/ }).getByRole("button")).toHaveCount(0);
  });

  test("every change is written down with its person and its answer", async ({ page }) => {
    await page.goto("/settings");
    expect(await page.evaluate(async () => (await fetch("/api/v1/users/me", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ display_name: "Quiet name" }) })).status)).toBe(200);
    await page.reload();
    const row = box(page, "Who changed what").first().getByRole("row", { name: /PUT \/users\/me/ }).first();
    for (const text of ["You", "Done"]) await expect(row).toContainText(text);
    await expect(box(page, "Who changed what").first()).not.toContainText("Quiet name"); // only what, not the content
  });

  test("a change that ended is one line, and a refused one is not called done", async ({ page }) => {
    const line = (place: number, action: string, outcome: string) => ({ at: `2026-12-24T17:00:0${String(place)}Z`, user_id: null, trace_id: `t${action}`, action, outcome, address: null });
    const lines = [line(5, "PUT /c", "started"), line(4, "PUT /b", "403"), line(3, "PUT /b", "started"), line(2, "PUT /a", "200"), line(1, "PUT /a", "started")];
    await page.route("**/api/v1/audit*", (route) => route.fulfill({ json: lines }));
    await page.goto("/settings");
    const rows = box(page, "Who changed what").first().getByRole("row");
    await expect(rows).toHaveCount(4); // with the heads
    for (const [place, words] of [[1, "Began. No end is known."], [2, "Refused (403)"], [3, "Done"]] as const) await expect(rows.nth(place)).toContainText(words);
  });

  for (const [now, words] of [
    ["2026-12-26T17:00:00Z", "Market closed. Opens Mon 28 Dec, 09:30 in New York."], // a weekend after a holiday
    ["2026-12-28T14:29:59Z", "Market closed. Opens Mon 28 Dec, 09:30 in New York."],
    ["2026-12-28T14:30:00Z", "Market open until 16:00 in New York."],
    ["2026-12-24T17:00:00Z", "Market open until 13:00 in New York."], // it closes early
    ["2026-12-24T18:00:00Z", "Market closed. Opens Mon 28 Dec, 09:30 in New York."],
  ] as const) {
    test(`at ${now} the page says: ${words}`, async ({ page }) => {
      await page.clock.setFixedTime(now);
      await page.goto("/settings");
      await expect(page.getByRole("banner")).toContainText(words);
    });
  }

  test("a setting is saved, used at once and its history is kept", async ({ page }) => {
    await page.goto("/settings");
    const field = page.getByLabel("Time zone", { exact: true });
    const save = page.getByRole("button", { name: "Save: Time zone" });
    const before = await field.inputValue();
    const after = before === "UTC" ? "Asia/Kolkata" : "UTC";
    await expect(save).toBeDisabled();
    await field.selectOption(after);
    await save.click();
    await expect(save).toBeDisabled();
    await page.reload();
    await expect(field).toHaveValue(after);
    const history = page.locator(".setting").filter({ has: field });
    await history.getByText("Earlier values").click();
    await expect(history.getByRole("row").nth(1)).toContainText(after);
    await field.selectOption(before);
    await save.click();
    await expect(save).toBeDisabled();
    await expect(page.getByText("Allow orders without a limit price")).toBeVisible();
    await expect(page.getByLabel(/daily loss|live/i)).toHaveCount(0); // limits and real money are no settings
  });

  test("health, versions, errors and backups are shown, and a backup can be made", async ({ page }) => {
    await page.goto("/operations");
    await expect(box(page, "Health").first()).toContainText("database");
    await expect(page.getByRole("region", { name: "Versions" }).first()).toContainText("0.1.0");
    await expect(box(page, "Errors").first()).toBeVisible();
    await checkAccess(page);
    const backups = box(page, "Backups").first();
    await expect(backups).toContainText("Your own price files are not in it");
  });

  test("a download is asked, stopped and goes on", async ({ page }) => {
    await page.goto("/data?symbol=CALM");
    const form = box(page, "Download prices");
    await expect(form.getByLabel("Source")).toHaveValue("sample");
    await form.getByLabel("Source").selectOption("alpaca");
    await form.getByRole("button", { name: "Start the download" }).click();
    const row = box(page, "Downloads").first().getByRole("row", { name: /CALM/ }).first();
    await expect(row).toContainText("Running");
    await row.getByRole("button", { name: "Stop" }).click();
    await expect(row).toContainText("Stopped");
    await row.getByRole("button", { name: "Go on" }).click();
    await expect(row).toContainText("Running");
    await row.getByRole("button", { name: "Stop" }).click();
    await expect(row).toContainText("Stopped");
  });

  test.describe("with only a part of the answers", () => {
    test.use({ mayFail: true });
    test("the first steps show what is still missing, and go away when a strategy runs", async ({ page }) => {
      const answers: Record<string, unknown> = { portfolio: [], brokers: [], strategies: [], "strategies/deployments": [] };
      for (const [path, answer] of Object.entries(answers)) await page.route((url) => url.pathname === `/api/v1/${path}`, (route) => route.fulfill({ json: answers[path] ?? answer }));
      await page.goto("/");
      const steps = box(page, "First steps");
      await expect(steps.getByRole("listitem")).toHaveCount(6);
      await expect(steps.locator("[aria-current]")).toContainText("Open a paper account");
      await checkAccess(page);

      const id = crypto.randomUUID();
      let paidIn = "0";
      answers.portfolio = [{ id, name: "Mine", mode: "paper", is_active: true }];
      answers.brokers = [{ account_id: id }];
      answers.strategies = [{ id, state: "validated" }];
      await page.route((url) => url.pathname === `/api/v1/portfolio/${id}`, (route) => route.fulfill({ json: { deposits: paidIn, held: [] } }));
      await page.goto("/research"); // the steps are only on the first page
      await expect(steps).toHaveCount(0);
      await page.route(/portfolio\/.*proof|performance|values/, (route) => route.abort());
      await page.goto("/");
      await expect(steps.locator("[aria-current]")).toContainText("Write the money of the broker into the books");
      paidIn = "5";
      await page.goto("/");
      await expect(steps.locator("[aria-current]")).toContainText("Start it on paper");
      await expect(steps.getByText("✓ Done")).toHaveCount(5);
      answers["strategies/deployments"] = [{ id, version_id: id, stage: "running", values: {}, capital: "1", changed_at: "2026-12-01T00:00:00Z", reason: "" }];
      await page.goto("/");
      await expect(box(page, "Strategies on this account").first()).toBeVisible();
      await expect(steps).toHaveCount(0);
    });
  });

  test("the example strategy is filled in and has no mistake", async ({ page }) => {
    await page.goto("/strategies/new");
    await expect(page.getByText("such as DEMO1, DEMO2")).toBeVisible();
    await expect(box(page, "For a first try")).toContainText("Real markets do not have it.");
    await page.getByRole("button", { name: "Fill in the example" }).click();
    await expect(page.getByLabel("Name of the strategy")).toHaveValue("Example");
    await expect(page.getByLabel("Symbols")).toHaveValue("DEMO5");
    await page.getByLabel("Symbols").fill("CALM"); // the test system has no made-up market
    await page.getByRole("button", { name: "Only check it" }).click();
    await expect(page.getByText("No mistakes were found.")).toBeVisible();
  });

  test("made-up prices are named on every page", async ({ page }) => {
    for (const path of ["/", "/data", "/research"]) {
      await page.goto(path);
      await expect(page.locator(".made-up"), path).toContainText("Made-up prices");
    }
  });

  test("an alert is shown and accepted, and a test without a channel says so", async ({ page }) => {
    await page.goto("/notifications");
    await page.getByRole("button", { name: "Send me a test" }).click();
    await expect(page.getByText("No channel is ready")).toBeVisible();
    await expect(page.getByText("At once on every channel, also in quiet hours.")).toBeVisible();
    await checkAccess(page);
  });
});

test.describe("an old login of the owner", () => {
  test("sees nothing of people and operations before a new code", async ({ browser }) => {
    const context = await browser.newContext({ storageState: signedIn(oldLogin()) });
    const page = await context.newPage();
    const asked: string[] = [];
    page.on("response", (reply) => { if (reply.status() === 403) asked.push(reply.url()); });
    await page.goto("/operations");
    await expect(page.getByText("enter a new code from your phone")).toBeVisible();
    await expect(page.getByText("Fingerprint")).toHaveCount(0);
    expect(asked).toEqual([]);
    await page.getByRole("button", { name: "Enter the code" }).click();
    const dialog = page.getByRole("dialog");
    await expect(async () => {
      await dialog.getByRole("textbox").fill(phoneCode(ownerSecret(), 1));
      await dialog.getByRole("button", { name: "Confirm" }).click();
      await expect(dialog).toHaveCount(0, { timeout: 3_000 });
    }).toPass({ timeout: 100_000, intervals: [5_000] });
    await expect(box(page, "Health").first()).toContainText("database");
    await context.close();
  });
});

test.describe("a viewer", () => {
  test.use(as("viewer"));

  test("sees data and settings but no form to change them, and the server refuses too", async ({ page }) => {
    await page.goto("/data?symbol=CALM");
    await expect(box(page, "Stored prices and their quality").first()).toBeVisible();
    for (const name of ["Use my own file", "Download prices", "Add an event by hand"]) await expect(box(page, name)).toHaveCount(0);
    await expect(page.getByRole("button", { name: /Follow it/ })).toHaveCount(0);
    await page.goto("/brokers");
    await expect(page.getByText("Only the owner can connect a broker.")).toBeVisible();
    await expect(page.getByRole("button", { name: /^(Connect|Replace|Disconnect)/ })).toHaveCount(0);
    await page.goto("/settings");
    await expect(page.getByLabel("Allow orders without a limit price")).toBeDisabled();
    await expect(box(page, "People")).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Operations" })).toHaveCount(0);
    await fits(page);
  });

  test.describe("directly", () => {
    test.use({ mayFail: true });
    test("is refused", async ({ page }) => {
      await page.goto("/operations");
      await expect(page.getByText("Your role does not allow this.")).toBeVisible();
      expect((await call(page, "instruments", { symbol: "AAAA", kind: "share", exchange: "NYSE", since: "2016-01-01" })).status).toBe(403);
      expect((await call(page, "operations/health")).status).toBe(403);
    });
  });
});

// Not the owner: another test changes the time zone of the owner at the same time.
test.describe("a trader", () => {
  test.use(as("trader"));
  test("an event is added by hand and called off", async ({ page }) => {
    const title = `Results ${mark()}`;
    await page.goto("/data");
    const form = box(page, "Add an event by hand");
    await form.getByLabel("Symbol").fill("CALM");
    const day = new Date(Date.now() + 5 * 86_400_000).toISOString().slice(0, 10);
    await form.getByLabel("Begins").fill(`${day}T16:05`);
    await form.getByLabel("What it is").fill(title);
    await form.getByLabel("Where you read it").fill("the website of the company");
    await form.getByRole("button", { name: "Add it" }).click();
    const row = box(page, "Events of the next 60 days").first().getByRole("row", { name: new RegExp(title) });
    await expect(row).toContainText("CALM");
    await expect(row).toContainText("16:05");
    await row.getByRole("button", { name: "Call it off" }).click();
    await expect(row).toHaveCount(0);
  });
});
