import type { Locator, Page } from "@playwright/test";
import { approved, box, call, saveStrategy } from "./strategies";
import { as, checkAccess, expect, fits, test } from "./helpers";
import { database, headers, oldLogin, ownerSecret, PAGE, phoneCode, python } from "./stack/stack";

test.use(as("trader"));

const EDGE = "00000000-0000-0000-0000-000000acbe00";
const CALM = "00000000-0000-0000-0000-000000acbe01";
type Entry = { book: string; amount: string };
type Line = { kind: string; entries: Entry[]; reason: string };

const dollars = (value: number) => new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", signDisplay: "negative" }).format(value);

async function openAccount(page: Page): Promise<{ id: string; name: string }> {
  const name = `Paper ${crypto.randomUUID().slice(0, 8)}`;
  await page.goto("/portfolio");
  const form = box(page, "Open a paper account");
  await form.getByLabel("Name of the account").fill(name);
  await form.getByRole("button", { name: "Open it" }).click();
  await expect(page).toHaveURL(/account=/);
  await expect(page.getByLabel("Account", { exact: true }).locator("option:checked")).toHaveText(`${name} (paper)`);
  return { id: new URL(page.url()).searchParams.get("account") ?? "", name };
}

/** What a broker would report: bought and sold shares, a fee that came later, and one that is not known yet. */
const trades = (account: string, version: string, fee: string) => python(`
import asyncio, os
from datetime import timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4
from quantdesk.apps.wiring import build_container
from quantdesk.core.clock import SystemClock
from quantdesk.core.config import settings_from_environment
from quantdesk.core.domain import Fill, Side
from quantdesk.portfolio.models import Details, SavedValue
from quantdesk.portfolio.repository import PortfolioRepository

async def main():
    c = build_container(settings_from_environment(os.environ), SystemClock())
    account, version, now = UUID("${account}"), UUID("${version}"), c.clock.now()
    lines = [("${CALM}", 10, "50.10", "0.35", None, 9), ("${CALM}", -4, "48.333333", "0.02", None, 8),
        ("${EDGE}", 7, "101.01", "0.35", version, 7), ("${EDGE}", -7, "103.07", "0.37", version, 6), ("${EDGE}", 3, "99.99", ${fee}, version, 5)]
    try:
        for share, quantity, price, fees, by, hours in lines:
            at = now - timedelta(hours=hours)
            fill = Fill(uuid4().hex, "o", UUID(share), Side.BUY if quantity > 0 else Side.SELL, D(abs(quantity)), D(price), None if fees is None else D(fees), at)
            await c.portfolio.record_fill(account, fill, Details(at, "", "t", strategy_version_id=by))
        await c.portfolio.record_interest(account, D("1.23"), Details(now, uuid4().hex, "t"))
        days = [d for d in c.calendar.sessions(now - timedelta(days=12), now) if d.closes < now][-5:]
        async with c.database.transaction() as session:
            for n in (0, 1, 3, 4):
                await PortfolioRepository(session).add_value(SavedValue(account, days[n].closes, D(10000 + n), D(9000), D(10000)))
    finally:
        await c.close()

asyncio.run(main())
`);

/** The newest prices, as the program that listens to the broker saves them. */
const price = (share: string, bid: string, ask: string) => database(`
  insert into live_prices (instrument_id) values ('${share}') on conflict do nothing;
  update live_prices set bid = ${bid}, ask = ${ask}, bid_size = 9, ask_size = 9, last = ${bid}, priced_at = now(), received_at = now() where instrument_id = '${share}';`);

/** Adds up every line by itself, only from what the ledger says. */
async function fromLedger(page: Page, account: string): Promise<Record<string, number>> {
  const { body } = await call(page, `portfolio/${account}/ledger?newest=1000`);
  const sums: Record<string, number> = {};
  for (const { book, amount } of (body as unknown as Line[]).flatMap((line) => line.entries)) sums[book] = (sums[book] ?? 0) + Number(amount);
  return sums;
}

const cells = async (where: Locator, name: string) => where.getByRole("row", { name: new RegExp(`^${name}`) }).getByRole("cell").allInnerTexts();

test("every total is the sum of the lines of the ledger, and a missing price is not a number", async ({ page }) => {
  test.setTimeout(90_000);
  const { id } = await openAccount(page);
  await expect(page.getByText("The ledger has no line yet, so every total is zero.")).toBeVisible();
  await expect(page.getByText("No edge was shown. No trade was closed yet.")).toBeVisible();
  const pay = box(page, "Pay in paper money");
  await pay.getByLabel("Amount").fill("10000");
  await pay.getByRole("button", { name: "Pay in" }).dblclick();
  await expect(box(page, "Account").getByText("$10,000.00 paid in")).toBeVisible();
  database("delete from live_prices");
  trades(id, (await saveStrategy(page, "Held", "EDGE")).id, "None");

  const totals = box(page, "Totals and the ledger").first();
  await expect(totals.getByText("All totals agree with the 7 lines of the ledger.")).toBeVisible();
  const sums = await fromLedger(page, id);
  const sign = { Cash: ["cash", 1], "Cost of what is held": ["holdings", 1], "Closed profit": ["trading_profit", -1], Fees: ["fees", 1], Dividends: ["dividends", -1], Interest: ["interest", -1], Corrections: ["corrections", -1], "Paid in": ["deposits", -1] } as const;
  for (const [name, [book, factor]] of Object.entries(sign)) {
    const right = dollars((sums[book] ?? 0) * factor);
    expect(await cells(totals, name), name).toEqual([name, right, right]);
  }
  expect(sums.fees).toBeCloseTo(1.09, 8);
  const facts = box(page, "Account").locator("dl.facts div");
  await expect(facts.nth(0)).toContainText(/Not known.*No price for/s);
  await expect(facts.nth(1)).toContainText(dollars(sums.cash ?? 0));
  await expect(facts.nth(2)).toContainText("Not known");
  await expect(facts.nth(3)).toContainText(dollars(-(sums.trading_profit ?? 0)));
  await expect(page.getByText("The broker has not told the fees of 1 trade yet.")).toBeVisible();

  price(CALM, "49.99", "50.01");
  price(EDGE, "100.99", "101.01");
  await page.reload();
  const value = (sums.cash ?? 0) + 6 * 50 + 3 * 101;
  await expect(facts.nth(0)).toContainText(dollars(value));
  await expect(facts.nth(2)).toContainText(dollars(6 * 50 + 3 * 101 - (sums.holdings ?? 0)));
  const profit = value - 10_000;
  await expect(box(page, "Where the profit comes from").locator("dl div").last()).toContainText(dollars(profit));
  await checkAccess(page);
  await page.setViewportSize({ width: 390, height: 800 });
  await fits(page);

  await page.goto(`/?account=${id}`);
  await expect(box(page, "Account").locator("dl.facts div").nth(0)).toContainText(dollars(value));
  await expect(page.getByText("All totals agree with the 7 lines of the ledger.")).toBeVisible();
});

test("the profit stands beside its costs, trades and attempts, and a day without a price is a hole", async ({ page }) => {
  const { id } = await openAccount(page);
  trades(id, (await saveStrategy(page, "Held", "EDGE")).id, '"0.30"');
  await page.reload();
  const so = box(page, "Trading so far");
  await expect(so.locator("dl.facts div").nth(0)).toContainText("$0.72");
  await expect(so.locator("dl.facts div").nth(1)).toContainText(/1.*2 open/s);
  await expect(so.locator("dl.facts div").nth(2)).toContainText("0");
  await expect(so.getByText("No edge was shown.")).toBeVisible();
  await expect(so.getByText(/Evidence of the days: (none|weak)\. Only 3 days/)).toBeVisible();
  await expect(page.getByText("How the options move")).toHaveCount(0); // only shares are held
  const chart = page.getByRole("figure", { name: "Value of the account" });
  await expect(chart.locator("figcaption")).toContainText(/Data time: .*Delay.*1 missing/s);
  await chart.getByText("Show as a table").click();
  const rows = chart.getByRole("row");
  await expect(rows).toHaveCount(6);
  await expect(rows.nth(3).getByRole("cell").nth(1)).toHaveText("missing");
  await expect(rows.nth(4).getByRole("cell").nth(1)).toHaveText("$10,003");
  await expect(box(page, "Closed trades").last().getByRole("row", { name: /EDGE/ })).toContainText("$13.70");
});

test("a new alert shows by itself, and is gone after it was seen", async ({ page }) => {
  const title = `Test alert ${crypto.randomUUID().slice(0, 8)}`;
  await page.goto("/");
  await expect(box(page, "Open alerts").getByRole("table").or(page.getByText("There is no open alert."))).toBeVisible();
  database(`insert into alerts (id, user_id, severity, code, title, body, created_at, attempts) select gen_random_uuid(), id, 'high', 'TEST', '${title}', 'Only a test.', now(), 0 from users where role = 'trader'`);
  const row = box(page, "Open alerts").getByRole("row", { name: new RegExp(title) });
  await expect(row).toContainText("Only a test.");
  await row.getByRole("button", { name: "I have seen it" }).click();
  await expect(row).toHaveCount(0);
  await expect.poll(() => database(`select accepted_at is not null from alerts where title = '${title}'`)).toContain("t");
});

test("an edge is only named with enough trades and a range above zero", async ({ page }) => {
  const { id } = await openAccount(page);
  let change = {};
  await page.route(new RegExp(`/api/v1/performance/${id}(\\?|$)`), async (route) => {
    const reply = await route.fetch();
    const body = (await reply.json()) as { trades: object };
    await route.fulfill({ response: reply, json: { ...body, trades: { ...body.trades, trades: 40, expectancy: "1", ...change } } });
  });
  const so = box(page, "Trading so far");
  const none = so.getByText("No edge was shown. Luck alone can explain this result.");
  for (const [expectancy_range, strength, edge] of [[[-0.4, 2.1], "enough_for_tests", false], [[0.3, 2.1], "weak", false], [[0.3, 2.1], "enough_for_tests", true]] as const) {
    change = { expectancy_range, evidence: { strength, reasons: [] } };
    await page.goto("/strategies");
    await page.goto(`/portfolio?account=${id}`);
    await expect(edge ? so.getByText("That can still be luck.") : none).toBeVisible();
    await expect(none).toHaveCount(edge ? 0 : 1);
  }
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test.describe("when something is wrong", () => {
  test.use({ mayFail: true });

  test("a total that does not agree with the ledger is shown in red on both screens", async ({ page }) => {
    const { id } = await openAccount(page);
    await page.route(new RegExp(`/api/v1/portfolio/${id}$`), async (route) => {
      const reply = await route.fetch();
      await route.fulfill({ response: reply, json: { ...((await reply.json()) as object), cash: "0.01" } });
    });
    for (const path of ["/portfolio", "/"]) {
      await page.goto(`${path}?account=${id}`);
      await expect(page.getByText("The totals do not agree with the ledger.")).toBeVisible();
    }
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("a position that does not agree with the ledger is shown in red on both screens", async ({ page }) => {
    const { id } = await openAccount(page);
    trades(id, (await saveStrategy(page, "Held", "EDGE")).id, '"0.30"');
    database(`update positions set quantity = 61 where account_id = '${id}' and instrument_id = '${CALM}'`);
    await page.reload();
    await expect(page.getByText("The totals do not agree with the ledger.")).toBeVisible();
    await expect(box(page, "Positions that do not agree").getByRole("row", { name: /CALM/ }).getByRole("cell")).toHaveText(["CALM", "By hand", "61", "6"]);
    await page.goto(`/?account=${id}`);
    await expect(page.getByText("The totals do not agree with the ledger.")).toBeVisible();
    await expect(page.getByText(/All totals agree/)).toHaveCount(0);
  });

  test("a correction needs a new code from the phone and is saved once with its reason", async ({ browser, page }) => {
    test.setTimeout(120_000);
    const { id } = await openAccount(page);
    const cookie = { name: "__Host-session", value: oldLogin(), domain: "127.0.0.1", path: "/", expires: -1, secure: true, httpOnly: true, sameSite: "Strict" } as const;
    const context = await browser.newContext({ storageState: { cookies: [cookie], origins: [] } });
    const mine = await context.newPage();
    await mine.goto(`/portfolio?account=${id}`);
    const form = box(mine, "Correct the ledger");
    await form.getByLabel("Change of the money").fill("-12.34");
    await form.getByLabel("Reason").fill("seen at the broker");
    const add = form.getByRole("button", { name: "Add the correction" });
    await add.click();
    const dialog = mine.getByRole("dialog", { name: "Confirm it with your phone" });
    await expect(dialog).toBeVisible();
    await checkAccess(mine);
    await dialog.getByRole("button", { name: "Do not do it" }).click();
    await expect(form.getByRole("alert")).toContainText("ACCESS_CONFIRM_NEEDED");
    await add.click();
    await dialog.getByLabel("Code from the phone").fill("000000");
    await dialog.getByRole("button", { name: "Confirm" }).click();
    await expect(dialog.getByRole("alert")).toBeVisible();
    // Each code works once, and the start of these tests may have used the newest one.
    await expect(async () => {
      await dialog.getByLabel("Code from the phone").fill(phoneCode(ownerSecret(), 1));
      await dialog.getByRole("button", { name: "Confirm" }).click();
      await expect(dialog).toBeHidden({ timeout: 3_000 });
    }).toPass({ timeout: 70_000, intervals: [15_000] });
    await expect(box(mine, "Ledger").first().getByRole("row", { name: /seen at the broker/ })).toContainText("-$12.34");
    const { body } = await call(mine, `portfolio/${id}/ledger`);
    expect((body as unknown as Line[]).filter((line) => line.reason === "seen at the broker")).toHaveLength(1);
    await context.close();
  });
});

test("J12: a strategy goes from its test to paper trading, and can be paused with a reason", async ({ page, browser }) => {
  test.setTimeout(180_000);
  const { id, name } = await openAccount(page);
  const strategy = await approved(page);
  await page.goto(`/strategies/${strategy.id}`);
  const start = box(page, "Start paper trading");
  await start.getByLabel("Paper account").selectOption({ label: name });
  await start.getByLabel("Money for this strategy").fill("5000");
  await start.getByRole("button", { name: "Start on paper" }).dblclick();
  await start.getByRole("link", { name: "See it on the dashboard" }).click();

  const line = box(page, "Strategies on this account").first().getByRole("row", { name: new RegExp(strategy.name) });
  await expect(line).toHaveCount(1);
  await expect(line).toContainText(/Running since/);
  await expect(line).toContainText("$5,000.00");
  const attempts = await call(page, `validations/trials/${strategy.id}`);
  await expect(line.getByRole("cell").nth(5)).toHaveText(String((attempts.body as unknown as unknown[]).length));
  await expect(line.getByRole("button", { name: /^Pause/ })).toBeDisabled();
  await page.getByLabel("Reason for a change").fill("news today");
  await line.getByRole("button", { name: /^Pause/ }).click();
  await expect(line).toContainText(/Paused since.*news today/s);
  await expect(line.getByRole("button", { name: /^Go on/ })).toBeDisabled(); // each change needs its own reason

  const viewer = await browser.newContext(as("viewer"));
  const other = await viewer.newPage();
  await other.goto(`/?account=${id}`);
  await expect(box(other, "Strategies on this account").first()).toContainText("news today");
  await expect(other.getByRole("button", { name: /^(Pause|Go on|Close)/ })).toHaveCount(0);
  const refused = await viewer.request.post(`${PAGE}/api/v1/portfolio/${id}/deposits`, { data: { amount: "1", reference: "x" }, headers: await headers(viewer.request) });
  expect(refused.status()).toBe(403);
  await viewer.close();
});
