import { expect, type Locator, type Page } from "@playwright/test";

export const box = (page: Page | Locator, name: string) => page.getByRole("region", { name, exact: true });

/** Holds a share while its price is above the average of the last days. */
export const plan = (name: string, symbol: string, share: number) => {
  const line = { indicator: "sma", period: "$days" };
  const rule = (op: string) => ({ left: { price: "close" }, op, right: line });
  return {
    schema_version: 1, name, universe: [symbol], timeframe: "1d", data: { source: "sample", prices: "split" }, limits: { max_entries_per_day: 5 },
    parameters: { days: { type: "int", default: 3, min: 3, max: 6, step: 1 } },
    sets: [{ id: "main", entry: rule(">"), exit: rule("<"), legs: [{ kind: "share", side: "buy" }], sizing: { method: "share_of_equity", share } }],
  };
};

/** Asks the server from inside the page, as this person. */
export const call = (page: Page, path: string, body?: unknown) =>
  page.evaluate(async ([where, data]) => {
    const headers = { "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() };
    const reply = await fetch(`/api/v1/${where}`, data === undefined ? {} : { method: "POST", headers, body: JSON.stringify(data) });
    return { status: reply.status, body: (await reply.json()) as Record<string, unknown> };
  }, [path, body] as const);

/** Each run needs its own strategy, because the final test is once for the same rules. */
export async function saveStrategy(page: Page, name: string, symbol: string): Promise<{ id: string; name: string }> {
  const full = `${name} ${Date.now().toString(36)}`;
  const { status, body } = await call(page, "strategies", plan(full, symbol, 0.005 + (Date.now() % 4000) / 1e6));
  expect(status).toBe(200);
  return { id: ((body.version ?? body) as { id: string }).id, name: full };
}

/** Opens a paper account on the screen, and stays there. */
export async function openAccount(page: Page): Promise<{ id: string; name: string }> {
  const name = `Paper ${crypto.randomUUID().slice(0, 8)}`;
  await page.goto("/portfolio");
  const form = box(page, "Open a paper account");
  await form.getByLabel("Name of the account").fill(name);
  await form.getByRole("button", { name: "Open it" }).click();
  await expect(page).toHaveURL(/account=/);
  await expect(page.getByLabel("Account", { exact: true }).locator("option:checked")).toHaveText(`${name} (paper)`);
  return { id: new URL(page.url()).searchParams.get("account") ?? "", name };
}

async function finished(page: Page, path: string, part: string): Promise<void> {
  await expect.poll(async () => ((await call(page, path)).body[part] as { state: string }).state, { timeout: 120_000 }).toBe("done");
}

/** Takes a strategy through every step that it needs before paper trading. EDGE has a planted pattern. */
export async function approved(page: Page): Promise<{ id: string; name: string }> {
  const made = await saveStrategy(page, "Approved", "EDGE");
  const day = (ago: number) => new Date(Date.now() - ago * 86_400_000).toISOString().slice(0, 10);
  const test = { version_id: made.id, start: day(1_095), end: day(367), cash: "100000", values: {} };
  const ask = async (path: string, body: unknown): Promise<string> => {
    const reply = await call(page, path, body);
    expect(reply.status, JSON.stringify(reply.body)).toBeLessThan(300);
    return String(reply.body.id);
  };
  const step = (state: string, evidence_id?: string) => ask(`strategies/versions/${made.id}/states`, { state, reason: "for a test", evidence_id });
  const backtest = await ask("backtests", test);
  await finished(page, `backtests/${backtest}`, "backtest");
  await step("tested", backtest);
  const check = await ask("validations", test);
  await finished(page, `validations/${check}`, "check");
  const final = await ask(`validations/${check}/final`, {});
  await finished(page, `validations/${final}`, "check");
  await step("validated", final);
  await step("paper");
  return made;
}
