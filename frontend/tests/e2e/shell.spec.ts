import type { WebSocketRoute } from "@playwright/test";
import { as, checkAccess, expect, fits, menu, screens, test } from "./helpers";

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

  test("after an ended session and a new login, changes are loaded again", async ({ page }) => {
    let socket: WebSocketRoute | undefined;
    let away = false;
    let number = 0;
    await page.routeWebSocket("**/api/v1/updates", (made) => { socket = made; made.send(JSON.stringify({ number: ++number, topics: [] })); });
    await page.route("**/api/v1/auth/session", async (route) => {
      const real = await route.fetch();
      await route.fulfill({ response: real, json: { ...(await real.json() as object), ...(away ? { person: null } : {}) } });
    });
    await page.route("**/api/v1/auth/login", async (route) => { away = false; await route.fulfill({ json: {} }); });
    await page.goto("/");
    await expect(page.getByRole("status", { name: "Connection" })).toHaveText(/Connected/);
    away = true;
    // Changes arrive without a pause, so one is always waiting to be loaded when the session ends.
    const flood = setInterval(() => { socket?.send(JSON.stringify({ number: ++number, topics: ["orders", "session"] })); }, 5);
    await expect(page.getByText("Your session has ended")).toBeVisible();
    clearInterval(flood);
    await page.getByLabel("Name").fill("Somebody");
    await page.getByLabel("Password").fill("a password");
    await page.getByLabel("Code from the phone").fill("123456");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("status", { name: "Connection" })).toHaveText(/Connected/);
    await expect(page.getByText("Loading")).toHaveCount(0);
    const asked = page.waitForRequest("**/api/v1/notifications?*", { timeout: 3_000 });
    socket?.send(JSON.stringify({ number: ++number, topics: ["alerts"] }));
    await asked;
  });

  test("changes that never stop do not keep the answers away", async ({ page }) => {
    let socket: WebSocketRoute | undefined;
    let number = 0;
    let made = 0;
    await page.routeWebSocket("**/api/v1/updates", (one) => { socket = one; one.send(JSON.stringify({ number: ++number, topics: [] })); });
    // A slow answer, as from an account with many holdings.
    await page.route("**/api/v1/notifications?*", async (route) => {
      const alert = { id: crypto.randomUUID(), severity: "high", code: "DATA_STALE", title: "Slow", body: `Answer ${String(++made)}`, trace_id: null, created_at: new Date().toISOString(), accepted_at: null };
      await new Promise((done) => { setTimeout(done, 700); });
      await route.fulfill({ json: [alert] }).catch(() => undefined);
    });
    await page.goto("/");
    const text = page.getByText(/Answer \d+/).first();
    await expect(text).toBeVisible();
    const seen = new Set<string>();
    const flood = setInterval(() => { socket?.send(JSON.stringify({ number: ++number, topics: ["alerts"] })); }, 100);
    for (let turn = 0; turn < 25; turn += 1) {
      await page.waitForTimeout(200);
      seen.add(await text.innerText());
    }
    clearInterval(flood);
    expect(seen.size).toBeGreaterThan(3);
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
    await menu(page);
    await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  });

  test("a screen that breaks does not take the menu with it", async ({ page }) => {
    await page.route("**/api/v1/notifications?*", (route) => route.fulfill({ status: 200, json: { display_name: { wrong: "shape" } } }));
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "This screen has a problem" })).toBeVisible();
    await menu(page);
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
  await menu(page);
  await page.reload(); // the keyboard begins at the top again
  await expect(page.getByRole("navigation", { name: "Screens", includeHidden: true })).toBeAttached();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to the content" })).toBeFocused();
  await page.goto("/does/not/exist");
  await page.getByRole("link", { name: "Go to the start" }).click();
  await page.goBack();
  await expect(page.getByRole("heading", { name: "There is no such screen" })).toBeVisible();
});
