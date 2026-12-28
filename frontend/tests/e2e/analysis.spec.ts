import type { Locator, Page } from "@playwright/test";
import { as, expect, test } from "./helpers";

test.use(as("trader"));

const box = (page: Page | Locator, name: string) => page.getByRole("region", { name, exact: true });
const group = (page: Page | Locator, name: string) => page.getByRole("group", { name, exact: true });
/** Every chart says when its numbers are from, how late they are and where they come from. */
const SAYS = /Data time: (\d\d \w{3} \d{4}.*|unknown) · Delay (unknown|\d+ (min|h|days))(, delayed)? · Source: \S+/;

async function readings(page: Page, symbol: string, benchmark = "CALM"): Promise<void> {
  await page.goto("/analytics");
  await page.getByLabel("Symbol").fill(symbol.toLowerCase());
  await page.getByLabel("Source of the prices").fill("sample");
  await page.getByLabel("Benchmark").fill(benchmark);
  await page.getByRole("button", { name: "Show the readings" }).click();
  await expect(box(page, "Rotation").getByRole("figure")).toBeVisible();
}

test("a scan is saved and shows its result with every number behind it", async ({ page }) => {
  const name = `Busy ${Date.now().toString(36)}`;
  await page.goto("/scanner");
  await page.getByLabel("Name of the scan").fill(name);
  await page.getByLabel("Symbols").fill("edge calm, wild");
  await page.getByLabel("Source of the prices").fill("sample");
  const first = group(group(page, "Find symbols where"), "Condition 1");
  await first.getByLabel("Value", { exact: true }).selectOption({ label: "Volume" });
  await first.getByLabel("Number", { exact: true }).fill("1000");
  // What belongs to an open position cannot be searched for.
  await expect(first.getByLabel("Value", { exact: true }).getByRole("option", { name: "Days held" })).toHaveCount(0);
  await page.getByLabel("Put the results in order by a value").check();
  await page.getByLabel("Order by", { exact: true }).selectOption({ label: "Close" });
  await page.getByRole("button", { name: "Save the scan" }).click();
  await expect(page.getByText(`Saved as ${name}, version 1.`)).toBeVisible();
  await page.getByRole("button", { name: `Run ${name}` }).click();
  const result = box(page, `Result of ${name}`);
  await expect(result.getByText("for research only")).toBeVisible();
  const rows = box(result, "Symbols that meet the conditions").getByRole("row");
  await expect(rows).toHaveCount(4);
  await expect(rows.filter({ hasText: "EDGE" })).toContainText(/volume > 1000 \(10,000,000 and 1,000\)/);
  await expect(rows.filter({ hasText: "EDGE" })).toContainText(/\d\d \w{3} \d{4}/);
  const order = await rows.locator("td:nth-child(2)").allTextContents();
  const numbers = order.map((text) => Number(text.replaceAll(",", "")));
  await expect(rows.first()).toContainText("Order");
  expect(numbers).toHaveLength(3);
  expect(numbers.every((value) => value > 0)).toBe(true);
  expect(numbers).toEqual([...numbers].sort((one, other) => other - one));
});

test("a symbol without data has no answer, and that is not a no", async ({ page }) => {
  const name = `Cheap ${Date.now().toString(36)}`;
  await page.goto("/scanner");
  await page.getByLabel("Name of the scan").fill(name);
  await page.getByLabel("Symbols").fill("EDGE, EMPTY");
  await page.getByLabel("Source of the prices").fill("sample");
  await group(group(page, "Find symbols where"), "Condition 1").getByLabel("Number", { exact: true }).fill("0.5");
  await page.getByRole("button", { name: "Save the scan" }).click();
  await page.getByRole("button", { name: `Run ${name}` }).click();
  const result = box(page, `Result of ${name}`);
  await expect(box(result, "Symbols that meet the conditions").getByRole("row")).toHaveCount(2);
  const unknown = box(result, "Symbols without an answer");
  await expect(unknown.getByRole("row", { name: /EMPTY/ })).toBeVisible();
  await expect(result.getByText("That is not the same as “no”.")).toBeVisible();
});

test.describe("a wrong symbol", () => {
  test.use({ mayFail: true });
  test("is named and nothing is saved", async ({ page }) => {
    await page.goto("/scanner");
    await page.getByLabel("Name of the scan").fill("Never saved");
    await page.getByLabel("Symbols").fill("EDGE, NOPE, NADA");
    await group(group(page, "Find symbols where"), "Condition 1").getByLabel("Number", { exact: true }).fill("1");
    await page.getByRole("button", { name: "Save the scan" }).click();
    await expect(page.getByRole("alert")).toContainText("Not known: NADA, NOPE.");
    await expect(page.getByRole("button", { name: "Never saved" })).toHaveCount(0);
  });
});

test("J09: every chart says the time, the delay and the source of its data", async ({ page }) => {
  await readings(page, "EDGE");
  const charts = page.getByRole("figure");
  await expect(charts).toHaveCount(4);
  for (const chart of await charts.all()) {
    await expect(chart.locator("figcaption")).toContainText(SAYS);
    await expect(chart.getByRole("img")).toBeVisible();
    await expect(chart.getByText("Show as a table")).toBeVisible();
  }
  for (const name of ["Volatility readings", "Open interest readings", "Rotation reading"]) {
    await expect(page.getByRole("region", { name }).getByText(/known since \d\d \w{3} \d{4}/).first(), name).toBeVisible();
  }
});

test("J09: a day without numbers is a hole in the line and the word missing in the table", async ({ page }) => {
  await readings(page, "EDGE");
  const chart = page.getByRole("figure", { name: "Implied volatility for 30 days" });
  await expect(chart.getByText(/\d+ missing/)).toBeVisible();
  await chart.getByText("Show as a table").click();
  const cells = await chart.getByRole("row").locator("td:nth-child(2)").allTextContents();
  const known = cells.map((text) => text !== "missing");
  expect(cells.filter((text) => /^0(\.0+)?%$/.test(text))).toEqual([]);
  const begins = known.filter((now, index) => now && !known[index - 1]).length;
  expect(begins).toBeGreaterThan(1); // the sample has days without quotes between good days
  await expect(chart.locator("path.line, circle.dot")).toHaveCount(begins);
  // No line touches the bottom of the frame, where zero would be.
  const heights = await chart.locator("path.line").evaluateAll((lines) => lines.flatMap((line) => [...(line.getAttribute("d") ?? "").matchAll(/ ([\d.]+)/g)].map((found) => Number(found[1]))));
  expect(Math.max(...heights)).toBeLessThan(212);
});

test("today's place in the past year is a part of the days", async ({ page }) => {
  await page.route(/\/analytics\/volatility\/[0-9a-f-]{36}\?/, async (route) => {
    const reply = await route.fetch();
    const place = { percentile: 0.873, rank: 0.7, lowest: 0.16, median: 0.24, highest: 0.4, count: 252 };
    await route.fulfill({ response: reply, json: { ...((await reply.json()) as object), place } });
  });
  await readings(page, "EDGE");
  await expect(page.getByText("Implied volatility was lower on 87% of the last 252 days. Lowest 16.00%, median 24.00%, highest 40.00%.")).toBeVisible();
});

test("J09: a symbol without options data says so and shows no zero", async ({ page }) => {
  await readings(page, "WILD");
  await expect(page.getByRole("figure", { name: "Implied volatility for 30 days" }).getByText("There are no numbers to draw.")).toBeVisible();
  const table = page.getByRole("region", { name: "Open interest readings" });
  const values = await table.getByRole("row").locator("td:nth-child(2)").allTextContents();
  expect(new Set(values)).toEqual(new Set(["missing"]));
  await expect(table.getByText("there is no open interest yet").first()).toBeVisible();
});

test("the seasons can be changed and every row has its range", async ({ page }) => {
  await readings(page, "EDGE");
  await box(page, "Seasonality").getByLabel("Look at").selectOption({ label: "Weekday" });
  const chart = page.getByRole("figure", { name: "Average return by weekday" });
  await expect(chart.locator("circle.dot")).toHaveCount(5);
  await page.mouse.move(0, 0);
  await chart.getByRole("img").focus();
  await page.keyboard.press("ArrowDown");
  await expect(chart.locator(".tip")).toContainText(/Monday.*Range -?[\d.]+% to -?[\d.]+%, \d+ observations/);
  await expect(box(page, "Seasonality").getByText(/patterns were tested together/)).toBeVisible();
});

test.describe("a viewer", () => {
  test.use(as("viewer"));
  test("sees results but cannot search", async ({ page }) => {
    await page.goto("/scanner");
    await expect(page.getByRole("heading", { name: "Scanner" })).toBeVisible();
    await expect(page.getByRole("button", { name: /Run|Save/ })).toHaveCount(0);
    await readings(page, "EDGE");
  });
});
