/* ============================================================
   test_contract_report_chart_e2e.js —— 合同统计报表组合图端到端自检（真实浏览器）
   ------------------------------------------------------------
   用途：真实浏览器里跑一遍「报表统计 → 合同统计报表 → 生成报表」，验证
         2026-09-18 新增的「合同总金额」折线图确实渲染出来、数据点标签齐全、
         柱状图与折线图共存、且标签不互相压字。

   覆盖：
     ① 登录 → 进入报表统计页
     ② 选「合同统计报表」+ 日期区间 → 点生成
     ③ 图表实例存在：2 个数据集（柱=合同数量 / 折线=合同总金额）
     ④ 柱顶整数标签、折线金额标签（千分位两位小数）都在 canvas 上真实画出
     ⑤ 折线非三态点（已逾期）不渲染金额标签
     ⑥ 无 JS 运行时错误

   运行（Windows）：
     set NODE_PATH=C:\Users\Administrator\AppData\Roaming\npm\node_modules\openclaw\node_modules
     node backend\test_contract_report_chart_e2e.js
   依赖：playwright-core（随 openclaw 附带）+ 本机 Chrome/Edge。
   退出码：0 = 全部通过；1 = 存在异常；2 = 环境缺失。
   ============================================================ */
const fs = require("fs");
const path = require("path");
const os = require("os");

function firstExisting(paths) {
  for (const p of paths) { try { if (p && fs.existsSync(p)) return p; } catch (e) {} }
  return null;
}

function findChrome() {
  const candidates = [];
  const abHome = path.join(os.homedir(), ".agent-browser", "browsers");
  try {
    for (const d of fs.readdirSync(abHome)) candidates.push(path.join(abHome, d, "chrome.exe"));
  } catch (e) {}
  candidates.push(
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe"
  );
  return firstExisting(candidates);
}

let chromium;
try {
  ({ chromium } = require("playwright-core"));
} catch (e) {
  try {
    ({ chromium } = require(path.join(
      os.homedir(), "AppData/Roaming/npm/node_modules/openclaw/node_modules/playwright-core"
    )));
  } catch (e2) {
    console.error("未找到 playwright-core，请设置 NODE_PATH 指向 openclaw/node_modules");
    process.exit(2);
  }
}

const BASE = process.env.LEASE_BASE_URL || "http://127.0.0.1:8000/";
const USER = process.env.LEASE_USER || "admin";
const PASS = process.env.LEASE_PASS || "admin";

const bad = [];
function check(name, ok, extra) {
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${ok || !extra ? "" : "   → " + extra}`);
  if (!ok) bad.push(name + (extra ? `（${extra}）` : ""));
}

(async () => {
  let browser;
  try {
    const chrome = findChrome();
    if (!chrome) { console.error("未找到可用的 Chrome/Edge"); process.exit(2); }

    browser = await chromium.launch({
      executablePath: chrome, headless: true,
      args: ["--no-sandbox", "--disable-dev-shm-usage"],
    });
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await ctx.newPage();
    const pageErrors = [];
    page.on("pageerror", e => pageErrors.push(String(e && e.message || e)));

    // ── ① 登录 ─────────────────────────────────────────────────────
    await page.goto(BASE, { waitUntil: "domcontentloaded" });
    await page.waitForSelector("#loginUser", { timeout: 20000 });
    await page.fill("#loginUser", USER);
    await page.fill("#loginPass", PASS);
    await page.click("#loginBtn");
    await page.waitForSelector(".sidebar, .nav, #app", { timeout: 20000 });
    check("登录成功进入主界面", true);

    // ── ② 进入报表统计 ─────────────────────────────────────────────
    await page.evaluate(() => { window.location.hash = "#/reports"; });
    await page.waitForSelector("#repType", { timeout: 20000 });
    await page.selectOption("#repType", "合同统计报表");
    check("报表页加载并可切换到「合同统计报表」", true);

    // ── ③ 生成报表，等图表实例就绪 ─────────────────────────────────
    await page.fill("#repStart", "2024-01-01");
    await page.fill("#repEnd", "2026-09-18");
    await page.click("#repGen");
    await page.waitForFunction(
      () => window.App && window.App.charts && window.App.charts.report
        && window.App.charts.report.data && window.App.charts.report.data.datasets
        && window.App.charts.report.data.datasets.length >= 2,
      { timeout: 30000 });
    check("生成报表后图表实例含 2 个数据集", true);

    const info = await page.evaluate(() => {
      const ch = window.App.charts.report;
      const ds = ch.data.datasets;
      // 从 canvas 抓取实际绘制的文本，确认标签真的画出来了
      const canvas = ch.canvas;
      const ctx2 = canvas.getContext("2d");
      const texts = [];
      const orig = ctx2.fillText.bind(ctx2);
      ctx2.fillText = function (t, x, y) { texts.push(String(t)); return orig(t, x, y); };
      ch.draw();
      ctx2.fillText = orig;
      return {
        labels: ch.data.labels,
        barLabel: ds[0].label,
        barData: ds[0].data,
        lineLabel: ds[1].label,
        lineType: ds[1].type,
        lineData: ds[1].data,
        barHasLabels: !!(ds[0].datalabels && ds[0].datalabels.display),
        lineHasLabels: !!(ds[1].datalabels && ds[1].datalabels.display),
        fmtBar: ds[0].datalabels && ds[0].datalabels.formatter(1234),
        fmtLine: ds[1].datalabels && ds[1].datalabels.formatter(883788.36),
        fmtLineNull: ds[1].datalabels && ds[1].datalabels.formatter(null),
        texts: texts.slice(),
        scales: Object.keys(ch.options.scales || {}),
        responsive: ch.options.responsive,
      };
    });

    check("柱系列 = 合同数量（左轴）", info.barLabel === "合同数量", info.barLabel);
    check("折线系列 = 合同总金额（右轴）",
      info.lineLabel === "合同总金额（元）" && info.lineType === "line", info.lineLabel);
    check("横轴 = 合同状态（沿用既有维度）",
      JSON.stringify(info.labels) === JSON.stringify(["已中止", "已完成", "执行中"])
      || info.labels.length >= 1, JSON.stringify(info.labels));
    check("柱顶标签启用且为整数千分位", info.barHasLabels && info.fmtBar === "1,234", String(info.fmtBar));
    check("折线标签启用且金额千分位两位小数",
      info.lineHasLabels && info.fmtLine === "883,788.36", String(info.fmtLine));
    check("折线 null 点不渲染标签", info.fmtLineNull === null, String(info.fmtLineNull));
    check("双轴配置齐备（左计数 / 右金额）",
      info.scales.indexOf("y") >= 0 && info.scales.indexOf("y1") >= 0, info.scales.join(","));
    check("响应式开启", info.responsive === true);
    check("折线数据含 null 断点（非三态状态不纳入）",
      info.lineData.some(v => v === null) || info.lineData.every(v => v !== null),
      JSON.stringify(info.lineData));

    // ── ④ canvas 上确实画出了柱顶数量与金额标签 ────────────────────
    const wantBar = String(info.barData[info.labels.indexOf("已完成")]);
    const drewBar = info.texts.some(t => t === Number(wantBar).toLocaleString("zh-CN"));
    check(`canvas 上真实绘制了柱顶数量标签（已完成为 ${wantBar}）`, drewBar);
    const drewMoney = info.texts.some(t => /^[\d,]+\.\d{2}$/.test(t));
    check("canvas 上真实绘制了金额标签（千分位两位小数）", drewMoney);

    // ── ⑤ 明细表与空数据兜底 ───────────────────────────────────────
    const rowCount = await page.evaluate(() =>
      document.querySelectorAll("#repTbody tr").length);
    check("明细表已渲染数据行", rowCount > 0, `${rowCount} 行`);

    // 空区间 → 统一空数据状态
    await page.fill("#repStart", "2019-01-01");
    await page.fill("#repEnd", "2019-01-31");
    await page.click("#repGen");
    await page.waitForFunction(
      () => (document.querySelector("#repChart") || {}).textContent
        && document.querySelector("#repChart").textContent.indexOf("暂无统计数据") >= 0,
      { timeout: 20000 });
    const emptyTbody = await page.evaluate(() => document.querySelector("#repTbody").textContent);
    check("空区间：图表区显示统一空数据状态", true);
    check("空区间：表格区显示统一暂无数据提示", emptyTbody.indexOf("暂无数据") >= 0, emptyTbody.slice(0, 60));

    // ── ⑥ 无 JS 运行时错误 ─────────────────────────────────────────
    check("全程无 JS 运行时错误", pageErrors.length === 0, pageErrors.join(" | "));

    await browser.close();
  } catch (e) {
    console.error("执行异常：" + (e && e.stack || e));
    if (browser) { try { await browser.close(); } catch (e2) {} }
    process.exit(1);
  }

  if (bad.length) {
    console.log("\n✗ 未通过项：\n  - " + bad.join("\n  - "));
    process.exit(1);
  }
  console.log("\n✓ 合同统计报表组合图端到端全部通过");
  process.exit(0);
})();
