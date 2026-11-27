import { formReady, test, expect } from "./fixtures";

test.use({ signedIn: false });

async function fillSignUp(page: import("@playwright/test").Page, email: string, password: string) {
  await page.goto("/sign-up");
  await formReady(page);
  await page.getByLabel("Full name").fill("Test Person");
  await page.getByLabel("Work email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
}

test("signup lands on onboarding; me shows the email", async ({ page, account }) => {
  await fillSignUp(page, account.email, account.password);
  await expect(page).toHaveURL(/\/onboarding$/);
  const res = await page.request.get("/api/auth/me");
  expect(res.status()).toBe(200);
  expect((await res.json()).email).toBe(account.email);
  // the user menu shows the real email
  await page.goto("/home");
  if (page.viewportSize()!.width < 768) await page.getByRole("button", { name: "Open menu" }).click();
  await expect(page.getByRole("button", { name: /Test Person/ })).toBeVisible();
  await page.getByRole("button", { name: /Test Person/ }).click();
  await expect(page.getByText(account.email)).toBeVisible();
});

test("signing up twice with the same email shows the duplicate error", async ({ page, account }) => {
  const res = await page.request.post("/api/auth/signup", { data: account });
  expect(res.status()).toBe(201);
  await page.context().clearCookies();
  await fillSignUp(page, account.email, account.password);
  await expect(page.getByText("An account with this email already exists")).toBeVisible();
  await expect(page).toHaveURL(/\/sign-up$/);
});

test("sign in with a wrong password shows the error", async ({ page, account }) => {
  await page.request.post("/api/auth/signup", { data: account });
  await page.context().clearCookies();
  await page.goto("/sign-in");
  await formReady(page);
  await page.getByLabel("Email").fill(account.email);
  await page.getByLabel("Password", { exact: true }).fill("not-the-password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByText("Email or password is incorrect")).toBeVisible();
  await expect(page).toHaveURL(/\/sign-in$/);
});

test("sign out, then /home redirects to sign-in and signing in returns to /home", async ({ page, account }) => {
  await page.request.post("/api/auth/signup", { data: account });
  await page.goto("/home");
  await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
  if (page.viewportSize()!.width < 768) await page.getByRole("button", { name: "Open menu" }).click();
  await page.getByRole("button", { name: new RegExp(account.email.slice(0, 12)) }).click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/sign-in$/);

  await page.goto("/home");
  await expect(page).toHaveURL(/\/sign-in\?next=%2Fhome$/);
  await formReady(page);

  await page.getByLabel("Email").fill(account.email);
  await page.getByLabel("Password", { exact: true }).fill(account.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/home$/);
  await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
});

test("an unauthenticated deep link keeps its query through sign-in", async ({ page, account }) => {
  await page.request.post("/api/auth/signup", { data: account });
  await page.context().clearCookies();
  await page.goto("/agents?x=1");
  await expect(page).toHaveURL(/\/sign-in\?next=%2Fagents%3Fx%3D1$/);
});

test("google and github buttons show the coming-later toast", async ({ page }) => {
  await page.goto("/sign-in");
  await formReady(page);
  await page.getByRole("button", { name: "Continue with Google" }).click();
  await expect(page.getByText("Google sign-in is coming in a later release")).toBeVisible();
  await expect(page).toHaveURL(/\/sign-in$/);
  await page.getByRole("button", { name: "Continue with GitHub" }).click();
  await expect(page.getByText("GitHub sign-in is coming in a later release")).toBeVisible();
});
