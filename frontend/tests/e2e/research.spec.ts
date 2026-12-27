import type { Locator, Page } from "@playwright/test";
import { as, expect, test } from "./helpers";

test.use(as("trader"));
test.setTimeout(150_000); // the research process does one test after the other

const LONG = { timeout: 120_000 };
const box = (page: Page | Locator, name: string) => page.getByRole("region", { name, exact: true });
const row = (page: Page | Locator, name: string | RegExp) => page.getByRole("row", { name });

/** Holds a share while its price is above the average of the last days. */
const plan = (name: string, symbol: string, share: number) => {
  const line = { indicator: "sma", period: "$days" };
  const rule = (op: string) => ({ left: { price: "close" }, op, right: line });
  return {
    schema_version: 1, name, universe: [symbol], timeframe: "1d", data: { source: "sample", prices: "split" }, limits: { max_entries_per_day: 5 },
    parameters: { days: { type: "int", default: 3, min: 3, max: 6, step: 1 } },
    sets: [{ id: "main", entry: rule(">"), exit: rule("<"), legs: [{ kind: "share", side: "buy" }], sizing: { method: "share_of_equity", share } }],
  };
};

/** Asks the server from inside the page, as this person. */
const call = (page: Page, path: string, body?: unknown) =>
  page.evaluate(async ([where, data]) => {
    const headers = { "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() };
    const reply = await fetch(`/api/v1/${where}`, data === undefined ? {} : { method: "POST", headers, body: JSON.stringify(data) });
    return { status: reply.status, body: (await reply.json()) as Record<string, unknown> };
  }, [path, body] as const);

async function strategy(page: Page, name: string, symbol: string): Promise<string> {
  await page.goto("/");
  // Each run needs its own strategy, because the final test is once for the same rules.
  const share = 0.005 + (Date.now() % 4000) / 1e6;
  const { status, body } = await call(page, "strategies", plan(`${name} ${Date.now().toString(36)}`, symbol, share));
  expect(status).toBe(200);
  const saved = (body.version ?? body) as { id: string };
  await page.goto(`/research?version=${saved.id}`);
  return saved.id;
}

async function start(page: Page, what: string): Promise<void> {
  await page.getByLabel("What", { exact: true }).selectOption({ label: what });
  await page.getByRole("button", { name: "Start the test" }).click();
  await expect(page).toHaveURL(/\/research\/\w+\/[0-9a-f-]{36}$/);
}

/** What must stand beside every result. */
async function hasFacts(result: Locator): Promise<void> {
  const facts = result.locator("dl.facts").first();
  await expect(facts.locator("div").filter({ hasText: "Costs" })).toContainText(/\$[\d,.]+|Not counted|%/);
  await expect(facts.locator("div").filter({ hasText: /Closed trades|Times it chose/ })).toContainText(/\d|None/);
  await expect(facts.locator("div").filter({ hasText: "Attempts so far" })).toContainText(/\d/);
}

test("a backtest shows costs, trades and attempts beside its result and can be used as proof", async ({ page }) => {
  const id = await strategy(page, "Held", "EDGE");
  await expect(page.getByText("There is no test yet.")).toBeVisible();
  await start(page, "Whole backtest");
  const result = box(page, "Result");
  await expect(result).toBeVisible(LONG);
  await hasFacts(result);
  const reply = await call(page, `backtests/${page.url().split("/").at(-1) ?? ""}`);
  const { result: found, backtest } = reply.body as { result: { costs: Record<string, string>; trades: { trades: number } }; backtest: { trials: number } };
  const costs = Object.values(found.costs).reduce((sum, value) => sum + Number(value), 0);
  expect(costs).toBeGreaterThan(0);
  const facts = result.locator("dl.facts div");
  await expect(facts.nth(0)).toContainText(`$${costs.toFixed(2)}`);
  await expect(facts.nth(1)).toContainText(String(found.trades.trades));
  await expect(facts.nth(2)).toContainText(String(backtest.trials));
  await expect(page.getByRole("figure", { name: "Value of the account" }).locator("figcaption")).toContainText(/Data time: \d{4}-\d\d-\d\d · Past prices, not live/);
  const { metrics } = (found as unknown as { metrics: { sharpe_range: [number, number] } });
  const both = metrics.sharpe_range.map((value) => new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 }).format(value)).join(" to ");
  await expect(row(box(result, "The numbers after costs"), /Sharpe ratio for one year, 95% range/)).toContainText(both);
  await result.getByRole("button", { name: "Use this backtest as proof" }).click();
  await expect(result.getByText(/^Tested:/)).toBeVisible();
  await page.goto(`/strategies/${id}`);
  await expect(page.getByText(/Version 1\. Tested\./)).toBeVisible();
});

test("a first look says that it has no costs and is no proof", async ({ page }) => {
  await strategy(page, "Quick", "CALM");
  await start(page, "First look without costs");
  const result = box(page, "Result");
  await expect(result).toBeVisible(LONG);
  await expect(result.locator("dl.facts div").first()).toContainText("Not counted");
  await expect(result.getByText("This is only a first look.")).toBeVisible();
  await expect(result.getByRole("button", { name: /proof/ })).toHaveCount(0);
});

test("every setting of a search shows its costs and trades, and the attempts are counted", async ({ page }) => {
  const id = await strategy(page, "Searched", "WILD");
  await page.getByLabel("What", { exact: true }).selectOption({ label: "Search for settings" });
  await page.getByLabel("Way").selectOption({ label: "Every setting" });
  await page.getByLabel("Settings to try").fill("4");
  await page.getByRole("button", { name: "Start the test" }).click();
  const result = box(page, "The best setting");
  await expect(result).toBeVisible(LONG);
  await hasFacts(result);
  await expect(result.locator("dl.facts div").nth(2)).toContainText("4");
  const lines = box(result, "All settings of this search").getByRole("row");
  await expect(lines).toHaveCount(5);
  for (const line of (await lines.all()).slice(1)) await expect(line).toContainText(/\$[\d,.]+\d+$/);
  await page.goto(`/research?version=${id}`);
  await expect(box(page, "All attempts with this strategy")).toContainText("4 attempts in all versions");
});

test.describe("the final test", () => {
  test.use({ mayFail: true });
  test("can be made once, and a second one is refused", async ({ page }) => {
    const id = await strategy(page, "Planted", "EDGE");
    await start(page, "Check all pass marks");
    const verdict = box(page, "Verdict");
    await expect(verdict).toBeVisible(LONG);
    await hasFacts(verdict);
    await expect(box(verdict, "Pass marks").getByRole("row")).toHaveCount(9);
    await expect(verdict.getByText("All 8 marks were passed.")).toBeVisible();
    const check = page.url();
    await verdict.getByRole("button", { name: "Make the final test…" }).click();
    await expect(verdict.getByText("This can be done only once for this strategy.")).toBeVisible();
    await verdict.getByRole("button", { name: "Make the one final test" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Final test" })).toBeVisible();
    await expect(box(page, "Verdict")).toBeVisible(LONG);
    await hasFacts(box(page, "Verdict"));
    await expect(box(page, "How steady it is")).toHaveCount(0); // it tries only this one setting

    await page.goto(check);
    await expect(box(page, "Verdict").getByText("The one final test of this strategy was made")).toBeVisible();
    await expect(page.getByRole("button", { name: /final test/ })).toHaveCount(0);
    const again = await call(page, `validations/${check.split("/").at(-1) ?? ""}/final`, {});
    expect([again.status, again.body.code]).toEqual([409, "HOLDOUT_USED"]);
    await page.goto(`/research?version=${id}`);
    await expect(page.getByText("No more tests are possible with it.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Start the test" })).toHaveCount(0);
  });

  test("a last day inside the kept year is refused with the reason", async ({ page }) => {
    await strategy(page, "Peeking", "CALM");
    await page.getByLabel("Last day").fill(new Date(Date.now() - 30 * 86_400_000).toISOString().slice(0, 10));
    await page.getByRole("button", { name: "Start the test" }).click();
    await expect(page.getByRole("alert")).toContainText("are kept for the final test of this strategy.");
  });
});

test("random prices show no edge, and the screen says so", async ({ page }) => {
  await strategy(page, "Hopeful", "CALM");
  await start(page, "Check all pass marks");
  const verdict = box(page, "Verdict");
  await expect(verdict).toBeVisible(LONG);
  await expect(verdict.getByText("No edge was shown.")).toBeVisible();
  await expect(verdict.getByRole("button", { name: /final test/ })).toHaveCount(0);
  await expect(verdict.locator("dl.facts")).not.toContainText("..");
  // A mark that was missed by very little must not look as if it was reached.
  for (const line of await box(verdict, "Pass marks").getByRole("row", { name: /No$/ }).all()) {
    const [, found, needed] = await line.getByRole("cell").allInnerTexts();
    expect(found, await line.innerText()).not.toBe(needed);
  }
});

test("a model is compared with a dummy, and the attempts are shown", async ({ page }) => {
  await page.goto("/models");
  await page.getByLabel("Symbols").fill("CALM, WILD");
  await page.getByLabel("Source of the prices").fill("sample");
  await page.getByLabel("Random forest").uncheck();
  await page.getByLabel("Boosted trees").uncheck();
  await page.getByRole("button", { name: "Start learning" }).click();
  const result = box(page, "Result");
  await expect(result).toBeVisible(LONG);
  await hasFacts(result);
  await expect(row(result, /^Dummy/)).toBeVisible();
  await expect(row(result, /^Logistic regression/)).toBeVisible();
});

test("a portfolio plan shows the costs of every way to divide the money", async ({ page }) => {
  await page.goto("/plans");
  await page.getByLabel("Symbols").fill("EDGE, CALM, WILD");
  await page.getByLabel("Source of the prices").fill("sample");
  await page.getByRole("button", { name: "Compare" }).click();
  const result = box(page, "Plan for EDGE, CALM, WILD");
  await expect(result).toBeVisible(LONG);
  await hasFacts(result);
  await expect(result.locator("dl.facts div").nth(2)).toContainText("5");
  await expect(box(result, "How each way would have done, after costs").getByRole("row")).toHaveCount(6);
  await expect(page.getByText("Nothing is bought or sold.")).toBeVisible();
});

test.describe("a viewer", () => {
  test.use(as("viewer"));
  test("cannot start anything", async ({ page }) => {
    for (const path of ["/research", "/models", "/plans"]) {
      await page.goto(path);
      await expect(page.locator("#content h1")).toBeVisible();
      await expect(page.getByRole("button", { name: /Start|Compare|Retire/ })).toHaveCount(0);
    }
  });
});
