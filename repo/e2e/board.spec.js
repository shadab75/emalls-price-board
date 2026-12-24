import { expect, test } from "@playwright/test";

test("highlights the cheapest offer", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("li.best")).toHaveText("Kish Tech: 96,900,000 toman");
});

test("lists every shop from cheapest to most expensive", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#offers li")).toHaveCount(4);
  await expect(page.locator("#offers li").last()).toContainText("Tehran Gadget");
});

test("serves the build of the commit under test", async ({ page }) => {
  test.skip(!process.env.GITHUB_SHA, "runs only on GitHub Actions");
  await page.goto("/");
  await expect(page.locator('meta[name="build-commit"]')).toHaveAttribute("content", process.env.GITHUB_SHA);
});
