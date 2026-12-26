import { expect, test } from "@playwright/test";

test("the page opens without errors and says that it is paper only", async ({ page }) => {
  const problems: string[] = [];
  page.on("pageerror", (error) => problems.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") problems.push(message.text());
  });

  await page.goto("/");

  await expect(page).toHaveTitle("QuantDesk");
  await expect(page.getByRole("heading", { level: 1, name: "QuantDesk" })).toBeVisible();
  await expect(page.getByText("Paper trading only")).toBeVisible();
  expect(problems).toEqual([]);
});
