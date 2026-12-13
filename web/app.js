/* 智慧电商调度面板：原生 ES Module + SSE，无构建步骤。 */

/**
 * 后端 API 根路径：三级回退，支持前端与后端解耦部署
 *   1. window.__APP_CONFIG__.apiBase（web/js/config.js，运行时可改）
 *   2. <meta name="api-base" content="...">
 *   3. 默认同源 /api/v1
 */
function resolveApiBase() {
  const fromConfig =
    typeof window !== "undefined" && window.__APP_CONFIG__
      ? String(window.__APP_CONFIG__.apiBase || "").trim()
      : "";
  if (fromConfig) return fromConfig;
  if (typeof document !== "undefined") {
    const meta = document.querySelector('meta[name="api-base"]');
    const fromMeta = meta ? String(meta.getAttribute("content") || "").trim() : "";
    if (fromMeta) return fromMeta;
  }
  return "/api/v1";
}

const API = resolveApiBase();

const state = {
  source: null,
  runId: "",
  nodes: new Map(),
  routes: [],
  pendingAction: null,
  colors: ["#5b8cff", "#3fbf7f", "#e5a23c", "#e05c5c", "#a874ff", "#22b8cf", "#f2789f", "#c9d13b"],
};

const el = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const response = await fetch(`${API}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(detail || `HTTP ${response.status}`);
  }
  return response.json();
}

/* ---------- 初始化 ---------- */

async function init() {
  try {
    const health = await api("/health");
    el("badge").textContent = health.llm === "mock" ? "演示模式（无 LLM Key）" : "已接入真实模型";
    el("badge").className = health.llm === "mock" ? "badge off" : "badge on";
  } catch (error) {
    el("badge").textContent = "后端不可用";
    el("badge").className = "badge off";
  }

  try {
    const scenarios = await api("/scenarios");
    const select = el("scenario");
    select.innerHTML = "";
    for (const item of scenarios) {
      const option = document.createElement("option");
      option.value = item.id;
      option.textContent = `${item.id} ${item.name}（${item.kind === "normal" ? "正常" : "异常"}，${item.order_count} 单 / ${item.courier_count} 位）`;
      select.appendChild(option);
    }
    const anomaly = scenarios.find((item) => item.anomaly);
    if (anomaly) {
      select.value = anomaly.id;
      el("anomaly").value = anomaly.anomaly.type;
      el("target").value = anomaly.anomaly.target || "";
    }
  } catch (error) {
    el("hint").textContent = `场景加载失败：${error.message}`;
  }

  loadCases();
  el("caseSearch").addEventListener("click", searchCases);
  el("caseQuery").addEventListener("keydown", (event) => {
    if (event.key === "Enter") searchCases();
  });
  el("start").addEventListener("click", startRun);
  el("reset").addEventListener("click", clearTimeline);
  el("eval").addEventListener("click", runEval);
  el("approve").addEventListener("click", () => decide("approve"));
  el("reject").addEventListener("click", () => decide("reject"));
}

/* ---------- 运行 ---------- */

async function startRun() {
  const payload = {
    scenario_id: el("scenario").value || "default",
    harness_enabled: el("harness").checked,
  };
  const anomalyType = el("anomaly").value;
  if (anomalyType) {
    payload.anomaly = { type: anomalyType, target: el("target").value.trim(), params: {} };
  }
  el("start").disabled = true;
  el("hint").textContent = "正在创建调度运行…";
  try {
    const result = await api("/dispatch/runs", { method: "POST", body: JSON.stringify(payload) });
    state.runId = result.run_id;
    el("hint").textContent = `run_id = ${result.run_id}（${result.scenario_id}）`;
    clearTimeline();
    subscribe(result.run_id);
  } catch (error) {
    el("hint").textContent = `创建失败：${error.message}`;
    el("start").disabled = false;
  }
}

function subscribe(runId) {
  if (state.source) {
    state.source.close();
  }
  const source = new EventSource(`${API}/dispatch/runs/${runId}/events`);
  state.source = source;
  source.onmessage = (message) => {
    let event;
    try {
      event = JSON.parse(message.data);
    } catch {
      return;
    }
    handleEvent(event);
  };
  source.onerror = () => {
    el("hint").textContent = "轨迹连接中断，浏览器将自动重连…";
  };
}

function handleEvent(event) {
  switch (event.type) {
    case "run_started":
      state.nodes = new Map((event.nodes || []).map((node) => [node.id, node]));
      state.routes = [];
      drawMap();
      el("mapHint").textContent = `已揽收订单 ${event.order_count} 条、配送员 ${event.courier_count} 位，等待路径规划…`;
      break;
    case "trace":
      addStep(event);
      break;
    case "routes":
      state.routes = event.routes || [];
      drawMap();
      break;
    case "replan":
      addEvent(`🔁 动态重规划：${event.reason || ""}`, true);
      break;
    case "awaiting_human":
      showApproval(event);
      break;
    case "human_decision":
      addEvent(
        `🧑 人工决策：${event.decision === "approve" ? "批准" : "驳回"}（${event.approved_by || "-"}）`,
        event.decision === "approve",
      );
      hideApproval();
      break;
    case "done":
      addEvent(
        `✅ 运行结束：${event.status}，${event.steps} 步，重规划 ${event.replans} 次，耗时 ${event.duration_ms}ms`,
        event.status === "done",
      );
      el("start").disabled = false;
      showResult(event);
      break;
    case "error":
      addEvent(`❌ 错误：${event.message}`, false);
      el("start").disabled = false;
      break;
    default:
      break;
  }
}

/* ---------- 轨迹时间线 ---------- */

function clearTimeline() {
  el("timeline").innerHTML = '<p class="muted">尚未开始。</p>';
  el("report").textContent = "尚未生成。";
  el("messages").innerHTML = '<p class="muted">暂无。</p>';
  el("metrics").textContent = "—";
  state.routes = [];
  drawMap();
}

function addStep(step) {
  const box = el("timeline");
  if (box.querySelector(".muted")) {
    box.innerHTML = "";
  }
  const item = document.createElement("div");
  item.className = "step";
  const guard = step.guardrail || {};
  const chips = [];
  const calls = step.tool_calls || [];
  const shown = calls.slice(0, 4);
  for (const call of shown) {
    chips.push(`<span class="chip ${call.ok ? "" : "bad"}">${call.name}</span>`);
  }
  if (calls.length > shown.length) {
    chips.push(`<span class="chip">…共 ${calls.length} 次</span>`);
  }
  if (guard.ok === false) {
    chips.push(`<span class="chip bad">守卫拦截 ${(guard.violations || []).length}</span>`);
  }
  item.innerHTML = `
    <div class="head">
      <span class="no">#${step.step_no}</span>
      <span class="agent">${step.agent}</span>
      <span class="action">${step.action}</span>
      <span class="latency">${step.latency_ms || 0}ms</span>
    </div>
    <div class="body">${escapeHtml(step.output_summary || "")}</div>
    ${chips.length ? `<div class="tools">${chips.join("")}</div>` : ""}
  `;
  box.appendChild(item);
  box.scrollTop = box.scrollHeight;
}

function addEvent(text, ok) {
  const box = el("timeline");
  if (box.querySelector(".muted")) {
    box.innerHTML = "";
  }
  const item = document.createElement("div");
  item.className = ok ? "event ok" : "event";
  item.textContent = text;
  box.appendChild(item);
  box.scrollTop = box.scrollHeight;
}

/* ---------- 人工审批 ---------- */

function showApproval(event) {
  state.pendingAction = event;
  const body = el("approvalBody");
  body.innerHTML = `
    <div><strong>${escapeHtml(event.action_type || "")}</strong></div>
    <div class="muted">${escapeHtml(event.rationale || "")}</div>
    <div class="muted">参数：${escapeHtml(JSON.stringify(event.params || {}))}</div>
  `;
  el("approval").classList.add("show");
}

function hideApproval() {
  el("approval").classList.remove("show");
  state.pendingAction = null;
}

async function decide(decision) {
  if (!state.pendingAction) {
    return;
  }
  const action = state.pendingAction;
  try {
    await api(`/human/${decision}`, {
      method: "POST",
      body: JSON.stringify({
        run_id: state.runId,
        action_id: action.action_id,
        approved_by: "履约调度主管",
        reason: decision === "reject" ? "运力不足，需要人工重新安排" : "",
      }),
    });
  } catch (error) {
    addEvent(`审批失败：${error.message}`, false);
  }
}

/* ---------- 结果展示 ---------- */

async function showResult(event) {
  try {
    const detail = await api(`/dispatch/runs/${state.runId}`);
    const report = detail.report || {};
    el("report").textContent = report.summary || "（无报告）";
    const messages = report.customer_messages || [];
    el("messages").innerHTML = messages.length
      ? messages.map((item) => `<div class="msg">${escapeHtml(item)}</div>`).join("")
      : '<p class="muted">暂无。</p>';
    const overview = report.overview || {};
    el("metrics").textContent = [
      `状态：${detail.status}（${detail.state}）`,
      `Agent 步数：${detail.steps}`,
      `重规划：${detail.replans}`,
      `订单：${overview.assigned_count ?? "-"} / ${overview.order_count ?? "-"} 条`,
      `配送员：${overview.courier_count ?? "-"} 位`,
      `里程：${overview.total_distance_km ?? "-"} 公里`,
      `成本：${overview.total_cost ?? "-"} 元`,
      `异常：${overview.anomaly_count ?? "-"} 条`,
      `动作：${overview.action_count ?? "-"} 条（批准 ${overview.approved_count ?? 0}）`,
    ].join("\n");
  } catch (error) {
    el("metrics").textContent = `结果读取失败：${error.message}`;
  }
}

async function runEval() {
  el("hint").textContent = "评测运行中（约 1~2 秒）…";
  try {
    const result = await api("/eval/run", { method: "POST", body: JSON.stringify({ write_report: true }) });
    const lines = [];
    for (const [chain, metrics] of Object.entries(result.chains)) {
      lines.push(`【${chain}】`);
      lines.push(`  成功率 ${metrics.success_rate}  接地 ${metrics.grounding}  合规 ${metrics.compliance}`);
      lines.push(`  平均步数 ${metrics.avg_steps}  重规划 ${metrics.replan_rate}  审批拦截 ${metrics.approval_rate}`);
    }
    lines.push(`报告：${result.report_path}`);
    el("metrics").textContent = lines.join("\n");
    el("hint").textContent = "评测完成。";
  } catch (error) {
    el("hint").textContent = `评测失败：${error.message}`;
  }
}

/* ---------- 历史案例库 ---------- */

async function loadCases() {
  try {
    const info = await api("/cases/backend");
    el("caseBackend").textContent =
      `${info.backend === "pgvector" ? "pgvector" : "本地向量"} · ${info.case_count} 条`;
    const list = await api("/cases?limit=6");
    renderCases(list, false);
  } catch (error) {
    el("caseList").innerHTML = `<p class="muted">案例库加载失败：${escapeHtml(error.message)}</p>`;
  }
}

async function searchCases() {
  const query = el("caseQuery").value.trim();
  el("caseList").innerHTML = '<p class="muted">检索中…</p>';
  try {
    const results = await api("/cases/search", {
      method: "POST",
      body: JSON.stringify({ query, limit: 5 }),
    });
    renderCases(results, true);
  } catch (error) {
    el("caseList").innerHTML = `<p class="muted">检索失败：${escapeHtml(error.message)}</p>`;
  }
}

function renderCases(items, scored) {
  if (!items || !items.length) {
    el("caseList").innerHTML = '<p class="muted">没有相似案例。</p>';
    return;
  }
  el("caseList").innerHTML = items
    .map(
      (item) => `<div class="case">
        <div class="t">${escapeHtml(item.title)}${
          scored ? `<span class="score">　相似度 ${Number(item.score || 0).toFixed(3)}</span>` : ""
        }</div>
        <div class="m">${escapeHtml(item.anomaly_type)} · ${escapeHtml(item.action || "-")}${
          item.occurred_at ? " · " + escapeHtml(item.occurred_at) : ""
        }</div>
        <div class="m">${escapeHtml(item.summary || "")}</div>
      </div>`,
    )
    .join("");
}

/* ---------- SVG 路线图 ---------- */

function drawMap() {
  const svg = el("map");
  svg.innerHTML = "";
  const NS = "http://www.w3.org/2000/svg";
  const make = (tag, attrs) => {
    const node = document.createElementNS(NS, tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      node.setAttribute(key, String(value));
    }
    return node;
  };

  if (!state.nodes.size) {
    return;
  }
  // 网络节点（坐标在 [0,100]，直接映射到 viewBox）
  for (const node of state.nodes.values()) {
    svg.appendChild(
      make("circle", {
        cx: node.x,
        cy: node.y,
        r: 1.5,
        fill: node.type === "warehouse" ? "#3a4356" : "#232935",
        stroke: "#4a5568",
        "stroke-width": 0.3,
      }),
    );
    const label = make("text", {
      x: node.x,
      y: node.y - 2.6,
      fill: "#6b7688",
      "font-size": 2.4,
      "text-anchor": "middle",
    });
    label.textContent = node.name;
    svg.appendChild(label);
  }

  // 配送路线
  state.routes.forEach((route, index) => {
    const color = state.colors[index % state.colors.length];
    const points = [route.start_node, ...(route.ordered_nodes || [])]
      .filter((id) => state.nodes.has(id))
      .map((id) => state.nodes.get(id));
    if (points.length < 2) {
      return;
    }
    const d = points.map((point, i) => `${i === 0 ? "M" : "L"}${point.x} ${point.y}`).join(" ");
    svg.appendChild(
      make("path", {
        d,
        fill: "none",
        stroke: color,
        "stroke-width": 0.9,
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
        opacity: 0.9,
      }),
    );
    const last = points[points.length - 1];
    svg.appendChild(make("circle", { cx: last.x, cy: last.y, r: 1.8, fill: color }));
    const tag = make("text", {
      x: last.x + 2.2,
      y: last.y + 1,
      fill: color,
      "font-size": 3,
    });
    tag.textContent = route.courier_id;
    svg.appendChild(tag);
  });

  const legend = el("legend");
  legend.innerHTML = state.routes
    .map((route, index) => {
      const color = state.colors[index % state.colors.length];
      return `<span><i style="background:${color}"></i>${escapeHtml(route.courier_id)}（${route.total_distance || 0} km）</span>`;
    })
    .join("");
  el("mapHint").textContent = state.routes.length
    ? `共 ${state.routes.length} 条路线（站点间直线示意），节点圆点为发货仓/收货点。`
    : "运行开始后，这里会按比例绘制网络节点与各配送路线。";
}

function escapeHtml(text) {
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

init();
