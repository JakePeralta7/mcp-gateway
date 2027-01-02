import { expect, test } from "@playwright/test";

const setupToken = process.env.E2E_SETUP_TOKEN ?? "";
const username = "e2e-admin";
const password = "correct-horse-battery-staple-42";

test.describe.configure({ mode: "serial" });

async function signIn(page: import("@playwright/test").Page) {
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
}

test("first-run-setup: bootstrap wizard creates the admin and completes setup", async ({
  page,
}) => {
  expect(setupToken, "E2E_SETUP_TOKEN must hold the boot-minted setup token").not.toBe("");
  await page.goto("/setup");
  await expect(page.getByRole("heading", { name: "Set up mcp-gateway" })).toBeVisible();
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Confirm password").fill(password);
  await page.getByLabel("Setup token").fill(setupToken);
  await page.getByRole("button", { name: "Create admin account" }).click();

  await expect(page.getByRole("heading", { name: "Configure the gateway" })).toBeVisible();
  // Config values load after the step heading; wait for a rendered field before
  // saving so the revision is populated.
  await expect(page.getByLabel("Clickhouse URL")).toBeVisible();
  await page.getByRole("button", { name: "Save and continue" }).click();
  await expect(page.getByRole("heading", { name: "Ready to go" })).toBeVisible();
  await page.getByRole("button", { name: "Finish setup" }).click();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
});

test("session-login: sign out, protected-route redirect and login", async ({ page }) => {
  await signIn(page);
  await page.getByRole("button", { name: "Sign out" }).first().click();
  await expect(page).toHaveURL(/\/login$/);

  await page.goto("/agents");
  await expect(page).toHaveURL(/\/login$/);
  await signIn(page);
});

test("admin-navigation: critical admin pages render for the signed-in admin", async ({ page }) => {
  await signIn(page);
  await page.goto("/mcps/configured");
  await expect(page.getByRole("heading", { name: "Configured MCPs", exact: true })).toBeVisible();
  await page.goto("/policies");
  await expect(page.getByRole("heading", { name: "Policies", exact: true })).toBeVisible();
  await page.goto("/audit");
  await expect(page.getByRole("heading", { name: "Audit Logs", exact: true })).toBeVisible();
  await page.goto("/settings/database");
  await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();
  await page.goto("/docs");
  await expect(
    page.getByRole("heading", { name: /Documentation|mcp-gateway/i }).first(),
  ).toBeVisible();
});
