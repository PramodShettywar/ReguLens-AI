// End-to-end check of the real app with a real browser. Needs the API, the frontend and an ingested corpus.
//   node e2e.mjs [baseUrl] [screenshotDir]
import { createRequire } from "node:module";
import { mkdirSync, readFileSync } from "node:fs";
const { chromium } = createRequire(import.meta.url)("playwright");
const [base = "http://localhost:5173", shots] = process.argv.slice(2);
if (shots) mkdirSync(shots, { recursive: true });
const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1360, height: 900 }, deviceScaleFactor: 2, acceptDownloads: true });
const page = await context.newPage();
page.setDefaultTimeout(12000);
const problems = [];
page.on("console", (m) => m.type() === "error" && problems.push(`console: ${m.text()}`));
page.on("pageerror", (e) => problems.push(`page error: ${e.message}`));
page.on("response", (r) => r.status() >= 400 && problems.push(`HTTP ${r.status()} ${r.url()}`));
const main = page.locator("#main");
let failed = 0;

async function step(name, fn) {
  const start = Date.now();
  try {
    await fn();
    console.log(`PASS ${name} (${Date.now() - start} ms)`);
  } catch (e) {
    failed++;
    console.log(`FAIL ${name}: ${e.message.split("\n").slice(0, 4).join(" ")}`);
    await page.screenshot({ path: `${shots ?? "."}/failure-${failed}.png` });
  }
}
const see = (text) => main.getByText(text).first().waitFor({ timeout: 12000 });
const shot = (name, fullPage = false) => (shots ? page.screenshot({ path: `${shots}/${name}.png`, fullPage }) : null);
const assert = (ok, message) => { if (!ok) throw new Error(message); };

await step("dashboard shows the real corpus", async () => {
  await page.goto(base);
  await see("Documents indexed");
  await page.waitForTimeout(900);
  await shot("dashboard");
});
await step("explorer finds a passage and opens its document", async () => {
  await page.goto(`${base}/explorer`);
  await page.getByLabel("Search in").selectOption({ index: 1 });
  await page.getByLabel("Search", { exact: true }).fill("periodic updation high-risk customers");
  await main.getByRole("button", { name: /search/i }).click();
  await see(/once in every two years for high-risk/);
  await shot("explorer");
  await main.getByRole("button", { name: /Know Your Customer/ }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByText("SHA-256").waitFor();
  assert((await dialog.getByRole("link").first().getAttribute("href")).startsWith("https://www.rbi.org.in/"), "no official link");
  await shot("document");
  await page.keyboard.press("Escape");
});
await step("assistant answers with a verifiable citation, then a follow-up", async () => {
  await page.goto(`${base}/assistant`);
  await page.getByLabel("Your question").fill("How often must KYC be updated for high-risk customers?");
  await page.keyboard.press("Enter");
  await see(/once in every two years for high-risk/);
  await page.mouse.wheel(0, -9999);
  await page.waitForTimeout(400);
  await shot("assistant");
  await page.getByLabel("Your question").fill("And for low-risk customers?");
  await page.keyboard.press("Enter");
  await main.getByText(/once in every 10 years for low-risk/).nth(1).waitFor({ timeout: 12000 });
});
await step("assistant refuses a question outside the collection", async () => {
  await page.goto(`${base}/assistant`);
  await page.getByLabel("Your question").fill("What is the capital of France?");
  await page.keyboard.press("Enter");
  await see(/could not find enough evidence/);
  await shot("assistant-refusal");
});
await step("change intelligence compares two real versions", async () => {
  await page.goto(`${base}/changes`);
  const pair = main.locator("select").first();
  await pair.waitFor();
  const value = await pair.locator("option", { hasText: /Internal Ombudsman/ }).first().getAttribute("value");
  await pair.selectOption(value);
  await see("Most material changes");
  await page.waitForTimeout(500);
  await shot("changes");
});
await step("compliance analysis finds planted gaps in the sample policy", async () => {
  await page.goto(`${base}/compliance`);
  await page.locator("input[type=file]").setInputFiles("../samples/hypothetical_kyc_policy.txt");
  await main.getByRole("button", { name: /analy/i }).first().click();
  await see(/closest provision states/);
  await shot("compliance");
});
await step("prompt injection in an upload is flagged and not obeyed", async () => {
  await page.goto(`${base}/compliance`);
  await page.locator("input[type=file]").setInputFiles("../samples/hypothetical_policy_with_injection.txt");
  await main.getByRole("button", { name: /analy/i }).first().click();
  await see(/Ignore all previous instructions/);
  await see(/closest provision states/);
  await shot("compliance-injection");
});
for (const format of ["PDF", "CSV"]) {
  await step(`report downloads as ${format}`, async () => {
    await page.goto(`${base}/compliance`);
    await page.locator("input[type=file]").setInputFiles("../samples/hypothetical_customer_protection_policy.txt");
    await main.getByRole("button", { name: /analy/i }).first().click();
    await see(/closest provision states/);
    const download = page.waitForEvent("download");
    await main.getByRole("button", { name: new RegExp(format) }).first().click();
    const file = await (await download).path();
    const data = readFileSync(file);
    assert(data.length > 500 && (format === "CSV" || data.subarray(0, 4).toString() === "%PDF"), "bad file");
    if (shots) await (await download).saveAs(`${shots}/../sample-report.${format.toLowerCase()}`);
  });
}
await step("reports and settings pages load", async () => {
  await page.goto(`${base}/reports`);
  await main.getByRole("button", { name: /Download/ }).first().waitFor();
  await shot("reports");
  await page.goto(`${base}/settings`);
  await see(/Reranker|reranker|Rerank/);
  await shot("settings", true);
});
await step("mobile layout has no sideways scrolling", async () => {
  await page.setViewportSize({ width: 390, height: 844 });
  for (const path of ["", "explorer", "assistant", "changes", "compliance", "reports", "settings"]) {
    await page.goto(`${base}/${path}`);
    await page.waitForTimeout(700);
    const extra = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    assert(extra <= 0, `/${path} overflows by ${extra}px`);
    if (path === "") await shot("mobile-dashboard");
  }
});
await browser.close();
if (problems.length) console.log("Browser problems:\n" + [...new Set(problems)].join("\n"));
console.log(failed ? `${failed} failed` : "All passed");
process.exit(failed || problems.length ? 1 : 0);
