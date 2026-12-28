import type { Locator, Page } from "@playwright/test";
import { as, expect, menu, test } from "./helpers";
import { ADDRESS } from "./stack/stack";

test.use(as("trader"));

const box = (page: Page | Locator, name: string) => page.getByRole("region", { name, exact: true });
const group = (page: Page | Locator, name: string) => page.getByRole("group", { name, exact: true });
/** A name that no other run on the same system has used. */
const fresh = (name: string) => `${name} ${Date.now().toString(36)}`;

async function general(page: Page, name: string): Promise<void> {
  await page.goto("/strategies/new");
  await page.getByLabel("Name of the strategy").fill(name);
  await page.getByLabel("Symbols").fill("edge, calm");
  await page.getByLabel("Source of the prices").fill("sample");
}

async function compare(condition: Locator, value: string, op: string, other: string | number): Promise<void> {
  await condition.getByLabel("Value", { exact: true }).selectOption({ label: value });
  await condition.getByLabel("Compare").selectOption({ label: op });
  if (typeof other === "number") {
    await condition.getByLabel("With").selectOption({ label: "Number" });
    await condition.getByLabel("Number", { exact: true }).fill(String(other));
  } else await condition.getByLabel("With").selectOption({ label: other });
}

/** Every field on the screen with its label and what is in it. */
const fields = (page: Page) =>
  page.locator("#content").locator("fieldset.plain").locator("input, select").evaluateAll((all) =>
    all.map((item) => `${(item as HTMLInputElement).labels?.[0]?.textContent ?? "?"} = ${(item as HTMLInputElement).value}`));

async function save(page: Page): Promise<string> {
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page).toHaveURL(/\/strategies\/[0-9a-f-]{36}$/);
  return new URL(page.url()).pathname.split("/").at(-1) ?? "";
}

const documentOf = async (page: Page, id: string) =>
  page.evaluate(async (path) => ((await (await fetch(path)).json()) as { document: unknown }).document, `/api/v1/strategies/versions/${id}`);

test("J06: a strategy with entry, adjustment and exit is built on the screen and reopens the same", async ({ page }) => {
  const name = fresh("Screen made");
  await general(page, name);
  await page.getByLabel("Name of a new parameter").fill("fast");
  await page.getByRole("button", { name: "Add the parameter" }).click();

  const entry = group(page, "Entry conditions");
  await compare(group(entry, "Condition 1"), "Close", "crosses above", "Simple moving average");
  await group(entry, "Condition 1").getByLabel(/: from$/).first().selectOption({ label: "parameter fast" });
  await entry.getByRole("button", { name: "Add a condition" }).click();
  await compare(group(entry, "Condition 2"), "Volume", "is above", 1000);
  await box(page, "How much").getByLabel("Method").selectOption({ label: "Risk for each trade" });

  await page.getByRole("button", { name: "Add an adjustment" }).click();
  const change = group(page, "Adjustment change_1");
  await compare(group(change, "Condition 1"), "Profit of the position", "is at least", 0.05);
  await change.getByLabel("How often").selectOption({ label: "Again and again, with limits" });

  await compare(group(group(page, "Exit conditions"), "Condition 1"), "Days held", "is at least", 10);
  await page.getByRole("button", { name: "Add an exit for everything" }).click();
  await compare(group(group(page, "Close everything when"), "Condition 1"), "Loss of the whole strategy", "is at least", 0.2);
  await page.getByRole("button", { name: "Add an event" }).click();
  await page.getByRole("button", { name: "Only check it" }).click();
  await expect(page.getByText("No mistakes were found")).toBeVisible();

  const before = await fields(page);
  expect(before.length).toBeGreaterThan(35);
  const id = await save(page);
  await page.goto("/strategies");
  await page.getByRole("link", { name }).click();
  await expect(page.getByText("Version 1. Draft.")).toBeVisible();
  await expect(group(page, "Adjustment change_1")).toBeVisible();
  expect(await fields(page)).toEqual(before);

  const first = await documentOf(page, id);
  expect(first).toMatchObject({
    name, universe: ["EDGE", "CALM"], sets: [{ entry: { all: [{ op: "crosses_above", right: { indicator: "sma" } }, { right: 1000 }] }, sizing: { method: "risk_per_trade" }, adjustments: [{ mode: "continuous", max_times: 3 }] }],
  });
  expect(JSON.stringify(first)).toContain('"$fast"');
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page.getByText("Nothing changed, so there is no new version.")).toBeVisible();
  expect(await documentOf(page, id)).toEqual(first);
});

test("a change is a new version and the old one stays", async ({ page }) => {
  await general(page, fresh("Two versions"));
  await simple(page);
  const first = await save(page);
  const old = await documentOf(page, first);
  await box(page, "How much").getByLabel("Stop loss").fill("0.08");
  await expect(page.getByText("There are changes that are not saved.")).toBeVisible();
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page.getByText("Version 2. Draft.")).toBeVisible();
  await box(page, "All versions").getByRole("link", { name: "1" }).click();
  await expect(page.getByText("Version 1. Draft.")).toBeVisible();
  await expect(box(page, "How much").getByLabel("Stop loss")).toHaveValue("0.05");
  expect(await documentOf(page, first)).toEqual(old);
});

async function simple(page: Page): Promise<void> {
  await compare(group(group(page, "Entry conditions"), "Condition 1"), "Close", "is above", 1);
  await compare(group(group(page, "Exit conditions"), "Condition 1"), "Days held", "is at least", 5);
}

test("a place in the past year goes from 0 to 1, and a benchmark is a symbol", async ({ page }) => {
  await general(page, fresh("Measures"));
  const entry = group(page, "Entry conditions");
  await compare(group(entry, "Condition 1"), "Implied volatility", "is above", 0.2);
  await expect(entry.getByText("20% is written as 0.2.")).toBeVisible();
  await group(entry, "Condition 1").getByLabel("Which number").selectOption({ label: "its place in the past year" });
  await expect(entry.getByText("From 0 to 1. Above 80% of the past year is 0.8.")).toBeVisible();
  await entry.getByRole("button", { name: "Add a condition" }).click();
  const second = group(entry, "Condition 2");
  await compare(second, "Rotation against a benchmark", "is above", 0);
  await second.getByLabel("Benchmark").fill("calm");
  await second.getByLabel("Benchmark").blur();
  await expect(second.getByLabel("Benchmark")).toHaveValue("CALM");
  await compare(group(group(page, "Exit conditions"), "Condition 1"), "Days held", "is at least", 5);
  const id = await save(page);
  const [place, rotation] = ((await documentOf(page, id)) as { sets: { entry: { all: { left: Record<string, string> }[] } }[] }).sets[0]?.entry.all ?? [];
  expect(place?.left["field"]).toBe("percentile");
  expect(rotation?.left["benchmark"]).toMatch(/^[0-9a-f-]{36}$/);
  await page.reload();
  await expect(page.getByLabel("Benchmark")).toHaveValue("CALM");
});

test("options with several legs can be described", async ({ page }) => {
  await general(page, fresh("Spread"));
  await simple(page);
  await page.getByLabel("Kind").selectOption({ label: "Options" });
  await page.getByRole("button", { name: "Add a leg" }).click();
  await group(page, "Leg 2").getByLabel("Side").selectOption({ label: "Sell" });
  await group(page, "Leg 2").getByLabel("Delta").fill("0.2");
  await expect(page.getByText("stay blocked until you confirm")).toBeVisible();
  const id = await save(page);
  expect(await documentOf(page, id)).toMatchObject({ sets: [{ legs: [{ kind: "option", side: "buy", delta: 0.4 }, { side: "sell", delta: 0.2, days_to_expiry: { min: 20, max: 45 } }] }] });
});

test("an approved step needs a reason, and unsaved changes are not lost silently", async ({ page }) => {
  await general(page, fresh("Old one"));
  await simple(page);
  await save(page);
  const approval = box(page, "Approval");
  await expect(approval.getByRole("button", { name: "Retire it" })).toBeDisabled();
  await expect(approval.getByRole("button", { name: /live/i })).toHaveCount(0);
  await approval.getByLabel("Reason for the change").fill("only a test");
  await approval.getByRole("button", { name: "Retire it" }).click();
  await expect(approval.getByRole("cell", { name: "only a test" })).toBeVisible();
  await expect(page.getByText("Retired. It is not used any more.")).toBeVisible();

  await page.getByLabel("Most entries in a day").fill("3");
  await menu(page);
  page.once("dialog", (dialog) => void dialog.dismiss());
  await page.getByRole("link", { name: "Strategies", exact: true }).click();
  await expect(page.getByLabel("Most entries in a day")).toHaveValue("3");
  page.once("dialog", (dialog) => void dialog.accept());
  await page.getByRole("link", { name: "Strategies", exact: true }).click();
  await expect(page).toHaveURL("/strategies");
});

test.describe("mistakes", () => {
  test.use({ mayFail: true });

  test("are said beside their part and nothing is saved", async ({ page }) => {
    const name = fresh("Wrong");
    await general(page, name);
    await compare(group(group(page, "Entry conditions"), "Condition 1"), "Profit of the position", "is above", 0.1);
    await compare(group(group(page, "Exit conditions"), "Condition 1"), "Days held", "is at least", 5);
    await page.getByRole("button", { name: "Save as a new version" }).click();
    await expect(box(page, "Entry").getByText("there is no position yet")).toBeVisible();
    await expect(page).toHaveURL("/strategies/new");
    await page.getByLabel("Symbols").fill("NOPE");
    await page.getByRole("button", { name: "Only check it" }).click();
    await expect(page.getByRole("alert")).toContainText("NOPE is not known");
    await page.goto("/strategies");
    await expect(page.getByRole("heading", { name: "Strategies" })).toBeVisible();
    await expect(page.getByText("Loading")).toHaveCount(0);
    await expect(page.getByText(name)).toHaveCount(0);
  });

  test("an unknown benchmark is named", async ({ page }) => {
    await general(page, fresh("Nowhere"));
    const condition = group(group(page, "Entry conditions"), "Condition 1");
    await compare(condition, "Rotation against a benchmark", "is above", 0);
    await condition.getByLabel("Benchmark").fill("nope");
    await condition.getByLabel("Benchmark").blur();
    await expect(condition.getByRole("alert")).toContainText("Not known: NOPE.");
  });

  test("J07: a value outside of its range is said beside the field and is not saved", async ({ page }) => {
    await general(page, fresh("Range"));
    await page.getByLabel("Name of a new parameter").fill("limit");
    await page.getByRole("button", { name: "Add the parameter" }).click();
    await simple(page);
    await group(group(page, "Entry conditions"), "Condition 1").getByLabel("With").selectOption({ label: "Parameter limit" });
    await save(page);
    await page.getByRole("link", { name: "Parameter sets" }).click();
    await page.getByLabel("Name of the set").fill("careful");
    const limit = page.getByLabel("Limit", { exact: true });
    await limit.fill("51");
    await limit.blur();
    await expect(limit).toHaveAccessibleDescription("Use a value from 5 to 50 in steps of 1.");
    await page.getByRole("button", { name: "Save the set" }).click();
    await expect(page.getByRole("alert")).toContainText("limit: use a value from 5 to 50 in steps of 1");
    await expect(page.getByText("There is no saved set for this version.")).toBeVisible();
    await limit.fill("30");
    await page.getByRole("button", { name: "Save the set" }).click();
    await expect(page.getByText("Saved as careful, version 1.")).toBeVisible();
    await limit.fill("31");
    await page.getByRole("button", { name: "Save the set" }).click();
    await expect(page.getByText("Saved as careful, version 2.")).toBeVisible();
    await expect(page.getByRole("cell", { name: "limit = 31" })).toBeVisible();
  });

  test("J05: code that looks into the future is refused", async ({ browser }) => {
    const context = await browser.newContext(as("owner"));
    const page = await context.newPage();
    await page.goto("/indicators");
    const code = box(page, "Your own Python");
    await code.getByLabel("Name of the code").fill("tomorrow");
    await code.getByLabel("Python").fill('def compute(bars, parameters):\n    return {"value": bars.close / bars.close[-1]}\n');
    await code.getByRole("button", { name: "Save the code" }).click();
    await expect(code.getByRole("alert")).toContainText(/changes when later prices are added.*LOOK_AHEAD/);
    await context.close();
  });
});

test("J05: an indicator is shown on stored prices, and empty places stay empty", async ({ page }) => {
  await page.goto("/indicators");
  const preview = box(page, "Preview");
  await preview.getByLabel("Indicator").selectOption({ label: "Simple moving average" });
  await preview.getByLabel("Symbol").fill("edge");
  await preview.getByLabel("Source of the prices").fill("sample");
  await preview.getByRole("button", { name: "Show it" }).click();
  const chart = preview.getByRole("figure", { name: "Simple moving average" });
  await expect(chart.getByText(/^Data time: \d\d \w{3} \d{4}.* · Delay \d+ (h|days) · Source: sample · \d+ missing$/)).toBeVisible();
  await chart.getByText("Show as a table").click();
  const rows = chart.getByRole("row");
  expect(await rows.count()).toBeGreaterThan(200);
  await expect(rows.nth(1).getByRole("cell").nth(1)).toHaveText("missing");
  await expect(rows.last().getByRole("cell").nth(1)).toHaveText(/^\d+\.\d+$/);
  // The line begins at its first value. Nothing is drawn at zero.
  const first = /^M([\d.]+)/.exec((await chart.locator("path.line").first().getAttribute("d")) ?? "")?.[1];
  expect(Number(first)).toBeGreaterThan(62); // the axis is at 58
  await expect(chart.locator("path.line")).toHaveCount(1);
  await expect(chart.locator("circle.dot")).toHaveCount(0); // also no single point at zero
  await chart.getByRole("img").focus();
  await page.keyboard.press("ArrowLeft");
  await expect(chart.locator(".tip")).toContainText(/\d+\.\d+/);
});

test("an own formula can be saved and used", async ({ page }) => {
  await page.goto("/indicators");
  const own = box(page, "Your own formula");
  const name = `gap_${Date.now().toString(36)}`;
  await own.getByLabel("Name of the formula").fill(name);
  await own.getByLabel("Formula", { exact: true }).fill("open - previous_close");
  await own.getByRole("button", { name: "Save the formula" }).click();
  await expect(own.getByText(`Saved as ${name}`)).toBeVisible();
  await expect(box(page, "Preview").getByLabel("Indicator")).toHaveValue(name);
  await expect(box(page, "Your own Python")).toHaveCount(0); // only for the owner
});

test.describe("a viewer", () => {
  test.use(as("viewer"));
  test("may look but not build", async ({ page }) => {
    await page.goto("/strategies");
    await expect(page.getByRole("heading", { name: "Strategies" })).toBeVisible();
    await expect(page.getByRole("button", { name: "New strategy" })).toHaveCount(0);
    await page.goto("/strategies/new");
    await expect(page.getByText("Your role may only look at strategies.")).toBeVisible();
    await page.goto("/indicators");
    await expect(page.getByLabel("Indicator")).toBeVisible();
    await expect(page.getByRole("button", { name: /Show it|Save/ })).toHaveCount(0);
  });
  test("is refused by the server too", async ({ request }) => {
    const { headers } = await import("./stack/stack");
    const reply = await request.post(`${ADDRESS}/api/v1/strategies`, { data: {}, headers: await headers(request) });
    expect(reply.status()).toBe(403);
  });
});
