import { request } from "@playwright/test";
import { as, checkAccess, expect, fits, menu, test } from "./helpers";
import { ADDRESS, invite, join_, PASSWORD, phoneCode, post, stateOf } from "./stack/stack";

const guests: string[] = [];

async function newPerson(): Promise<{ name: string; token: string }> {
  const owner = await request.newContext({ storageState: stateOf("owner") });
  const name = `Guest ${crypto.randomUUID().slice(0, 8)}`;
  const { token, user_id } = await invite(owner, name, "viewer");
  guests.push(user_id);
  await owner.dispose();
  return { name, token };
}

test.afterAll(async () => {
  const owner = await request.newContext({ storageState: stateOf("owner") });
  for (const guest of guests) await post(owner, `users/${guest}/disable`, {});
  await owner.dispose();
});

test("J01: join with an invitation, sign in with the second factor, sign out; no secret stays behind", async ({ page, baseURL }) => {
  const { name, token } = await newPerson();
  await page.goto("/");
  await page.getByRole("button", { name: "I have an invitation" }).click();
  await page.getByLabel("Invitation token").fill(token);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("img", { name: "Code for the phone" })).toBeVisible();
  const secret = (await page.getByTestId("code-secret").innerText()).replaceAll(" ", "");
  await page.getByLabel("New password", { exact: true }).fill(PASSWORD);
  await page.getByLabel("Repeat the password").fill(PASSWORD);
  await checkAccess(page);
  // A code lives for 30 seconds. One of the step before is used, so the login below can use the next one.
  await expect.poll(() => 30 - (Date.now() / 1000) % 30, { timeout: 12_000 }).toBeGreaterThan(8);
  await page.getByLabel("Code from the phone").fill(phoneCode(secret, -1));
  await page.getByRole("button", { name: "Finish" }).click();

  await expect(page.getByText("You can sign in now")).toBeVisible();
  await page.getByLabel("Name").fill(name);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByLabel("Code from the phone").fill(phoneCode(secret));
  await page.getByRole("button", { name: "Sign in" }).click();
  await menu(page);
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const kept = await page.evaluate(async () => ({
    local: JSON.stringify(localStorage),
    session: JSON.stringify(sessionStorage),
    databases: await indexedDB.databases(),
    caches: await caches.keys(),
    cookies: document.cookie,
    address: location.href,
  }));
  expect(kept).toEqual({ local: "{}", session: "{}", databases: [], caches: [], cookies: "", address: `${baseURL ?? ""}/` });
  const shown = await page.content();
  for (const word of [secret, token, PASSWORD]) expect(shown).not.toContain(word);

  const cookies = await page.context().cookies();
  expect(cookies.map((item) => [item.name, item.httpOnly, item.secure, item.sameSite])).toEqual([["__Host-session", true, true, "Strict"]]);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  const old = await request.newContext({ extraHTTPHeaders: { Cookie: `__Host-session=${cookies[0]?.value ?? ""}` } });
  expect((await old.get(`${ADDRESS}/api/v1/auth/me`)).status()).toBe(401);
});

test.describe("wrong input", () => {
  test.use({ mayFail: true });

  test("a wrong password says so once, and the code has to be typed again", async ({ page }) => {
    await page.goto("/");
    await page.getByLabel("Name").fill("Nobody");
    await page.getByLabel("Password").fill("wrong password 1");
    await page.getByLabel("Code from the phone").fill("123456");
    await page.getByRole("button", { name: "Sign in" }).click();
    const alert = page.getByRole("alert");
    await expect(alert).toHaveCount(1);
    await expect(alert).toContainText("Trace");
    await expect(page.getByLabel("Code from the phone")).toHaveValue("");
    await expect(page.getByLabel("Name")).toHaveValue("Nobody");
  });

  test("two different passwords are noticed before anything is sent", async ({ page }) => {
    const { token } = await newPerson();
    await page.goto("/");
    await page.getByRole("button", { name: "I have an invitation" }).click();
    await page.getByLabel("Invitation token").fill(token);
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByLabel("New password", { exact: true }).fill(PASSWORD);
    await page.getByLabel("Repeat the password").fill("another password!");
    await page.getByLabel("Code from the phone").fill("123456");
    let sent = 0;
    page.on("request", (item) => { if (item.url().includes("finish")) sent += 1; });
    await page.getByRole("button", { name: "Finish" }).click();
    await expect(page.getByText("The two passwords are different.")).toBeVisible();
    expect(sent).toBe(0);
  });

  test("when the session ends on the server, the page asks to sign in again", async ({ page, context }) => {
    const { name, token } = await newPerson();
    await join_(context.request, name, token);
    await page.goto("/");
    await menu(page);
    await expect(page.getByText(name)).toBeVisible();
    await post(context.request, "auth/logout", {});
    await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible({ timeout: 12_000 });
    await expect(page.getByText("Your session has ended")).toBeVisible();
  });
});

test("the sign-in page passes the access rules and fits a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await page.goto("/");
  await expect(page.getByLabel("Name")).toBeFocused();
  await checkAccess(page);
  await fits(page);
});

test.describe("someone who is away", () => {
  test.use(as("viewer"));
  // This test moves the clock, so the page gives up on connections that were just begun. Firefox and Safari write that down.
  test.use({ mayFail: async ({ browserName }, give) => { await give(browserName !== "chromium"); } });
  test("only requests after real use of the page keep the login alive", async ({ page }) => {
    const marks: (string | undefined)[] = [];
    page.on("request", (item) => { if (item.url().includes("/api/v1/")) marks.push(item.headers()["x-background"]); });
    await page.clock.install();
    await page.goto("/");
    await menu(page);
    await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
    expect(marks.every((mark) => mark === undefined)).toBe(true);
    await page.clock.runFor(61_000);
    marks.length = 0;
    await page.clock.runFor(60_000);
    await expect.poll(() => marks.length).toBeGreaterThan(0);
    expect(new Set(marks)).toEqual(new Set(["1"]));
  });
});
