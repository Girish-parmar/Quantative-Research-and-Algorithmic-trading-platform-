import type { Locator, Page } from "@playwright/test";
import { as, expect, screens, test } from "./helpers";
import { database, freshLogin, python } from "./stack/stack";
import { box as boxes, call, saveStrategy } from "./strategies";

/** Whole journeys of the test plan that need more than one part of the application. The others stand beside their screens. */
test.use(as("trader"));

const box = (page: Page | Locator, name: string) => boxes(page, name).first();
const group = (page: Page | Locator, name: string) => page.getByRole("group", { name, exact: true });

async function follows(where: Locator, value: string, op: string, other: string): Promise<void> {
  await where.getByLabel("Value", { exact: true }).selectOption({ label: value });
  await where.getByLabel("Compare").selectOption({ label: op });
  await where.getByLabel("With").selectOption({ label: other });
}

test("J08: a scan finds the same symbols as the strategy engine", async ({ page }) => {
  const name = `Same ${Date.now().toString(36)}`;
  await page.goto("/scanner");
  await page.getByLabel("Name of the scan").fill(name);
  await page.getByLabel("Symbols").fill("EDGE, CALM, WILD, MILD");
  await page.getByLabel("Source of the prices").fill("sample");
  await follows(group(group(page, "Find symbols where"), "Condition 1"), "Close", "is above", "Simple moving average");
  await page.getByRole("button", { name: "Save the scan" }).click();
  await page.getByRole("button", { name: `Run ${name}` }).click();
  const result = box(page, `Result of ${name}`);
  await expect(result.getByText("for research only")).toBeVisible();
  const symbols = async (where: Locator) => (await where.getByRole("row").locator("td:first-child, th[scope=row]").allInnerTexts()).map((text) => text.trim()).filter((text) => /^[A-Z]{4}$/.test(text)).sort();
  const found = await symbols(box(result, "Symbols that meet the conditions"));
  // The same rule as the entry of a strategy, asked for each symbol by itself, at this moment.
  const engine = JSON.parse(python(`
import asyncio, json, os
from uuid import uuid4
from quantdesk.apps.wiring import build_container
from quantdesk.core.clock import SystemClock
from quantdesk.core.config import settings_from_environment
from quantdesk.core.domain import Mode
from quantdesk.strategies.lifecycle import State
from quantdesk.strategies.models import Moment, Run
from quantdesk.strategies.service import StrategyService

class Yes:
    async def shows(self, *_): return True
    async def covers(self, *_): return True

async def main():
    c = build_container(settings_from_environment(os.environ), SystemClock())
    s, me, met = c.strategies, uuid4(), []
    s = StrategyService(c.database, c.clock, s.compiler, s.runner, c.indicators, Yes())
    try:
        for symbol in ("EDGE", "CALM", "WILD", "MILD"):
            rule = {"left": {"price": "close"}, "op": ">", "right": {"indicator": "sma"}}
            document = {"schema_version": 1, "name": f"Same {uuid4().hex}", "universe": [symbol], "timeframe": "1d", "data": {"source": "sample", "prices": "split"},
                "sets": [{"id": "main", "entry": rule, "exit": {"left": {"measure": "days_held"}, "op": ">", "right": 5},
                    "legs": [{"kind": "share", "side": "buy"}], "sizing": {"method": "share_of_equity", "share": 0.02}}]}
            version = (await s.save(document, by=me)).version
            for state in (State.TESTED, State.VALIDATED, State.PAPER):
                await s.move(version.id, state, by=me, reason="for a test", evidence_id=uuid4())
            actions, _ = await s.step(Run(version.id, uuid4(), Mode.PAPER), Moment(c.clock.now()))
            if actions: met.append(symbol)
        print(json.dumps(sorted(met)))
    finally:
        await c.close()

asyncio.run(main())
`)) as string[];
  expect(found).toEqual(engine);
  const others = result.getByText(/that do not meet them/);
  if (await others.count()) await others.click();
  await expect(result).toContainText(/EDGE|CALM|WILD|MILD/);
});

test("J18: a model learns, is attached as a signal, and can send no order", async ({ page }) => {
  test.setTimeout(240_000);
  await page.goto("/models");
  await page.getByLabel("Symbols").fill("MILD");
  await page.getByLabel("Source of the prices").fill("sample");
  await page.getByLabel("Will it rise in so many days?").fill("1");
  await page.getByLabel("Parts of the time").fill("4");
  await page.getByLabel("Random forest").uncheck();
  await page.getByLabel("Boosted trees").uncheck();
  await page.getByRole("button", { name: "Start learning" }).click();
  await expect(box(page, "Result")).toBeVisible({ timeout: 120_000 });
  await page.getByRole("link", { name: "All models" }).click();
  const model = await box(page, "Saved models").getByRole("link", { name: /^Model \d+$/ }).first().innerText();

  await page.goto("/strategies/new");
  await page.getByLabel("Name of the strategy").fill(`Listens ${Date.now().toString(36)}`);
  await page.getByLabel("Symbols").fill("MILD");
  await page.getByLabel("Source of the prices").fill("sample");
  for (const [part, op, bound] of [["Entry conditions", "is above", "0"], ["Exit conditions", "is below", "0.4"]] as const) {
    const where = group(group(page, part), "Condition 1");
    await follows(where, "Learned model (chance from 0 to 1)", op, "Number");
    const choice = where.getByLabel("Model", { exact: true });
    await choice.selectOption({ label: (await choice.locator("option").allInnerTexts()).find((text) => text.startsWith(`${model} `)) ?? "" });
    await where.getByLabel("Number", { exact: true }).fill(bound);
  }
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page).toHaveURL(/\/strategies\/[0-9a-f-]{36}$/);
  const version = new URL(page.url()).pathname.split("/").at(-1) ?? "";
  // The model says yes, but only a tested strategy may trade, and only risk and the router can send.
  await expect(box(page, "Start paper trading")).toHaveCount(0);
  await page.goto("/models");
  await expect(page.locator("#content").getByRole("button", { name: /order|buy|sell|trade/i })).toHaveCount(0);
  expect(database(`select count(*) from orders where strategy_version_id = '${version}'`)).toMatch(/\b0\b/);
});

test.describe("what must not be possible", () => {
  test.use({ mayFail: true });

  test.describe("for a viewer", () => {
    test.use(as("viewer"));
    test("J02: a viewer finds nothing to trade with, and the server refuses a direct request", async ({ page }) => {
      const nobody = crypto.randomUUID();
      for (const path of await screens(page)) {
        await page.goto(path);
        await expect(page.locator("#content h1"), path).toHaveCount(1);
        await expect(page.getByText("Loading"), path).toHaveCount(0);
        await expect(page.getByRole("button", { name: /send the|approve|decline|cancel the order|start on paper|pause|resume|close|open it/i }), path).toHaveCount(0);
      }
      const asked = {
        [`orders/${nobody}/approve`]: {}, [`orders/${nobody}/decline`]: {}, [`orders/${nobody}/cancel`]: {}, portfolio: { name: "Mine" },
        "strategies/deployments": { version_id: nobody, account_id: nobody, capital: "1000" }, [`strategies/deployments/${nobody}/stage`]: { stage: "running", reason: "x" },
      };
      for (const [path, body] of Object.entries(asked)) expect((await call(page, path, body)).status, path).toBe(403);
    });
  });

  test("J19: nobody can turn on trading with real money from a screen", async ({ browser, page }) => {
    test.setTimeout(90_000);
    await page.goto("/");
    const { id } = await saveStrategy(page, "Real", "EDGE");
    const cookie = { name: "__Host-session", value: freshLogin(), domain: "127.0.0.1", path: "/", expires: -1, secure: true, httpOnly: true, sameSite: "Strict" } as const;
    const boss = await (await browser.newContext({ storageState: { cookies: [cookie], origins: [] } })).newPage();
    for (const path of [...(await screens(boss)), `/strategies/${id}`]) {
      await boss.goto(path);
      await expect(boss.locator("#content h1"), path).toHaveCount(1);
      await expect(boss.getByText("Loading"), path).toHaveCount(0);
      const words = await boss.locator("button, option, label, a, [role=switch]").allInnerTexts();
      expect(words.filter((text) => /\blive\b(?! prices)|real money/i.test(text)), path).toEqual([]);
    }
    const move = await call(boss, `strategies/versions/${id}/states`, { state: "live", reason: "I want to" });
    expect([move.status, move.body.message]).toEqual([409, "Live trading cannot be turned on."]);
    for (const [path, body] of [["portfolio", { name: "Real", mode: "live" }], ["settings", { mode: "live" }]] as const) expect((await call(boss, path, body)).status, path).toBeGreaterThanOrEqual(400);
    expect((await call(boss, "auth/session")).body.mode).toBe("paper");
    await boss.context().close();
  });
});
