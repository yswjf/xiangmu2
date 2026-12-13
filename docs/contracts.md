# 模块与接口契约

> 面向维护者与二次开发者。约定"什么可以依赖、什么不能依赖"，避免改动时踩坑。
> 代码路径一律相对 `backend/`。

---

## 0. 公共约定

| 项 | 约定 |
| --- | --- |
| API 基址 | `/api/v1`（`API_PREFIX` 可改） |
| 鉴权 | **无**。本项目是单机演示系统，未接入登录；若公网暴露需自行补 JWT（姊妹项目 mfg-qc-rag 已有实现可参考） |
| 错误 | FastAPI 默认 `{"detail": "..."}`；工具错误不进 HTTP，是结构化字典 `{"ok": false, "error": "..."}` |
| 编码 | 全部 UTF-8；Windows 下 curl 传中文请求体要用 `--data-binary @file`（命令行默认 GBK 会导致 422） |
| 时间 | 时刻统一用"小时小数"（8.5 = 08:30），文本展示用 `HH:MM` |
| 距离 | 单位 km，路由图边权即里程 |
| 随机性 | 数据生成固定种子 42；求解确定性；评测可复现（耗时除外） |
| 事件类型 | SSE 每帧形如 `id: <seq>\ndata: {json}\n\n`，语义类型在 JSON 的 `type` 字段 |

---

## 1. `app/harness/blackboard.py`

### 1.1 对外接口

```python
class Blackboard:
    def __init__(self, owners: dict[str, tuple[str, ...] | str] | None = None) -> None
    def read(self, key: str, default: Any = None) -> Any
    def write(self, key: str, value: Any, writer: str, expected_version: int | None = None) -> int
    def has(self, key: str) -> bool
    def version(self, key: str) -> int
    def keys(self) -> list[str]
    def snapshot(self) -> dict[str, dict]
    def restore(self, snapshot: dict[str, dict]) -> None
    def numbers(self) -> list[float]
    def identifiers(self) -> list[str]
```

### 1.2 不变量（改动时必须保持）

1. `write` 的 `writer` 必须等于 `KEY_OWNERS[key]` 中的一个，否则抛 `WritePermissionError`；
2. `expected_version` 不匹配 → 抛 `BlackboardConflict`；
3. `version` 只增不减；
4. `numbers()` 递归收集**全部**数值叶子，并且**包括嵌套集合的长度**——长度是报告里"共 N 单"这类数字的接地来源；
5. `identifiers()` 收集所有 ID 形态字符串，供接地校验在抽数字前剔除。

### 1.3 禁止事项

- 不要在 Agent 之间直接传对象，一切经黑板；
- 不要在 `write` 之外修改 `Entry.value`（会绕过版本与守卫）。

---

## 2. `app/harness/tool_registry.py`

### 2.1 对外接口

```python
@dataclass(frozen=True)
class ToolSpec:
    name: str; description: str; params_model: type[BaseModel]; fn: Callable

class ToolResult:
    ok: bool; value: Any = None; error: str = ""; elapsed_ms: int = 0

class ToolRegistry:
    def register(self, spec: ToolSpec) -> None
    def get(self, name: str) -> ToolSpec | None
    def names(self) -> list[str]
    def describe(self) -> list[dict[str, str]]
    def call(self, name, params, recorder=None) -> ToolResult

def tool(name: str, description: str, params_model: type[BaseModel]) -> Callable
```

### 2.2 契约

- **工具名即白名单**：未注册的名字 → `ToolResult(ok=False)`，不抛异常、不进大模型；
- **参数强校验**：`params_model.model_validate` 失败 → 结构化错误，**不调用函数**；
- **函数异常不冒泡**：捕获后返回 `ok=False` + 错误信息，编排不中断；
- **每次调用都被记录**：`recorder` 回调收到 `ToolCall`，写入轨迹。

### 2.3 新增工具的步骤

1. 在 `app/schemas/tools.py` 定义参数模型（带 `Field` 约束）；
2. 在 `app/tools/<模块>.py` 用 `@tool(name=..., description=..., params_model=...)` 实现；
3. 在 `app/tools/__init__.py` 导入该模块（否则不注册）；
4. 补单测（工具层单测在 `tests/test_tools.py`）。

> 注意：`app/tools/` 里**不允许**出现任何模型调用。

---

## 3. `app/harness/guardrails.py`

```python
@dataclass
class GuardrailResult:
    ok: bool; violations: list[str]; checked: list[str]
    def to_dict(self) -> dict

class Guardrails:
    def check_capacity(self, assignments, couriers) -> GuardrailResult
    def check_window(self, routes) -> GuardrailResult
    def check_orders(self, orders) -> GuardrailResult
    def check_anomalies(self, anomalies) -> GuardrailResult
    def check_action_permission(self, actions) -> GuardrailResult
    def check_grounding(self, text, blackboard) -> GuardrailResult
    def check_identifiers(self, text, blackboard) -> GuardrailResult
    def validate(self, agent: str, payload: dict, blackboard) -> GuardrailResult
```

### 3.1 契约

- `validate` 按 agent 名分派校验规则：订单解析→订单完整性，分派→载重，路由→时间窗，异常识别→类型合法性，处置→动作权限，其余（解释/报告/话术）→数值接地 + 标识符；
- 校验失败**不修改**任何状态，只返回 violations，由 Supervisor 决定打回或降级；
- 阈值来自 `config.py`（载重缓冲、时间窗缓冲），不要在守卫里硬编码。

### 3.2 高风险动作集合

`HUMAN_REQUIRED_ACTIONS = {"reassign", "escalate"}`——这些动作**不得**处于 `executed` 状态，否则守卫判定失败。

---

## 4. `app/harness/supervisor.py`

```python
class Supervisor:
    def __init__(self, ctx: HarnessContext, scenario: ScenarioData,
                 human_gate: Callable[[dict], dict] | None = None) -> None
    def run(self) -> RunOutcome
```

### 4.1 状态机

`STATES = (INIT, PARSE, DISPATCH, ROUTE, ESTIMATE, MONITOR, ANOMALY, RESOLVE, HUMAN_REVIEW, REPORT, DONE, FAILED)`

转移由 `_advance(state)` 决定，**Agent 之间无调用关系**。

### 4.2 扩展一个新状态时

1. 在 `STATES` 里加状态；
2. 在 `_advance` 里加分支；
3. 如果新分支要改黑板，确认 `KEY_OWNERS` 里对应 key 的归属包含 `"supervisor"`；
4. 补一条 `tests/test_e2e.py` 用例验证新路径。

### 4.3 `human_gate` 契约

- 传入待审批动作字典，返回 `{"decision": "approve"|"reject", "approved_by": str, "reason": str}`；
- 返回其它值按 `reject` 处理；
- 回调阻塞期间 Supervisor 不推进状态，但**检查点已落库**，可恢复。

---

## 5. `app/harness/tracer.py` 与 `app/harness/checkpoint.py`

```python
class Tracer:
    def step(self, agent, action, state="", input_summary="", output_summary="",
             tool_calls=None, guardrail=None, latency_ms=0,
             prompt_tokens=0, completion_tokens=0, llm_mock=False) -> TraceRecord
    def emit(self, event_type: str, payload: dict | None = None) -> dict

class CheckpointStore:
    def save(self, run_id: str, step_no: int, state: str, blackboard: dict) -> str
    def latest(self, run_id: str) -> Checkpoint | None
    def history(self, run_id: str) -> list[Checkpoint]
```

- `step` = 一步 Agent 执行（落 `trace_steps`）；`emit` = 非步骤类事件（状态切换、等待人工、重规划），同样落表，`agent="supervisor"`；
- `emit` 的事件同时推给 SSE 缓冲，前端据此渲染黄色/绿色的分隔条目；
- `checkpoint.save` 的 `blackboard` 必须是 `Blackboard.snapshot()` 的输出（可 JSON 化）。

---

## 6. `app/tools/` 关键契约

| 模块 | 关键函数 | 契约 |
| --- | --- | --- |
| `graph.py` | `RoadNetwork.distance(a,b)` / `.shortest_path(a,b)` / `.distance_matrix(nodes)` | 距离单位 km；不可达返回 -1；全对距离矩阵按源点缓存 |
| `vrp.py` | `get_solver(name).solve(start, stops, distance)` | 只改顺序不改集合；`vrp.solve` 工具支持 `stop_nodes` 做"槽位→节点"映射（同一仓多个订单时节点重复） |
| `eta.py` | `estimate_route(params, network=None)` | `network` 参数供测试注入小配送网络；输出含每站 `arrival_hour` 与 `late_min` |
| `cost.py` | `calc_cost(distance_km, duration_h, load_kg, anomaly_count)` | 单价来自 `config.py` |
| `rules.py` | `check_rules(vehicle, route, estimate, injected)` | 阈值来自 `config.py`；返回事件列表 |
| `validators.py` | `check_capacity` / `check_window` / `grounding_check` / `extract_numbers` | `grounding_check` 按文本小数位数舍入比对（见技术报告 §5.5） |
| `parser.py` | `parse_order_text(raw_text, nodes, order_id)` | 规则兜底抽取；输出 `parse_source="rule"` |
| `dispatch.py` | `assign_orders(orders, couriers, network)` | 返回 `{"assignments", "unassigned"}`；不改入参 |
| `handling.py` | `decide_action(anomaly, assignments, couriers, orders, checker)` | `checker` 是工具调用回调（`ctx.call_tool`），保持工具层不依赖上下文 |
| `cases.py` | `case.search` 工具 | 返回 `backend` 字段标明是 pgvector 还是本地 |

---

## 7. `app/services/case_library.py`

```python
class CaseLibrary:
    def __init__(self, url: str | None = None, dim: int | None = None) -> None
    @property
    def backend(self) -> str          # "pgvector" | "local"
    def ensure_schema(self) -> bool   # 建表 + 灌案例（仅 pgvector）
    def search(self, query, anomaly_type="", limit=None) -> list[dict]

def get_case_library() -> CaseLibrary
```

### 7.1 契约

- 两种后端返回**结构完全一致**的案例字典（`id/title/anomaly_type/summary/content/action/occurred_at/score/backend`）；
- pgvector 连不上或查询失败 → 自动退回本地后端，`backend` 字段变化，调用方无需处理；
- `score` 是余弦相似度（越大越像），本地后端与 pgvector 口径一致；
- 案例文本**不得含数字**（单测守护），否则引用案例会破坏数值接地。

---

## 8. HTTP API

### 8.1 健康与场景

| 方法 | 路径 | 请求 | 响应 |
| --- | --- | --- | --- |
| GET | `/api/v1/health` | — | `{status, db, llm, harness_enabled, solver, version}` |
| GET | `/api/v1/scenarios` | — | `[{id, name, kind, description, order_count, vehicle_count, anomaly}]` |
| POST | `/api/v1/scenarios/load` | `{scenario_id}` | `{ok, scenario_id, order_count, vehicle_count}` |
| POST | `/api/v1/scenarios/reset` | — | `{ok, message}` |

### 8.2 调度

| 方法 | 路径 | 请求 | 响应 |
| --- | --- | --- | --- |
| POST | `/api/v1/dispatch/runs` | `{scenario_id, order_count?, vehicle_count?, anomaly?, harness_enabled?}` | `{run_id, scenario_id, status, harness_enabled, llm_mock}` |
| GET | `/api/v1/dispatch/runs` | — | `[{run_id, scenario_id, status, events, error}]` |
| GET | `/api/v1/dispatch/runs/{run_id}` | — | `{run_id, status, state, steps, replans, events, error, report, pending_actions}` |
| GET | `/api/v1/dispatch/runs/{run_id}/events` | `?after=`（可选） | **SSE**，`id:` 序号 + JSON 帧 |
| POST | `/api/v1/dispatch/runs/{run_id}/resume` | — | `{ok, run_id, step_no, state, message}` |

**SSE 事件**：

| type | 载荷 | 时机 |
| --- | --- | --- |
| `run_started` | `run_id, scenario_id, harness_enabled, llm_mock, nodes[], order_count, vehicle_count` | 开头 |
| `trace` | `step_no, agent, action, state, input_summary, output_summary, tool_calls[], guardrail, latency_ms, tokens` | 每个 Agent 步 |
| `routes` | `routes[{courier_id, start_node, ordered_nodes, total_distance}]` | 路径规划后（前端画图） |
| `replan` | `reason, replans` | 动态重规划 |
| `awaiting_human` | `action_id, action_type, rationale, params` | 等待人工审批 |
| `human_decision` | `action_id, decision, approved_by, reason` | 人工决策后 |
| `done` | `status, state, steps, replans, duration_ms, report` | 结束 |
| `error` | `message` | 异常 |

### 8.3 异常与审批

| 方法 | 路径 | 请求 | 响应 |
| --- | --- | --- | --- |
| POST | `/api/v1/anomaly/inject` | `{run_id, type, target, params}` | `{ok, run_id, anomaly}` |
| GET | `/api/v1/anomaly` | `?run_id=` | `[{...异常, actions[]}]` |
| GET | `/api/v1/human/pending` | `?run_id=` | `[待审批动作]` |
| POST | `/api/v1/human/approve` | `{run_id, action_id, approved_by}` | `{ok, decision, action_id}` |
| POST | `/api/v1/human/reject` | `{run_id, action_id, approved_by, reason}` | 同上 |

### 8.4 评测与案例库

| 方法 | 路径 | 请求 | 响应 |
| --- | --- | --- | --- |
| POST | `/api/v1/eval/run` | `{chains?: ["harness","baseline"], write_report?: bool}` | `{generated_at, scenario_count, elapsed_ms, llm_mock, report_path, chains{...}}` |
| GET | `/api/v1/eval/latest` | — | 最近一次评测指标 |
| GET | `/api/v1/cases` | `?anomaly_type=&limit=` | `[案例]` |
| POST | `/api/v1/cases/search` | `{query, anomaly_type, limit}` | `[相似案例]` |
| GET | `/api/v1/cases/backend` | — | `{backend, case_count, embedding_dim, pgvector_configured}` |

---

## 9. 前端契约

| 项 | 值 |
| --- | --- |
| API 基址 | `window.__APP_CONFIG__.apiBase` > `<meta name="api-base">` > `/api/v1` |
| 静态资源 | `/app.js`（模块）、`/config.js`（普通脚本，必须先于模块加载） |
| 事件流 | `EventSource('/api/v1/dispatch/runs/{run_id}/events')`，浏览器自动带 `Last-Event-ID` 重连 |
| 审批 | 按钮调 `/human/approve` 或 `/human/reject` |

> `config.js` 是普通脚本不是模块，必须在 `<script type="module">` **之前**引入（模块脚本是 defer 的）。
