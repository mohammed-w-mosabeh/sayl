// A guest in a real Chromium: opens the invitation, agrees, and helps until stdin closes.
// Usage: PLAYWRIGHT_CORE=<dir> [CHROME=<bin>] node guest.mjs <url> <screenshot folder>
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_CORE);
const [url, out] = process.argv.slice(2);

const browser = await chromium.launch({ executablePath: process.env.CHROME });
const context = await browser.newContext({ locale: "ar", viewport: { width: 390, height: 780 } });
const page = await context.newPage();
page.on("console", (message) => message.type() === "error" && console.error(`console: ${message.text()}`));
page.on("pageerror", (error) => console.error(`page: ${error.message}`));
await page.goto(url);
await page.locator("#name").fill("سارة");
await page.screenshot({ path: `${out}/guest-ask-ar.png` });
await page.locator("#language").click();
await page.screenshot({ path: `${out}/guest-ask-en.png` });
await page.locator("#start").click();
await page.locator("#work").waitFor();
await page.reload(); // It comes back as the same guest.
await page.locator("#work").waitFor();
process.stdout.write("ready\n");
await new Promise((resolve) => process.stdin.resume().on("end", resolve));
await page.waitForTimeout(1200);
await page.screenshot({ path: `${out}/guest-work-ar.png` });
await browser.close();
