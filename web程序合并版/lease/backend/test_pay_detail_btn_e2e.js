/* 交互闭环测试：点击「详情」→ 收款明细弹窗打开 → 关闭按钮 → 弹窗关闭 */
const fs = require("fs");
const path = require("path");
const os = require("os");

function findChrome() {
  const candidates = [];
  const abHome = path.join(os.homedir(), ".agent-browser", "browsers");
  try { for (const d of fs.readdirSync(abHome)) candidates.push(path.join(abHome, d, "chrome.exe")); } catch (e) {}
  candidates.push(
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe"
  );
  for (const p of candidates) { try { if (p && fs.existsSync(p)) return p; } catch (e) {} }
  return null;
}
let chromium;
try { ({ chromium } = require("playwright-core")); }
catch (e) { ({ chromium } = require(path.join(os.homedir(), "AppData/Roaming/npm/node_modules/openclaw/node_modules/playwright-core"))); }

const BASE = process.env.LEASE_BASE_URL || "http://127.0.0.1:8000/";

(async () => {
  const out = {};
  let browser;
  try {
    browser = await chromium.launch({ executablePath: findChrome(), headless: true, args: ["--no-sandbox"] });
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.goto(BASE, { waitUntil: "domcontentloaded", timeout: 20000 });
    await page.fill("#username", "admin");
    await page.fill("#password", "admin");
    await page.click("#login-btn");
    await page.waitForURL(/app\.html/, { timeout: 8000 });
    await page.waitForTimeout(1500);
    await page.evaluate(() => {
      const links = document.querySelectorAll(".nav-item, .nav a, [data-page]");
      for (const el of links) if ((el.textContent || "").includes("合同管理")) { el.click(); return; }
    });
    await page.waitForTimeout(1200);
    await page.evaluate(() => {
      const tr = document.querySelector(".data-table tbody tr[data-no]");
      if (tr) tr.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    });
    await page.waitForTimeout(1500);
    out.detailTitle = await page.$eval("#modalTitle", el => el.textContent.trim()).catch(() => "NO_MODAL");

    // 点击「详情」
    await page.click("#fPayDetailBtn");
    await page.waitForTimeout(1200);
    out.payTitle = await page.$eval("#modalTitle", el => el.textContent.trim()).catch(() => "NO_MODAL");
    out.payTableRows = await page.$$eval("#modalBody .data-table tbody tr", trs => trs.length).catch(() => 0);
    await page.screenshot({ path: path.join(__dirname, "..", "logs", "diag_payments_modal.png") });

    // 点「关闭」按钮
    await page.evaluate(() => {
      const btns = [...document.querySelectorAll("#modalBody .form-actions button")];
      const close = btns.find(b => b.textContent.trim() === "关闭");
      if (close) close.click();
    });
    await page.waitForTimeout(400);
    out.maskHiddenAfterClose = await page.$eval("#modalMask", el => el.hidden);

    // 再次打开合同详情，测遮罩点击关闭
    await page.evaluate(() => {
      const tr = document.querySelector(".data-table tbody tr[data-no]");
      if (tr) tr.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    });
    await page.waitForTimeout(800);
    await page.click("#fPayDetailBtn");
    await page.waitForTimeout(1000);
    await page.evaluate(() => document.getElementById("modalMask").click());
    await page.waitForTimeout(400);
    out.maskHiddenAfterMaskClick = await page.$eval("#modalMask", el => el.hidden);
    out.pageErrors = errors.slice(0, 5);
    out.PASS = /收款明细/.test(out.payTitle) && out.maskHiddenAfterClose === true && out.maskHiddenAfterMaskClick === true && errors.length === 0;
    console.log(JSON.stringify(out, null, 2));
  } catch (e) {
    out.fatal = e.message;
    console.log(JSON.stringify(out, null, 2));
    process.exit(1);
  } finally {
    if (browser) await browser.close().catch(() => {});
  }
})();
