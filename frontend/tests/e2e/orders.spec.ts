import type { Browser, Locator, Page } from "@playwright/test";
import { as, checkAccess, expect, fits, screens, test } from "./helpers";
import { database, freshLogin, python } from "./stack/stack";
import { approved, box as boxes, call, openAccount, saveStrategy } from "./strategies";

test.use(as("trader"));
// The emergency button stops every connected account, so these tests run one after the other.
test.describe.configure({ mode: "default" });

const EDGE = "00000000-0000-0000-0000-000000acbe00";
const opened: string[] = [];
let version = "";
/** A panel and the table in it can have the same name. */
const box = (page: Page | Locator, name: string) => boxes(page, name).first();
test.afterAll(() => {
  database(`delete from broker_accounts where account_id in (${opened.map((id) => `'${id}'`).join(",") || "null"})`);
});

/** Does what the trading process does, with the simulated broker. Its market is always open, also at night. */
const trader = (account: string, work: string) => python(`
import asyncio, os
from datetime import timedelta
from decimal import Decimal as D
from uuid import UUID, uuid4
from quantdesk.apps.wiring import build_container
from quantdesk.brokers.models import BrokerName
from quantdesk.core.clock import SystemClock
from quantdesk.core.config import settings_from_environment
from quantdesk.core.domain import Fill, Leg, Mode, OrderIntent, OrderState, Purpose, Side
from quantdesk.core.ids import new_trace_id
from quantdesk.livedata.models import LivePrice
from quantdesk.livedata.repository import LiveRepository
from quantdesk.orders.models import SavedOrder
from quantdesk.orders.repository import SavedOrders
from quantdesk.portfolio.models import Details, SavedValue
from quantdesk.portfolio.repository import PortfolioRepository

async def main():
    c = build_container(settings_from_environment(os.environ), SystemClock())
    c.calendar.is_open = lambda now: True
    account, now, share = UUID("${account}"), c.clock.now(), UUID("${EDGE}")

    def wish(quantity, limit, purpose=Purpose.ENTRY):
        side = Side.BUY if quantity > 0 else Side.SELL
        return OrderIntent(uuid4(), account, UUID("${version}"), Mode.PAPER, (Leg(share, side, D(abs(quantity)), purpose == Purpose.ENTRY),), D(limit), purpose, now, new_trace_id(c.clock))

    async def ask(intent):
        await SavedOrders(c.database).add(SavedOrder(intent, OrderState.WAITING_FOR_OWNER, now, now))

    async def price(middle):
        """A price is only good for a few seconds, so it is set just before it is needed."""
        at, cent, many = c.clock.now(), D("0.01"), D(900)
        async with c.database.transaction() as session:
            await LiveRepository(session).save_price(LivePrice(share, D(middle) - cent, D(middle) + cent, many, many, None, at, at, None))

    async def at_broker():
        return len(await (await c.brokers.of(account)).open_orders(account))
    try:
${work.trim().split("\n").map((line) => `        ${line}`).join("\n")}
    finally:
        await c.close()

asyncio.run(main())
`).trim();

/** A paper account with 100,000 at the simulated broker, whose records agree. */
async function connected(page: Page): Promise<{ id: string; name: string }> {
  const account = await openAccount(page);
  opened.push(account.id);
  version = (await saveStrategy(page, "Orders", "EDGE")).id;
  trader(account.id, `
await c.portfolio.deposit(account, D(100000), Details(now, "start", "t"))
await c.brokers.connect(account, BrokerName.SIMULATED, {"cash": "100000"}, by=uuid4())
await c.livedata.watch(share)
await price("101")
await c.orders.reconcile(account)`);
  return account;
}

async function owner(browser: Browser): Promise<Page> {
  const cookie = { name: "__Host-session", value: freshLogin(), domain: "127.0.0.1", path: "/", expires: -1, secure: true, httpOnly: true, sameSite: "Strict" } as const;
  return (await browser.newContext({ storageState: { cookies: [cookie], origins: [] } })).newPage();
}

/**
 * What the trading process does on the next two trading days, with a clock that moves by itself. On the first day
 * EDGE rises, so the rule of the strategy is met. The bar lies in the future, so no other test can see it.
 */
const twoDays = (account: string) => python(`
import asyncio, os
from datetime import timedelta
from decimal import Decimal as D
from uuid import UUID
from quantdesk.apps.trader import Trader
from quantdesk.apps.wiring import build_container
from quantdesk.core.clock import SimulatedClock, SystemClock
from quantdesk.core.config import settings_from_environment
from quantdesk.core.domain import Timeframe
from quantdesk.history.models import Adjustment, Incoming, RawBar, Series
from quantdesk.livedata.models import LivePrice
from quantdesk.livedata.repository import LiveRepository

async def main():
    clock = SimulatedClock(SystemClock().now())
    c = build_container(settings_from_environment(os.environ), clock)
    account, share = UUID("${account}"), UUID("${EDGE}")
    series = Series(share, Timeframe.D1, "sample", Adjustment.SPLIT)
    try:
        now = clock.now()
        saved = [b for b in await c.history.batches(share) if b.accepted and b.series == series and b.end <= now]
        old = (await c.history.bars(series, now - timedelta(days=20), now, as_of=now)).bars
        rise = c.calendar.next_session(old[-1].end)
        price = (old[-1].close * D("1.03")).quantize(D("0.01"))
        clock.move_to(max(clock.now(), rise.closes + timedelta(minutes=1)))
        row = RawBar(rise.opens, rise.closes, old[-1].close, price, old[-1].close, price, D(10**7))
        await c.history.save(Incoming(series, rise.opens, rise.closes, (row,), ((b"made up", "csv"),)), by=UUID(int=1), accept_reason="made up for a test")
        day = c.calendar.next_session(rise.closes)
        clock.move_to(day.opens + timedelta(minutes=5))
        await c.livedata.watch(share)
        trader = Trader(c, account)
        for _ in range(90):
            clock.advance(timedelta(seconds=1))
            at, cent, many = clock.now(), D("0.01"), D(900)
            async with c.database.transaction() as session:
                await LiveRepository(session).save_price(LivePrice(share, price - cent, price + cent, many, many, price, at, at, None))
            await trader.turn()
            broker = await c.brokers.of(account)
            for update in (await broker.waiting(account, 0))[1]:
                await c.orders.handle(account, update)
            held = (await c.portfolio.value(account)).held
            if held:
                print("held")
                break
        else:
            async with c.database.transaction() as session:
                from sqlalchemy import text
                for table in ("orders", "risk_decisions", "strategy_actions", "errors"):
                    print(table, list(await session.execute(text(f"select * from {table} order by 1 desc limit 3"))))
    finally:
        async with c.database.transaction() as session:
            from sqlalchemy import text
            await session.execute(text("update live_prices set bid = null, ask = null, last = null, priced_at = null, received_at = null where instrument_id = :id"), {"id": share})
        await c.close()

asyncio.run(main())
`).trim();

test("J12: a signal of a strategy on paper becomes a fill and stands in the portfolio", async ({ page, browser }) => {
  test.setTimeout(240_000);
  const { id, name } = await openAccount(page);
  opened.push(id);
  const boss = await owner(browser);
  await boss.goto(`/brokers?account=${id}`);
  await box(boss, "Connect a broker").getByLabel("Cash to begin with").fill("100000");
  await boss.getByRole("button", { name: "Connect", exact: true }).click();
  await boss.getByRole("button", { name: "Write $100,000.00 into the books" }).click();
  await expect(boss.getByText("no strategy can buy anything")).toHaveCount(0);
  const strategy = await approved(page);
  await page.goto(`/strategies/${strategy.id}`);
  const start = box(page, "Start paper trading");
  await start.getByLabel("Paper account").selectOption({ label: name });
  await start.getByLabel("Money for this strategy").fill("50000");
  await start.getByRole("button", { name: "Start on paper" }).click();
  await start.getByText(`It runs on ${name}`).waitFor();
  await page.goto(`/portfolio?account=${id}`);
  await expect(box(page, "Holdings")).toContainText("Nothing is held.");

  expect(twoDays(id)).toBe("held");
  const row = box(page, "Holdings").getByRole("row", { name: /EDGE/ }).first();
  await expect(row).toContainText(strategy.name); // without loading the page again
  await expect(box(page, "Ledger").getByRole("row", { name: /Trade.*EDGE/ })).toHaveCount(1);
  await expect(box(page, "Account")).not.toContainText("does not agree");
  await page.goto(`/orders?account=${id}`);
  const order = box(page, "Ended orders").getByRole("row", { name: /EDGE/ });
  await expect(order).toHaveCount(1);
  await expect(order).toContainText("Filled");
  await order.getByRole("link").first().click();
  await expect(box(page, "Risk: allowed")).toBeVisible();
});

test("J13: an order that is approved with a double click is sent once", async ({ page, browser }) => {
  test.setTimeout(90_000);
  const { id } = await connected(page);
  trader(id, `await ask(wish(5, "100.50"))`);
  await page.goto(`/orders?account=${id}`);
  const mine = box(page, "Send this paper order?");
  await expect(mine).toContainText("Buy 5 EDGE");
  await expect(mine.getByText("Only the owner can approve it.")).toBeVisible();
  await expect(mine.getByRole("button", { name: "Send the paper order" })).toHaveCount(0);

  const boss = await owner(browser);
  const sent: string[] = [];
  boss.on("request", (request) => { if (request.url().endsWith("/approve")) sent.push(request.url()); });
  await boss.goto(`/orders?account=${id}`);
  const question = box(boss, "Send this paper order?");
  await checkAccess(boss);
  await question.getByRole("button", { name: "Send the paper order" }).dblclick();
  await expect(question.getByText("Approved.")).toBeVisible();
  await expect(question.getByRole("button")).toHaveCount(0);
  expect(sent).toHaveLength(1);
  // A second person, or an old page, asks once more.
  const [order] = (await call(boss, `orders?account_id=${id}`)).body as unknown as { client_order_id: string }[];
  expect((await call(boss, `orders/${order?.client_order_id ?? ""}/approve`, {})).status).toBe(200);
  expect(trader(id, `
await price("101")
await asyncio.gather(c.orders.tick(account), c.orders.tick(account))
await c.orders.tick(account)
print(await at_broker())`)).toBe("1");

  const line = box(page, "Open orders").getByRole("row", { name: /Buy 5 EDGE/ });
  await expect(line).toHaveCount(1);
  await expect(line).toContainText("At the broker");
  await expect(line).toContainText("Limit $100.50");
  await line.getByRole("link").click();
  await expect(box(page, "What happened").getByRole("row", { name: /At the broker/ }).first()).toBeVisible();
  await expect(box(page, "Risk: allowed").getByRole("row", { name: /Size of one order/ })).toContainText("Allowed");
  await checkAccess(page);
  await page.goBack();
  await line.getByRole("button", { name: "Cancel" }).dblclick();
  await expect(line).toContainText("Cancel was asked");
  trader(id, "await c.orders.tick(account)");
  await expect(box(page, "Ended orders").getByRole("row", { name: /Buy 5 EDGE/ })).toContainText("Cancelled");
  await page.setViewportSize({ width: 390, height: 800 });
  await fits(page);
  await boss.context().close();
});

test("J14: an approved order is refused when the price has moved too far", async ({ page, browser }) => {
  test.setTimeout(90_000);
  const { id } = await connected(page);
  trader(id, `await ask(wish(5, "101"))`);
  const boss = await owner(browser);
  await boss.goto(`/orders?account=${id}`);
  await box(boss, "Send this paper order?").getByRole("button", { name: "Send the paper order" }).click();
  await expect(boss.getByText("Approved.")).toBeVisible();
  expect(trader(id, `
await price("140")
await c.orders.tick(account)
print(await at_broker())`)).toBe("0");
  const line = box(boss, "Ended orders").getByRole("row", { name: /Buy 5 EDGE/ });
  await expect(line).toContainText("Refused by risk");
  await expect(line).toContainText("too far from the current middle price");
  await boss.context().close();
});

test("an order that waits can be declined, and one that waited too long cannot be approved", async ({ page, browser }) => {
  test.setTimeout(90_000);
  const { id } = await connected(page);
  trader(id, `await ask(wish(5, "101"))`);
  await page.goto(`/orders?account=${id}`);
  await box(page, "Send this paper order?").getByRole("button", { name: "Decline it" }).dblclick();
  await expect(box(page, "Ended orders").getByRole("row", { name: /Buy 5 EDGE/ })).toContainText("Declined");
  trader(id, `
now -= timedelta(minutes=6)
await ask(wish(7, "101"))`.replace("now -=", "now = now -"));
  const boss = await owner(browser);
  await boss.goto(`/orders?account=${id}`);
  const late = box(boss, "Send this paper order?");
  await expect(late).toContainText("Too late to approve it");
  await expect(late.getByRole("button", { name: "Send the paper order" })).toHaveCount(0);
  await boss.context().close();
});

test("J15: at the daily loss limit a new entry is refused and the screen says so, but an exit still works", async ({ page }) => {
  test.setTimeout(90_000);
  const { id } = await connected(page);
  await page.goto(`/risk?account=${id}`);
  const uses = box(page, "Limits now");
  await expect(uses.getByText("New positions may begin, inside of these limits.")).toBeVisible();
  await expect(uses.getByRole("row", { name: /Loss of today/ })).toContainText("0%");
  trader(id, `
async with c.database.transaction() as session:
    await PortfolioRepository(session).add_value(SavedValue(account, now - timedelta(days=2), D(110000), D(100000), D(100000)))
await price("101")
await c.orders.place(wish(5, "101"))`);
  // What was held before the limit was reached can still be sold.
  expect(trader(id, `
at = c.clock.now()
await c.portfolio.record_fill(account, Fill(uuid4().hex, "o", share, Side.BUY, D(5), D(100), D(0), at), Details(at, "", "t", UUID("${version}")))
await price("101")
print((await c.orders.place(wish(-5, "100.90", Purpose.EXIT))).state)`)).not.toMatch(/refused/);
  await page.reload();
  const loss = uses.getByRole("row", { name: /Loss of today/ });
  await expect(loss).toContainText("9.09%");
  await expect(loss).toContainText("Reached");
  const refused = box(page, "Refused or made smaller").getByRole("row", { name: /Buy 5 EDGE/ });
  await expect(refused).toContainText("Refused");
  await expect(refused).toContainText(/loss/i);
  await checkAccess(page);
  await page.setViewportSize({ width: 390, height: 800 });
  await fits(page);
});

test("what risk does not know is shown as missing, and the limits cannot be changed here", async ({ page }) => {
  const { id } = await connected(page);
  await page.route(`**/api/v1/risk/usage/${id}`, async (route) => {
    const reply = await route.fetch();
    const body = (await reply.json()) as { uses: object[] };
    await route.fulfill({ response: reply, json: { ...body, uses: body.uses.map((use) => ({ ...use, used: null })) } });
  });
  await page.goto(`/risk?account=${id}`);
  await expect(box(page, "Limits now").getByRole("row", { name: /Loss of today/ })).toContainText("missing");
  await expect(box(page, "Limits now").getByRole("meter")).toHaveCount(0);
  const other = box(page, "Other limits");
  await expect(other).toContainText("config/risk_limits.toml");
  await expect(other.getByRole("row", { name: /Trading with real money/ })).toContainText("Off");
  await expect(page.locator("main").getByRole("button")).toHaveCount(0);
  await expect(page.locator("main input")).toHaveCount(0);
});

test("paper and live differ in words, pattern, colour and size", async ({ page, browser }) => {
  test.setTimeout(90_000);
  const { id } = await connected(page);
  trader(id, `await ask(wish(5, "101"))`);
  const boss = await owner(browser);
  await boss.goto(`/orders?account=${id}`);
  const look = async (name: string, button: string) => {
    const ask = box(boss, name);
    await expect(ask.getByRole("button", { name: button })).toBeVisible();
    const style = (what: Parameters<Page["locator"]>[0]) => boss.locator(what).first().evaluate((node) => {
      const { backgroundColor, backgroundImage, fontSize, borderTopColor } = getComputedStyle(node);
      return { backgroundColor, backgroundImage, fontSize, borderTopColor, text: node.textContent };
    });
    return { bar: await style(".shell > .mode"), mark: await style(".ask .tag"), frame: await style(".ask"), button: await style(".ask .actions .button") };
  };
  const paper = await look("Send this paper order?", "Send the paper order");
  // No live order can exist, so the answers of the server are changed on their way to the page.
  await boss.route("**/api/v1/auth/session", async (route) => {
    const reply = await route.fetch();
    await route.fulfill({ response: reply, json: { ...((await reply.json()) as object), mode: "live" } });
  });
  await boss.route("**/api/v1/orders?*", async (route) => {
    const reply = await route.fetch();
    await route.fulfill({ response: reply, json: ((await reply.json()) as object[]).map((order) => ({ ...order, mode: "live" })) });
  });
  await boss.goto(`/orders?account=${id}`);
  const live = await look("Send this LIVE order?", "Send it with REAL money");
  expect(live.bar.text).toContain("Real money");
  for (const part of ["bar", "mark"] as const) {
    expect(live[part].text).not.toBe(paper[part].text);
    expect(live[part].backgroundColor).not.toBe(paper[part].backgroundColor);
    expect(live[part].backgroundImage).not.toBe(paper[part].backgroundImage);
    expect(parseFloat(live[part].fontSize)).toBeGreaterThan(parseFloat(paper[part].fontSize));
  }
  expect(live.frame.borderTopColor).not.toBe(paper.frame.borderTopColor);
  expect(live.button.backgroundColor).not.toBe(paper.button.backgroundColor);
  await checkAccess(boss);
  await boss.unrouteAll({ behavior: "ignoreErrors" });
  await boss.context().close();
});

test("J16: the emergency button is on every page and stops new entries within two seconds", async ({ page }) => {
  test.setTimeout(150_000);
  const { id, name } = await connected(page);
  for (const path of [...(await screens(page)), "/strategies/new", `/orders/none`]) {
    await page.goto(path);
    const button = page.getByRole("button", { name: "Emergency", exact: true });
    await expect(button, path).toBeInViewport();
    await button.click();
    await expect(page.getByRole("dialog", { name: "Emergency" }).getByRole("button", { name: "Pause new trades" }), path).toBeEnabled();
  }
  await page.goto("/scanner");
  const dialog = page.getByRole("dialog", { name: "Emergency" });
  await page.getByRole("button", { name: "Emergency", exact: true }).click();
  await checkAccess(page);
  const begin = Date.now();
  await dialog.getByRole("button", { name: "Pause new trades" }).click();
  await expect.poll(async () => ((await call(page, `risk/usage/${id}`)).body.blocked as string[]).join(" "), { timeout: 2_000, intervals: [50] }).toBe("An emergency level is on: The emergency button was pressed.");
  expect(Date.now() - begin).toBeLessThan(2_000);
  await expect(dialog.getByText(`${name}: Paused.`)).toBeVisible();
  expect(trader(id, `print((await c.orders.place(wish(5, "101"))).state)`)).toBe("risk_refused");
  await dialog.getByRole("button", { name: "Back to the page" }).click();
  await page.goto("/indicators");
  await expect(page.getByRole("status", { name: "Emergency" })).toContainText(`${name}: Paused. The emergency button was pressed.`);
});

test.describe("when something is refused", () => {
  test.use({ mayFail: true });

  test("a button that failed says so, and the way back needs a new comparison", async ({ page, browser }) => {
    test.setTimeout(90_000);
    const { id, name } = await connected(page);
    await page.route("**/api/v1/emergency/stop", (route) => route.abort());
    await page.getByRole("button", { name: "Emergency", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Emergency" });
    await expect(dialog.getByRole("button", { name: "Close every position" })).toHaveCount(0); // only the owner
    await dialog.getByRole("button", { name: "Pause, and cancel waiting entries" }).click();
    await expect(dialog.getByRole("alert")).toBeVisible();
    await expect(dialog.getByText(/: Paused/)).toHaveCount(0);
    await page.unroute("**/api/v1/emergency/stop");
    await dialog.getByLabel("Reason").fill("a test");
    await dialog.getByRole("button", { name: "Pause, and cancel waiting entries" }).click();
    await expect(dialog.getByText(`${name}: Paused, waiting entries cancelled.`)).toBeVisible();

    const boss = await owner(browser);
    await boss.goto(`/emergency?account=${id}`);
    const now = box(boss, "State now");
    await expect(now).toContainText("Paused, waiting entries cancelled since");
    await expect(now).toContainText("a test");
    await now.getByLabel("Why it is safe again").fill("the test is over");
    await now.getByRole("button", { name: "Back to normal" }).click();
    await expect(now.getByRole("alert").last()).toContainText("have not been compared");
    trader(id, "await c.orders.reconcile(account)");
    await now.getByRole("button", { name: "Back to normal" }).click();
    await expect(now.getByText("Normal.")).toBeVisible();
    await expect(box(boss, "History").getByRole("row", { name: /the test is over/ })).toContainText("Normal");

    const guide = box(boss, "What to do by hand");
    await guide.getByLabel("Phone of the broker").fill("+1 555 0100");
    await guide.getByRole("button", { name: "Save the contact" }).click();
    await expect(guide.getByText("Call the broker: +1 555 0100.")).toBeVisible();
    await checkAccess(boss);
    await boss.context().close();
  });

  test.describe("for a viewer", () => {
    test.use(as("viewer"));
    test("the emergency button tells whom to call, and the server refuses", async ({ page }) => {
      await page.goto("/orders");
      await page.getByRole("button", { name: "Emergency", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Emergency" });
      await expect(dialog).toContainText("Your role cannot stop trading. Call the owner now.");
      await expect(dialog.getByRole("button")).toHaveText(["Back to the page"]);
      expect((await call(page, "emergency/stop", { level: "pause", reason: "x" })).status).toBe(403);
    });
  });
});
