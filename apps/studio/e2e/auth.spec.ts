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

test("sign-in honours a non-default ?next=", async ({ page, account }) => {
  await page.request.post("/api/auth/signup", { data: account });
  await page.context().clearCookies();
  await page.goto("/sign-in?next=%2Fagents");
  await formReady(page);
  await page.getByLabel("Email").fill(account.email);
  await page.getByLabel("Password", { exact: true }).fill(account.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/agents$/);
});

test("an off-site ?next= falls back to /home", async ({ page, account }) => {
  await page.request.post("/api/auth/signup", { data: account });
  await page.context().clearCookies();
  await page.goto("/sign-in?next=%2F%09%2Fevil.com");
  await formReady(page);
  await page.getByLabel("Email").fill(account.email);
  await page.getByLabel("Password", { exact: true }).fill(account.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/localhost:3100\/home$/);
});

test("a 429 on sign-in shows the API detail", async ({ page, account }) => {
  await page.route("**/api/auth/login", (route) =>
    route.fulfill({ status: 429, json: { detail: "Too many attempts. Try again in 15 minutes." } }),
  );
  await page.goto("/sign-in");
  await formReady(page);
  await page.getByLabel("Email").fill(account.email);
  await page.getByLabel("Password", { exact: true }).fill(account.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByText("Too many attempts. Try again in 15 minutes.")).toBeVisible();
});

test("a server error on /me shows a retry state, not a redirect", async ({ page, account }) => {
  await page.request.post("/api/auth/signup", { data: account });
  let fail = true;
  await page.route("**/api/auth/me", (route) =>
    fail ? route.fulfill({ status: 500, json: { detail: "boom" } }) : route.continue(),
  );
  await page.goto("/home");
  await expect(page.getByRole("heading", { name: "Can't reach Zerolag right now" })).toBeVisible();
  await expect(page).toHaveURL(/\/home$/);
  fail = false;
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
});

test("another account never sees the previous account's name", async ({ page, account }) => {
  await fillSignUp(page, account.email, account.password); // name "Test Person"
  await expect(page).toHaveURL(/\/onboarding$/);
  await page.goto("/home");
  const open = async () => {
    if (page.viewportSize()!.width < 768) await page.getByRole("button", { name: "Open menu" }).click();
  };
  await open();
  await expect(page.getByRole("button", { name: /Test Person/ })).toBeVisible();
  await page.getByRole("button", { name: /Test Person/ }).click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/sign-in$/);
  await formReady(page);

  const other = { email: account.email.replace("@", "-b@"), password: account.password };
  await page.request.post("/api/auth/signup", { data: other });
  await page.context().clearCookies();
  await page.goto("/sign-in");
  await formReady(page);
  await page.getByLabel("Email").fill(other.email);
  await page.getByLabel("Password", { exact: true }).fill(other.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/home$/);
  await open();
  await expect(page.getByRole("button", { name: new RegExp(other.email.slice(0, 12)) })).toBeVisible();
  await expect(page.getByText("Test Person")).toHaveCount(0);
});
