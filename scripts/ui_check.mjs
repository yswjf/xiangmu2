// 用 CDP 真实驱动 Edge headless，实测调度面板：SSE 轨迹时间线 / SVG 路线图 / 人工审批闭环。
import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const EDGE = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const PORT = 9224;
const BASE = process.env.BASE_URL || "http://127.0.0.1:8000/";
const ROOT = process.cwd();
const OUT = join(ROOT, "docs", "screenshots");
mkdirSync(OUT, { recursive: true });

const profile = mkdtempSync(join(tmpdir(), "edge-prof-ecom-"));
const edge = spawn(EDGE, [
  "--headless=new",
  `--remote-debugging-port=${PORT}`,
  `--user-data-dir=${profile}`,
  "--no-first-run",
  "--no-default-browser-check",
  "--disable-gpu",
  "--window-size=1600,1000",
  "about:blank",
], { stdio: "ignore" });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const problems = [];
const notes = [];

async function findPage() {
  for (let i = 0; i < 60; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${PORT}/json/list`);
      const list = await res.json();
      const page = list.find((t) => t.type === "page");
      if (page) return page;
    } catch {}
    await sleep(250);
  }
  throw new Error("Edge 调试端口没起来");
}

const page = await findPage();
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((r) => ws.addEventListener("open", r, { once: true }));

let seq = 0;
const pending = new Map();
ws.addEventListener("message", (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) {
    pending.get(msg.id)(msg);
    pending.delete(msg.id);
    return;
  }
  if (msg.method === "Runtime.exceptionThrown") {
    problems.push("未捕获异常: " + (msg.params?.exceptionDetails?.exception?.description || "").split("\n")[0]);
  }
  if (msg.method === "Runtime.consoleAPICalled" && msg.params?.type === "error") {
    problems.push("console.error: " + (msg.params.args || []).map((a) => a.value || a.description || "").join(" ").slice(0, 200));
  }
  if (msg.method === "Log.entryAdded" && msg.params?.entry?.level === "error") {
    problems.push("日志错误: " + String(msg.params.entry.text || "").slice(0, 120));
  }
});
function send(method, params = {}) {
  const id = ++seq;
  return new Promise((resolve) => {
    pending.set(id, resolve);
    ws.send(JSON.stringify({ id, method, params }));
  });
}
async function evaluate(expression) {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (r.result?.exceptionDetails) {
    problems.push("执行异常: " + JSON.stringify(r.result.exceptionDetails).slice(0, 200));
    return null;
  }
  return r.result?.result?.value;
}
async function shot(name) {
  const r = await send("Page.captureScreenshot", { format: "png" });
  if (r.result?.data) {
    writeFileSync(join(OUT, name), Buffer.from(r.result.data, "base64"));
    notes.push(`截图: ${name}`);
  }
}

await send("Runtime.enable");
await send("Log.enable");
await send("Page.enable");

// ---------- 打开面板 ----------
await send("Page.navigate", { url: BASE });
await sleep(2000);
const loaded = await evaluate(`!!document.querySelector('#start') && document.querySelectorAll('#scenario option').length > 0`);
notes.push(`面板加载: ${loaded ? "成功" : "失败"}（场景下拉 ${await evaluate(`document.querySelectorAll('#scenario option').length`)} 项）`);
if (!loaded) problems.push("调度面板未正常加载");

// ---------- 选择异常场景并启动 ----------
await evaluate(`(() => {
  const sel = document.querySelector('#scenario');
  sel.value = 'S07';
  const anomaly = document.querySelector('#anomaly');
  anomaly.value = 'vehicle_breakdown';
  document.querySelector('#target').value = 'C02';
  document.querySelector('#start').click();
  return true;
})()`);
await sleep(3500);

const timeline = await evaluate(`(() => ({
  steps: document.querySelectorAll('#timeline .step').length,
  events: document.querySelectorAll('#timeline .event').length,
  agents: [...document.querySelectorAll('#timeline .agent')].map(n => n.textContent),
}))()`);
notes.push(`轨迹时间线: ${timeline.steps} 个步骤 / ${timeline.events} 条事件`);
notes.push(`参与 Agent: ${(timeline.agents || []).join(", ")}`);
if (!timeline.steps || timeline.steps < 5) problems.push("轨迹时间线步骤过少，SSE 可能没有推送");

const mapInfo = await evaluate(`(() => ({
  nodes: document.querySelectorAll('#map circle').length,
  paths: document.querySelectorAll('#map path').length,
  legend: document.querySelectorAll('#legend span').length,
}))()`);
notes.push(`SVG 地图: ${mapInfo.nodes} 个节点 / ${mapInfo.paths} 条路线 / ${mapInfo.legend} 条图例`);
if (!mapInfo.paths) problems.push("SVG 路线图没有画出任何路线");
await shot("dispatch-timeline.png");

// ---------- 人工审批 ----------
const approvalShown = await evaluate(`document.querySelector('#approval').classList.contains('show')`);
notes.push(`审批面板: ${approvalShown ? "已弹出" : "未弹出"}`);
await shot("dispatch-approval.png");
if (approvalShown) {
  // 可能连续出现多个待审批动作，逐个批准直到运行结束
  for (let i = 0; i < 6; i++) {
    const stillWaiting = await evaluate(`document.querySelector('#approval').classList.contains('show')`);
    if (!stillWaiting) break;
    await evaluate(`document.querySelector('#approve').click(); true`);
    await sleep(2500);
  }
  await sleep(1500);
  const after = await evaluate(`(() => ({
    steps: document.querySelectorAll('#timeline .step').length,
    replan: [...document.querySelectorAll('#timeline .event')].map(n => n.textContent).join(' | '),
    report: (document.querySelector('#report').textContent || '').slice(0, 80),
  }))()`);
  notes.push(`批准后: ${after.steps} 步，报告片段「${after.report}」`);
  if (!after.report || after.report === "尚未生成。") problems.push("批准后没有生成复盘报告");
  await shot("dispatch-approved.png");
}

// ---------- 汇总 ----------
console.log("\n=== 实测记录 ===");
notes.forEach((n) => console.log(" - " + n));
console.log(problems.length ? "\n=== 发现问题 ===" : "\n=== 未发现运行时问题 ===");
problems.forEach((p) => console.log(" ! " + p));

edge.kill();
process.exit(problems.length ? 1 : 0);
