import { AxeBuilder } from "@axe-core/playwright";
import { expect, type Page, test as base } from "@playwright/test";
import { stateOf } from "./stack/stack";

/**
 * What Safari says about a request to our own address when its page is left in that moment. An address that is
 * really forbidden gives one more error, "is not allowed by Access-Control-Allow-Origin", which still fails a test.
 */
const LEFT = /^\/127\.0\.0\.1:4174\/api\/v1\/\S+ due to access control checks\.$/;

/** Fails the test if the page writes an error or an error of the page itself was not caught. */
export const test = base.extend<{ mayFail: boolean; problems: string[] }>({
  /** The browser itself notes a refused request as an error. Tests that need one set this. */
  mayFail: [false, { option: true }],
  problems: [
    async ({ page, mayFail }, use) => {
      const problems: string[] = [];
      page.on("pageerror", (error) => {
        if (!LEFT.test(error.message)) problems.push(error.message);
      });
      page.on("console", (message) => {
        if (message.type() === "error") problems.push(message.text());
      });
      await use(problems);
      if (!mayFail) expect(problems, "errors in the browser").toEqual([]);
    },
    { auto: true },
  ],
});

export const as = (role: "owner" | "trader" | "viewer") => ({ storageState: stateOf(role) });

/** On a phone the menu is closed until somebody opens it. */
export async function menu(page: Page): Promise<void> {
  const nav = page.getByRole("navigation", { name: "Screens", includeHidden: true });
  await expect(nav).toBeAttached();
  if (!(await nav.isVisible())) await page.getByRole("button", { name: "Menu", exact: true }).click();
  await expect(nav).toBeVisible();
}

/** The addresses of all screens in the menu that this person sees. */
export async function screens(page: Page): Promise<string[]> {
  await page.goto("/");
  const links = page.getByRole("navigation", { name: "Screens", includeHidden: true }).getByRole("link", { includeHidden: true });
  await expect(links.first()).toBeAttached();
  return links.evaluateAll((found) => found.map((link) => link.getAttribute("href") ?? ""));
}

/** Contrast, names, order and the other rules of WCAG 2.2 AA that a program can check. */
export async function checkAccess(page: Page): Promise<void> {
  const tags = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
  const { violations } = await new AxeBuilder({ page }).withTags(tags).analyze();
  expect(violations.map((item) => `${item.id}: ${item.nodes.map((node) => node.html).join(" | ")}`)).toEqual([]);
}

/** Nothing sticks out sideways. */
export async function fits(page: Page): Promise<void> {
  const extra = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(extra).toBeLessThanOrEqual(0);
}

export { expect };
