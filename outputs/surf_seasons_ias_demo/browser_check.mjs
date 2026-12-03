import { homedir } from "node:os";
import { pathToFileURL } from "node:url";
import { spawn } from "node:child_process";
import { copyFile, mkdtemp, readFile } from "node:fs/promises";
import { strict as assert } from "node:assert";
import path from "node:path";
import { setTimeout as wait } from "node:timers/promises";
import { once } from "node:events";

const bundled = path.join(homedir(), ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs");
const { chromium } = await import(pathToFileURL(process.env.SURF_PLAYWRIGHT_MODULE || bundled));
const root = process.cwd();
const scratch = await mkdtemp("/private/tmp/nis-streamlit-browser-");
const host = "127.0.0.1";
const origin = "http://" + host + ":18501";
const db = path.join(scratch, "demo.sqlite3");
const evidence = path.join(root,"outputs/surf_seasons_ias_demo");
const python = path.join(root, "outputs/surf_seasons_ias/.venv/bin/python");
const app = path.join(root, "outputs/surf_seasons_ias/app.py");
const server = spawn(python, ["-m", "streamlit", "run", app, "--server.address", host,
  "--server.port", "18501", "--server.headless", "true", "--browser.gatherUsageStats", "false",
  "--server.fileWatcherType", "none"], {
  env: {...process.env, SURF_IAS_DB: db, PYTHONDONTWRITEBYTECODE: "1"},
  stdio: ["ignore", "pipe", "pipe"],
});
let logs = "";
server.stdout.on("data", chunk => logs += chunk.toString());
server.stderr.on("data", chunk => logs += chunk.toString());
let browser;
try {
  for (let i = 0; i < 60; i++) {
    if (server.exitCode !== null) throw Error("Streamlit exited: " + logs.slice(-1600));
    if ((await fetch(origin + "/_stcore/health").then(response => response.ok).catch(() => false))) break;
    if (i === 59) throw Error("Streamlit health timed out: " + logs.slice(-1600));
    await wait(250);
  }
  browser = await chromium.launch({
    executablePath: process.env.SURF_CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    headless: true,
    args: ["--disable-background-networking", "--no-first-run"],
  });
  const context = await browser.newContext({acceptDownloads:true, viewport:{width:1440,height:1000}});
  await context.route("**/*", route => {
    const url = new URL(route.request().url());
    return url.origin === origin ? route.continue() : route.abort();
  });
  const page = await context.newPage();
  const failures = [];
  page.on("pageerror", err => failures.push(err.message));
  await page.goto(origin, {waitUntil:"domcontentloaded", timeout:20000});
  await page.getByRole("button",{name:"Загрузить проверенный выпуск D+2"}).click({timeout:20000});
  await page.getByRole("heading",{name:"Движение товаров"}).waitFor({timeout:20000});
  await page.getByText("Прогноз и закрытые продажи",{exact:true}).waitFor();
  await page.screenshot({path:path.join(scratch,"history.png")});
  await page.getByText("Прогноз",{exact:true}).click();
  await page.getByRole("heading",{name:"Прогноз продаж"}).waitFor();
  await page.getByText("2,83 шт.",{exact:true}).waitFor();
  await page.screenshot({path:path.join(scratch,"forecast.png")});
  await page.getByText("Заказ",{exact:true}).click();
  await page.getByRole("heading",{name:"Заказ на поставку"}).waitFor();
  await page.getByText("4 шт.",{exact:true}).waitFor();
  await page.getByRole("spinbutton",{name:"Итоговый заказ, шт."}).fill("3");
  await page.getByRole("textbox",{name:"Причина корректировки"}).fill("Проверка браузера");
  await page.getByRole("button",{name:"Сохранить решение"}).click();
  const decision = page.getByTestId("stMetric").filter({hasText:"Решение управляющего"});
  await decision.getByText("3 шт.",{exact:true}).waitFor();
  const downloadPromise = page.waitForEvent("download",{timeout:15000});
  await page.getByRole("button",{name:"Скачать заказ CSV"}).click();
  const download = await downloadPromise;
  assert.equal(download.suggestedFilename(),"surf-order-2025-01-01.csv");
  const csv = await readFile(await download.path(), "utf8");
  assert.match(csv,/SURF_004,[^,\r\n]*,3,2025-01-01T11:00:00\+03:00/);
  assert.match(csv,/Проверка браузера/);
  assert.equal(csv.trim().split(/\r?\n/).length,2);
  await page.reload({waitUntil:"domcontentloaded"});
  await page.getByText("Заказ",{exact:true}).click();
  await decision.getByText("3 шт.",{exact:true}).waitFor();
  await page.screenshot({path:path.join(scratch,"order.png")});
  await page.getByText("Учебный пример · нет снимка остатка",{exact:true}).click();
  await page.getByText("Нет снимка пригодного остатка",{exact:true}).waitFor();
  const recommendation = page.getByTestId("stMetric").filter({hasText:"Рекомендуется"});
  await recommendation.getByText("—",{exact:true}).waitFor();
  assert.equal(await page.getByRole("button",{name:"Сохранить решение"}).count(),0);
  assert.equal(await page.getByRole("button",{name:"Скачать заказ CSV"}).count(),0);
  await page.screenshot({path:path.join(scratch,"missing_stock.png")});
  const dbCheck = spawn(python, ["-c", "import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); assert db.execute('SELECT sku_id, manager_order_qty FROM decisions').fetchall()==[('SURF_004', 3)]", db]);
  const [dbCode] = await once(dbCheck, "exit");
  assert.equal(dbCode, 0);
  assert.deepEqual(failures, []);
  const result = {tested:true, framework:"Chrome / Playwright", server_health:true,
    pages:["history","forecast","order"], persisted_after_reload:true,
    downloaded_filename:download.suggestedFilename(), sku_id:"SURF_004",
    recommendation:4, decision:3, export_rows:1, database:"temporary",
    missing_stock:{tested:true,recommendation:null,save_available:false,export_available:false}};
  for (const name of ["history", "forecast", "order", "missing_stock"]) {
    await copyFile(path.join(scratch, name + ".png"), path.join(evidence, name + ".png"));
  }
  console.log(JSON.stringify(result));
} catch (error) {
  console.error(error.message, logs.slice(-1400));
  process.exitCode = 1;
} finally {
  if (browser) await browser.close();
  if (server.exitCode === null) {
    server.kill();
    await Promise.race([once(server,"exit"),wait(2500)]);
  }
}

