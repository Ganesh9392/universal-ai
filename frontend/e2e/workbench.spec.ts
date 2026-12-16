import { expect, test, type Page } from "@playwright/test";

const PASSWORD = process.env.SEED_PASSWORD ?? "ChangeMe!123";

async function login(page: Page, user: string) {
  await page.goto("/");
  await page.getByLabel("Username").fill(user);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("new-chat")).toBeVisible();
}

test("florist booking: plan review, clarification, explicit approval, verified result", async ({ page }) => {
  await login(page, "ops");
  await page.getByTestId("composer").fill("Book a bouquet of 20 red roses for tomorrow");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByTestId("messages")).toContainText("Plan ready", { timeout: 15_000 });

  await page.getByRole("tab", { name: "Workflow" }).click();
  await expect(page.getByTestId("workflow-graph")).toBeVisible();
  await page.getByRole("button", { name: "Run plan" }).click();

  await expect(page.getByText("What is the full delivery address?").last()).toBeVisible({ timeout: 15_000 });
  await page.getByTestId("composer").fill("Deliver to 12 MG Road, Indiranagar, Bengaluru");
  await page.getByRole("button", { name: "Send" }).click();

  await page.getByRole("tab", { name: /Approvals/ }).click();
  const card = page.getByTestId("approval-card");
  await expect(card).toContainText("Create booking", { timeout: 15_000 });
  await expect(card).toContainText("SANDBOX");
  await card.getByRole("button", { name: "Approve" }).click();

  await page.getByRole("tab", { name: "Results" }).click();
  await expect(page.getByText("VERIFIED SUCCESS").first()).toBeVisible({ timeout: 20_000 });
  await page.getByRole("tab", { name: "Evidence" }).click();
  await expect(page.getByText("Evidence receipts")).toBeVisible();
  await page.getByRole("tab", { name: "Execution" }).click();
  await expect(page.getByTestId("timeline")).toContainText("run.finished");
});

test("knowledge question returns a cited answer", async ({ page }) => {
  await login(page, "clinician");
  await page.getByTestId("composer").fill("What is the latest HbA1c for patient HSS-P1001 in the HSS charts?");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByTestId("messages")).toContainText("HbA1c 7.6%", { timeout: 20_000 });
  await expect(page.getByTestId("messages")).toContainText("[C1]");
});

test("unsupported request shows a capability gap; viewer cannot see admin pages", async ({ page }) => {
  await login(page, "viewer");
  await expect(page.getByRole("button", { name: "Audit log" })).toHaveCount(0);
  await page.getByTestId("composer").fill("Translate this contract into Tamil");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByTestId("messages")).toContainText("no registered capability", { timeout: 15_000 });
});
