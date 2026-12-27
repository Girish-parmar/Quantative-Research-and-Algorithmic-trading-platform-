import type { WebSocketRoute } from "@playwright/test";
import { as, checkAccess, expect, fits, screens, test } from "./helpers";

test.use(as("owner"));
const LOST = "Connection lost";

test("every screen opens, says that it is paper and is connected", async ({ page }) => {
  for (const path of await screens(page)) {
    await page.goto(path);
    await expect(page.locator("#content h1"), path).toHaveCount(1);
    await expect(page.getByText("Paper trading only"), path).toBeVisible();
    await expect(page.getByRole("status", { name: "Connection" }), path).toHaveText(/Connected/);
    await expect(page.getByText(LOST), path).toHaveCount(0);
    await fits(page);
  }
});

test("every screen passes the access rules", async ({ page }) => {
  test.setTimeout(120_000);
  for (const path of await screens(page)) {
    await page.goto(path);
    await expect(page.locator("#content h1")).toHaveCount(1);
    await expect(page.getByText("Loading")).toHaveCount(0);
    await checkAccess(page);
  }
});

test("on a phone every screen fits and the menu opens", async ({ page }) => {
  const all = await screens(page);
  await page.setViewportSize({ width: 390, height: 800 });
  for (const path of all) {
    await page.goto(path);
    await expect(page.locator("#content h1")).toHaveCount(1);
    await expect(page.getByText("Loading")).toHaveCount(0);
    await fits(page);
  }
  await page.getByRole("button", { name: "Menu" }).click();
  await expect(page.getByRole("navigation", { name: "Screens" }).getByRole("link").first()).toBeVisible();
});

test.describe("when something is wrong", () => {
  test.use({ mayFail: true });

  test("J17: every screen shows a lost connection, and the right state returns", async ({ page }) => {
    test.setTimeout(120_000);
    const open = new Set<WebSocketRoute>();
    let cut = false;
    await page.routeWebSocket("**/api/v1/updates", async (socket) => {
      if (cut) { await socket.close({ code: 1011 }); return; }
      socket.connectToServer();
      open.add(socket);
    });
    for (const path of await screens(page)) {
      cut = false;
      await page.goto(path);
      await expect(page.getByRole("status", { name: "Connection" })).toHaveText(/Connected/);
      cut = true;
      for (const socket of open) await socket.close({ code: 1011 });
      open.clear();
      await expect(page.getByRole("alert").filter({ hasText: LOST }), path).toBeVisible();
    }
    await page.goto("/");
    await expect(page.getByText(LOST)).toBeVisible();
    await page.waitForTimeout(500);
    let loaded = 0;
    page.on("response", (reply) => { if (reply.url().includes("/api/v1/notifications")) loaded += 1; });
    cut = false;
    await expect(page.getByText(LOST)).toHaveCount(0, { timeout: 15_000 });
    await expect(page.getByRole("status", { name: "Connection" })).toHaveText(/Connected/);
    await expect.poll(() => loaded).toBeGreaterThan(0);
  });

  test("a server that says nothing any more counts as lost", async ({ page }) => {
    await page.clock.install();
    let first = true;
    await page.routeWebSocket("**/api/v1/updates", (socket) => {
      if (first) socket.send(JSON.stringify({ number: 1, topics: [] }));
      first = false;
    });
    await page.goto("/");
    await expect(page.getByRole("status", { name: "Connection" })).toHaveText(/Connected/);
    await page.clock.runFor(8_000);
    await expect(page.getByText(LOST)).toHaveCount(0);
    await page.clock.runFor(8_000);
    await expect(page.getByText(LOST)).toBeVisible();
  });

  test("a missing number loads everything again, and a topic loads only its own part", async ({ page }) => {
    let socket: WebSocketRoute | undefined;
    await page.routeWebSocket("**/api/v1/updates", (made) => {
      socket = made;
      made.send(JSON.stringify({ number: 7, topics: [] }));
    });
    const asked: string[] = [];
    page.on("request", (item) => { if (item.url().includes("/api/v1/")) asked.push(new URL(item.url()).pathname); });
    await page.goto("/");
    await expect(page.getByRole("status", { name: "Connection" })).toHaveText(/Connected/);
    await expect.poll(() => asked).toContain("/api/v1/notifications");
    await page.waitForTimeout(500);
    asked.length = 0;
    socket?.send(JSON.stringify({ number: 8, topics: ["orders"] }));
    await page.waitForTimeout(1_500);
    expect(asked).not.toContain("/api/v1/notifications");
    socket?.send(JSON.stringify({ number: 9, topics: ["alerts"] }));
    await expect.poll(() => asked).toContain("/api/v1/notifications");
    asked.length = 0;
    socket?.send(JSON.stringify({ number: 11, topics: [] }));
    await expect.poll(() => asked).toContain("/api/v1/notifications");
    await expect.poll(() => asked).toContain("/api/v1/auth/session");
  });

  test("a failed request shows its message, what to do and its trace ID", async ({ page }) => {
    const body = { code: "SYSTEM_UNAVAILABLE", message: "The store is closed.", action: "Try again soon.", trace_id: "01JTRACE", retryable: true };
    await page.route("**/api/v1/notifications?*", (route) => route.fulfill({ status: 503, json: body }));
    await page.goto("/");
    const alert = page.getByRole("alert").filter({ hasText: "The store is closed." });
    await expect(alert).toContainText("Try again soon.");
    await expect(alert).toContainText("01JTRACE");
    await page.unroute("**/api/v1/notifications?*");
    await alert.getByRole("button", { name: "Try again" }).click();
    await expect(alert).toHaveCount(0);
  });

  test("when the application cannot be reached at first, the page says so and recovers", async ({ page }) => {
    await page.route("**/api/v1/**", (route) => route.abort());
    await page.goto("/");
    await expect(page.getByRole("alert")).toContainText("cannot be reached");
    await page.unroute("**/api/v1/**");
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  });

  test("a screen that breaks does not take the menu with it", async ({ page }) => {
    await page.route("**/api/v1/notifications?*", (route) => route.fulfill({ status: 200, json: { display_name: { wrong: "shape" } } }));
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "This screen has a problem" })).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Screens" })).toBeVisible();
    await expect(page.getByText("Paper trading only")).toBeVisible();
  });
});

test("an unknown address says so", async ({ page }) => {
  await page.goto("/does/not/exist");
  await expect(page.getByRole("heading", { name: "There is no such screen" })).toBeVisible();
  await page.getByRole("link", { name: "Go to the start" }).click();
  await expect(page).toHaveURL("/");
});

test("the back button and the keyboard work", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("navigation", { name: "Screens" })).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to the content" })).toBeFocused();
  await page.goto("/does/not/exist");
  await page.getByRole("link", { name: "Go to the start" }).click();
  await page.goBack();
  await expect(page.getByRole("heading", { name: "There is no such screen" })).toBeVisible();
});
