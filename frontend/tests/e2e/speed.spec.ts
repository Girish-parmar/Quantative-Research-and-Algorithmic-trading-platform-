import type { Page } from "@playwright/test";
import { as, expect, screens, test } from "./helpers";
import { database, python, pythonAside } from "./stack/stack";
import { box, call, openAccount } from "./strategies";

/** The budgets of the test plan, section 6, and the time of the reads from the error document, section 7. */
test.use(as("trader"));
test.describe.configure({ mode: "default" });

/** 500 made-up shares in one account. Their prices change once a second for a while. */
const held = (account: string, work: string) => `
import asyncio, os, random
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4
from sqlalchemy import text
from quantdesk.apps.wiring import build_container
from quantdesk.core.clock import SystemClock
from quantdesk.core.config import settings_from_environment
from quantdesk.core.domain import Fill, Side
from quantdesk.instruments.models import Instrument, Kind
from quantdesk.portfolio.models import Details
IDS = [UUID(int=0x500000 + n) for n in range(500)]

async def main():
    c = build_container(settings_from_environment(os.environ), SystemClock())
    account, now = UUID("${account}"), c.clock.now()
    try:
${work.trim().split("\n").map((line) => `        ${line}`).join("\n")}
    finally:
        await c.close()

asyncio.run(main())
`;

const BUY = `
since = datetime(2020, 1, 1, tzinfo=UTC)
known = await c.instruments.get_many(IDS, now)
await c.instruments.add_many([(Instrument(key, Kind.SHARE, f"Q{chr(65 + n // 26)}{chr(65 + n % 26)}Z", "NYSE", "USD", D(1), D("0.01"), since), {}) for n, key in enumerate(IDS) if key not in known])
await c.portfolio.deposit(account, D(1000000), Details(now, "start", "t"))
async with c.database.transaction() as session:
    await session.execute(text("insert into live_prices (instrument_id) select unnest(cast(:ids as uuid[])) on conflict do nothing"), {"ids": IDS})
    await session.execute(text("update live_prices set bid = 100, ask = 100.02, bid_size = 9, ask_size = 9, last = 100, priced_at = now(), received_at = now() where instrument_id = any(:ids)"), {"ids": IDS})
for key in IDS:
    await c.portfolio.record_fill(account, Fill(uuid4().hex, "o", key, Side.BUY, D(10), D("100.01"), D(0), now), Details(now, "", "t"))`;

const MOVE = `
for turn in range(20):
    await asyncio.sleep(1)
    async with c.database.transaction() as session:
        await session.execute(text("update live_prices set bid = 100 + :up, ask = 100.02 + :up, last = 100 + :up, priced_at = now(), received_at = now() where instrument_id = any(:ids)"), {"ids": IDS, "up": turn + 1})`;

/** Writes down how long the page could not draw, from now on. */
const watch = (page: Page) => page.evaluate(() => {
  const gaps: number[] = [];
  let last = performance.now();
  const look = (now: number) => { gaps.push(now - last); last = now; requestAnimationFrame(look); };
  requestAnimationFrame(look);
  (window as unknown as { gaps: number[] }).gaps = gaps;
});
const longest = (page: Page) => page.evaluate(() => Math.max(...(window as unknown as { gaps: number[] }).gaps));

test("the dashboard is ready within 2.5 seconds on a normal connection", async ({ page, browserName }) => {
  test.skip(browserName !== "chromium", "only this browser can slow the network down");
  const { id } = await openAccount(page);
  const wire = await page.context().newCDPSession(page);
  // 10 Mbit/s and 40 ms, as Lighthouse uses for a normal line at a desk.
  await wire.send("Network.emulateNetworkConditions", { offline: false, latency: 40, downloadThroughput: 10e6 / 8, uploadThroughput: 10e6 / 8 });
  await wire.send("Network.setCacheDisabled", { cacheDisabled: true });
  const times: number[] = [];
  for (let run = 0; run < 5; run += 1) {
    await page.goto("about:blank");
    const begin = Date.now();
    await page.goto(`/?account=${id}`, { waitUntil: "commit" });
    await expect(box(page, "Account").first()).toContainText("Open profit");
    await expect(page.getByText("There is no open alert.").or(page.getByRole("region", { name: "Open alerts" }).getByRole("table")).first()).toBeVisible();
    await expect(page.getByText("Loading")).toHaveCount(0);
    times.push(Date.now() - begin);
  }
  console.log(`Dashboard ready after ${times.join(", ")} ms`);
  expect(Math.max(...times)).toBeLessThan(2_500);
});

test("500 instruments that change once a second do not freeze the page", async ({ page }) => {
  test.setTimeout(180_000);
  const { id } = await openAccount(page);
  python(held(id, BUY));
  try {
    await page.goto(`/portfolio?account=${id}`);
    const holdings = box(page, "Holdings").first();
    await expect(holdings.getByRole("row")).toHaveCount(501, { timeout: 20_000 });
    const profit = page.locator("dl > div").filter({ hasText: "Open profit" }).getByRole("definition").first();
    const ofStrategy = box(page, "Profit by strategy").first().getByRole("row").nth(1);
    const seen = new Set<string>();
    const split = new Set<string>();
    await watch(page);
    const prices = { moving: true };
    const work = pythonAside(held(id, MOVE)).finally(() => { prices.moving = false; });
    const field = page.getByLabel("Reference").or(page.getByRole("textbox")).first();
    for (let turn = 0; prices.moving; turn += 1) {
      seen.add(await profit.innerText());
      split.add(await ofStrategy.innerText());
      await field.fill(`typing ${String(turn)}`, { timeout: 1_000 });
      await page.waitForTimeout(500);
    }
    const gap = await longest(page);
    await work;
    console.log(`Longest time without a new picture: ${gap.toFixed(0)} ms. Values seen: ${String(seen.size)}`);
    expect(seen.size, "the profit follows the prices").toBeGreaterThan(3);
    expect(split.size, "so does the profit of each strategy").toBeGreaterThan(3);
    expect(gap).toBeLessThan(500);
  } finally {
    database("delete from live_prices where instrument_id >= '00000000-0000-0000-0000-000000500000' and instrument_id < '00000000-0000-0000-0000-000000500200'");
  }
});

test("19 of 20 reads of the server take less than 300 ms", async ({ page }) => {
  test.setTimeout(120_000);
  const { id } = await openAccount(page);
  const times: number[] = [];
  const slow: string[] = [];
  for (const path of ["portfolio", `portfolio/${id}`, `portfolio/${id}/proof`, `performance/${id}`, `performance/${id}/days`, "strategies", `strategies/deployments?account_id=${id}`, "notifications", `orders?account_id=${id}`, `risk/usage/${id}`, "risk/limits", "scans", "live", "settings", "auth/session", "backtests", "models"]) {
    for (let turn = 0; turn < 12; turn += 1) {
      const begin = performance.now();
      const reply = await call(page, path);
      const took = performance.now() - begin;
      expect(reply.status, path).toBe(200);
      times.push(took);
      if (took >= 300) slow.push(`${path}: ${took.toFixed(0)}`);
    }
  }
  const sorted = times.toSorted((one, other) => one - other);
  const at = sorted[Math.floor(sorted.length * 0.95)] ?? Infinity;
  console.log(`${String(times.length)} reads: 95% under ${at.toFixed(0)} ms, the slowest ${(sorted.at(-1) ?? 0).toFixed(0)} ms. ${slow.join("; ")}`);
  expect(at).toBeLessThan(300);
});

test("every button, link and field of every screen is reached with the keyboard, and the place is visible", async ({ page, browserName }) => {
  test.skip(browserName === "webkit", "it leaves links out of the Tab order unless the person turns that on");
  test.setTimeout(240_000);
  for (const path of [...(await screens(page)), "/strategies/new"]) {
    await page.goto(path);
    await expect(page.locator("#content h1")).toHaveCount(1);
    await expect(page.getByText("Loading")).toHaveCount(0);
    const wanted = await page.evaluate(() => {
      const all = [...document.querySelectorAll<HTMLElement>("a[href], button, input, select, textarea, summary, [tabindex]")];
      const usable = all.filter((item) => item.checkVisibility({ visibilityProperty: true }) && item.tabIndex >= 0 && !(item as HTMLButtonElement).disabled && !item.closest("[inert]"));
      usable.forEach((item, place) => { item.dataset.place = String(place); });
      (document.activeElement as HTMLElement | null)?.blur();
      return usable.map((item) => item.outerHTML.slice(0, 120));
    });
    const reached = new Set<number>();
    const invisible: string[] = [];
    for (let step = 0; step < wanted.length + 40 && reached.size < wanted.length; step += 1) {
      await page.keyboard.press("Tab");
      const now = await page.evaluate(() => {
        const item = document.activeElement as HTMLElement | null;
        if (!item?.dataset.place) return null;
        const { outlineStyle, outlineWidth, boxShadow } = getComputedStyle(item);
        return { place: Number(item.dataset.place), seen: (outlineStyle !== "none" && parseFloat(outlineWidth) > 0) || boxShadow !== "none" };
      });
      if (!now) continue;
      reached.add(now.place);
      if (!now.seen) invisible.push(wanted[now.place] ?? "");
    }
    expect(wanted.filter((_, place) => !reached.has(place)), `not reached on ${path}`).toEqual([]);
    expect(invisible, `no visible place on ${path}`).toEqual([]);
  }
});
