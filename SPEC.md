# 基于多智能体编排框架（Agent Harness）的电商订单履约调度与异常闭环处置系统

> 给 Claude 的项目实施规格。目标：1 周内完成一个可在简历上描述、可本地演示、可量化评测的多智能体项目。
> 定位：与已有项目 `mfg-qc-rag`（RAG + 单智能体问答 + SPC 硬数据计算）形成互补——前者展示"检索增强 + 单智能体"，本项目展示"多智能体协同 + 编排框架 + 工具调用 + 人在回路 + 可观测评测"。

---

## 0. 给 Claude 的总指令（请先读这一段）

你将继续实现一个完整可运行的项目，**严格按本文件的阶段顺序推进**，每个阶段完成后再进入下一个阶段，不要一次性写完全部代码。每阶段结束时运行验收命令，确保通过后再继续。

最高优先级原则（贯穿全程，不得违背）：

1. **代码算事实，模型做解释**：所有数值结果（ETA、里程、成本、载重、时间窗、异常判定）必须由确定性 Python 函数计算，LLM 只负责文本解析、决策解释、处置话术和报告撰写。任何数字都不得由模型生成。
2. **Harness 是项目主角**：不要写成一堆 Agent 直接互调。所有 Agent 必须通过 Harness 的 Supervisor 调度、黑板共享状态、工具注册表调用工具、Guardrails 校验输出、Tracer 记录轨迹。面试时讲的核心是这套编排机制，不是某个 Agent 多聪明。
3. **先跑通再增强**：路径求解先用 Dijkstra + 贪心，不要一上来引入 OR-Tools。求解器做成可插拔模块，留好接口。
4. **可退回**：提供 `HARNESS_ENABLED=false` 开关，关闭时退化为单 Agent 直出，用于对照实验。
5. **零外部依赖优先**：数据全部由脚本合成，不接真实第三方 API；LLM 用 DeepSeek OpenAI 兼容接口，无 Key 时进入演示模式（返回结构化占位内容，但工具链和编排照常运行）。

---

## 1. 项目标题与简历定位

**中文标题（简历用）**：基于多智能体编排框架（Agent Harness）的电商订单履约调度与异常闭环处置系统

**一句话定位**：面向电商订单履约场景，把订单解析、任务分派、路径规划、ETA/成本核算、异常识别与闭环处置拆成专职 Agent，由自研轻量 Harness 统一编排，所有决策数值由确定性工具计算，全程轨迹可追溯、可评测。

**与第一个项目的互补点（面试叙事）**：

| 维度 | mfg-qc-rag | 本项目 |
| --- | --- | --- |
| 智能体形态 | 单智能体（LangGraph 状态机做问答规划） | 多智能体协同（Supervisor + 黑板 + 专职 Agent） |
| 核心能力 | 检索增强、引用溯源、统计计算 | 任务编排、工具调用、冲突消解、异常闭环、人在回路 |
| 业务域 | 制造业质量工程 | 智慧电商运营调度 |
| 共同设计哲学 | 代码算事实、模型做解释 | 同左（可讲成"从单智能体到多智能体的演进"） |

---

## 2. 技术选型

| 层次 | 选型 | 理由 |
| --- | --- | --- |
| 后端框架 | FastAPI + Pydantic v2 | 与已有项目一致，类型化契约、原生 async 与 SSE |
| Agent 编排 | 自研轻量 Harness 内核（Python 状态机），可选 LangGraph 后端 | 体现"框架"能力；自研内核可控、好讲，LangGraph 作为可替换后端 |
| LLM | DeepSeek（OpenAI 兼容），无 Key 降级演示模式 | 成本低、接口通用；与第一个项目共用配置方式 |
| 确定性工具层 | 纯 Python：Dijkstra、贪心/节约法 VRP、ETA/成本公式、规则引擎 | 无重依赖，一周可完成，数值可控 |
| 数据存储 | SQLite（核心业务）+ JSON 文件（配送网络/配置） | 零配置，降低一周交付风险 |
| 向量检索（可选） | 接口预留，可接 pgvector / BGE | 用于历史异常案例复用；一周内可只留接口不实现 |
| 前端 | 原生 ES Module + SSE，手写 SVG 轨迹图 | 零构建；流式展示 Agent 协同过程，demo 亮点 |
| 评测 | 内置脚本 + 指标计算，输出 Markdown 报告 | 简历量化指标的来源 |
| 部署 | Dockerfile（可选）+ `Makefile` | 一键启动与常用命令 |

---

## 3. 目录结构

```text
ecom-fulfillment-mas/
├── SPEC.md                      # 本文件
├── README.md                    # 最后写：核心能力、架构图、快速开始、简历写法
├── Makefile                     # up / test / eval / demo / seed
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI 入口
│   │   ├── core/
│   │   │   ├── config.py        # 环境变量、开关（HARNESS_ENABLED 等）
│   │   │   └── logging.py       # 结构化日志
│   │   ├── models/              # SQLAlchemy ORM：Order, Courier, Route, Event, Action, Trace
│   │   ├── schemas/             # Pydantic 契约：所有 Agent 输入输出、工具参数
│   │   ├── harness/             # ★ 项目主角：编排框架内核
│   │   │   ├── supervisor.py    # 规划与路由：决定下一个激活哪个 Agent
│   │   │   ├── blackboard.py    # 共享状态容器，带版本号与写入者标记
│   │   │   ├── tool_registry.py # 工具注册表 + Pydantic 参数校验
│   │   │   ├── guardrails.py    # 硬约束校验（载重/时间窗/数值接地/权限）
│   │   │   ├── checkpoint.py    # 每步状态持久化，失败重试与断点续跑
│   │   │   ├── tracer.py        # 结构化执行轨迹，供评测与前端可视化
│   │   │   └── context.py       # Harness 上下文对象，注入给所有 Agent
│   │   ├── agents/              # 专职 Agent（每个都瘦，只做一件事）
│   │   │   ├── base.py          # Agent 基类：name, run(context) -> output
│   │   │   ├── order_parser.py  # 非结构化订单 -> 结构化订单
│   │   │   ├── dispatcher.py    # 订单分配配送员，满足载重/时间窗
│   │   │   ├── router.py        # 为每辆车算配送顺序与路线
│   │   │   ├── eta_estimator.py # ETA / 里程 / 成本估算（调用工具）
│   │   │   ├── anomaly_detector.py # 识别延误/故障/出库产能见顶/加单
│   │   │   ├── resolver.py      # 异常处置决策 + 话术 + 升级 human
│   │   │   └── reporter.py      # 复盘报告与买家沟通文案
│   │   ├── tools/               # 确定性函数，无 LLM
│   │   │   ├── graph.py         # 配送网络图、Dijkstra 最短路
│   │   │   ├── vrp.py           # 贪心插入 + 2-opt，可插拔求解器接口
│   │   │   ├── eta.py           # ETA 公式（距离/速度 + 时间窗惩罚）
│   │   │   ├── cost.py          # 成本公式（里程 + 工时 + 异常罚金）
│   │   │   ├── rules.py         # 异常规则引擎（阈值从配置注入）
│   │   │   └── validators.py    # 载重、时间窗、属性一致性校验
│   │   ├── services/
│   │   │   ├── scenario.py      # 场景揽收：从 data/ 读订单/配送员/配送网络
│   │   │   └── evaluation.py    # 评测指标计算
│   │   └── api/v1/
│   │       ├── health.py
│   │       ├── scenario.py      # 场景列表、揽收、重置
│   │       ├── dispatch.py      # 触发一次完整调度（SSE 流式轨迹）
│   │       ├── anomaly.py       # 注入异常、查看处置
│   │       ├── human.py         # 人在回路审批/驳回
│   │       └── eval.py          # 执行评测、输出报告
│   ├── scripts/
│   │   ├── generate_data.py     # 合成配送网络、订单、配送员、异常
│   │   └── seed.py              # 写入 SQLite
│   └── tests/
│       ├── test_tools.py        # 工具层单元测试（数值正确性）
│       ├── test_harness.py      # 黑板/注册表/守卫/检查点
│       └── test_e2e.py          # 端到端：一次调度 + 一次异常闭环
├── data/
│   ├── road_network.json        # 20~30 节点带权无向图
│   ├── orders.csv               # 30~50 单，含时间窗/重量/优先级/文本描述
│   ├── couriers.csv             # 8~12 辆，含载重/速度/起始点
│   └── anomalies.json           # 5~8 个异常事件模板
├── web/
│   ├── index.html               # 调度面板 + Agent 轨迹时间线 + SSE
│   └── app.js
└── Makefile
```

---

## 4. 数据模型与合成数据

### 4.1 核心实体

| 实体 | 关键字段 | 说明 |
| --- | --- | --- |
| Order | id, customer, fulfillment_node, delivery_node, weight, time_window_start/end, priority, raw_text, status | raw_text 是买家留言式口语文本，供 OrderParser 抽取 |
| Courier | id, capacity, speed, start_node, courier_name, status | 载重与速度是硬约束来源 |
| Route | courier_id, ordered_nodes, total_distance, total_duration, cost | 全部由工具计算 |
| AnomalyEvent | id, type, target_id, severity, detected_at, details, status | type ∈ {delivery_delay, courier_breakdown, overload, warehouse_surge, rush_order} |
| ResolutionAction | event_id, action_type, params, rationale, approved_by, status | action_type ∈ {reroute, reassign, notify, escalate, split} |
| TraceStep | run_id, step_no, agent, action, input_summary, output_summary, tool_calls, latency_ms, tokens | 评测与前端可视化的核心数据 |

### 4.2 合成数据要求（`generate_data.py`）

- 配送网络：20~30 个节点（发货仓/前置仓 + 收货小区），坐标在 [0,100]×[0,100]，边权为欧氏距离取整，保证连通。
- 订单：30~50 单，发货仓取自仓网、收货点取自小区（两端互斥），重量 50~800kg、承诺时效窗 2~6 小时、优先级 normal/urgent；同时生成口语化 raw_text（如"李女士，城东仓配中心那边有 300 公斤的件，最好下午三点前送达"）。
- 配送员：8~12 位，载重 1000~3000kg，速度 30~60 km/h，起始点从节点中取。
- 异常模板：配送超时、配送员运力中断、揽收超载、出库产能见顶、大促临时加单，各带阈值与默认处置建议。
- **数据必须可复现**：固定随机种子，写入 `data/` 后不再变动，保证评测数字稳定。

---

## 5. Agent 职责表

| Agent | 职责 | 输入 | 输出 | 调用的确定性工具 | 是否用 LLM |
| --- | --- | --- | --- | --- | --- |
| OrderParser | 从买家留言抽取结构化字段 | raw_text | Order 结构 | 规则抽取器（底座） | 是（语义字段抽取与兜底） |
| Dispatcher | 把订单分配给配送员，满足载重与承诺时效 | 订单池 + 配送员池 | 分派方案 | `validators.check_capacity`, `validators.check_window` | 是（解释分配理由） |
| Router | 为每位配送员规划配送顺序与路线 | 分派方案 + 配送网络 | 有序节点序列 | `graph.dijkstra`, `vrp.solve` | 否 |
| EtaEstimator | 计算 ETA、里程、成本 | 路线 + 配送员 | 数值结果 | `eta.estimate`, `cost.calc` | 是（解释成本构成） |
| AnomalyDetector | 对照实时状态识别异常 | 路线/ETA/配送员状态 + 规则 | 异常事件列表 | `rules.check` | 否 |
| Resolver | 决定处置动作并升级需人工确认的项 | 异常事件 + 黑板 | 处置动作 + 话术 | `vrp.solve`, `validators.*` | 是（决策与话术） |
| Reporter | 生成复盘报告与买家沟通文案 | 完整 Trace | 结构化报告 | 无 | 是（撰写） |

**约束**：每个 Agent 的 Python 文件不超过 150 行；业务逻辑放 `tools/`，Agent 只做"读黑板 → 调工具 → 写黑板 → 解释"。

---

## 6. Harness 核心组件（项目主角，重点实现）

### 6.1 Supervisor（规划与路由）

- 维护一个显式状态机：`INIT → PARSE → DISPATCH → ROUTE → ESTIMATE → MONITOR → (ANOMALY → RESOLVE → HUMAN_REVIEW →)* REPORT → DONE`
- 每轮根据黑板状态决定下一个 Agent，而不是 Agent 之间硬编码互调。
- 支持**动态重规划**：异常处置改变了路线后，自动回到 ROUTE/ESTIMATE 重算，而不是从头开始。
- 设置最大步数（如 30）防死循环，超限则记录失败并进入 REPORT。

### 6.2 Blackboard（共享状态）

- 一个带版本号的字典：`{key: {value, version, writer, updated_at}}`
- Agent 只能读全量、写自己负责的 key；写冲突时抛异常并交由 Supervisor 处理。
- 关键 key：`orders`, `couriers`, `assignments`, `routes`, `estimates`, `anomalies`, `actions`, `report`
- 每次写入生成一条 TraceStep。

### 6.3 ToolRegistry（工具注册表）

- 装饰器 `@tool(name=..., params=OrderSchema)` 注册；Agent 只能通过 `context.call_tool(name, params)` 调用。
- 参数用 Pydantic 强校验，校验失败直接返回结构化错误，不进 LLM。
- 记录每次工具调用的名称、参数、返回值、耗时到 TraceStep。
- **面试点**：Agent 不能凭空造工具，工具名白名单 + 参数 schema 双重约束，杜绝幻觉调用。

### 6.4 Guardrails（硬约束校验）

所有 Agent 输出在写回黑板前必须过校验，失败则打回重做：

- 载重不超配送员容量；
- 时间窗不违反（允许配置缓冲）；
- 报告/话术中的数字必须与黑板中工具输出一致（数值接地性）；
- 需人工确认的动作（改派、升级）不得自动执行；
- 输出中含编造的节点名/配送员 ID 一律拦截。

### 6.5 Checkpoint（检查点与断点续跑）

- 每个 TraceStep 写入 SQLite；进程崩溃后可从最后一步恢复。
- 提供 `resume(run_id)` 接口，用于演示"失败重试不丢状态"。

### 6.6 Tracer（执行轨迹与可观测）

- 结构化记录：step_no、agent、action、输入摘要、输出摘要、工具调用、耗时、token 数、Guardrail 结果。
- SSE 实时推送到前端，以时间线展示"哪个 Agent 在什么时候做了什么"。
- 评测直接消费 Trace，无需额外埋点。

### 6.7 人在回路（Human-in-the-loop）

- `resolver` 对 `reassign` / `escalate` 类动作不直接执行，写入 `actions` 表并置 `status=pending`。
- 前端审批按钮调 `/api/v1/human/approve|reject`，批准后 Supervisor 才继续后续步骤。
- 拒绝时记录理由，Resolver 重新决策（最多 2 轮）。

---

## 7. 完整执行时序（一次调度 + 一次异常闭环）

```text
用户点击"开始调度"
  → Supervisor INIT：揽收场景，清空黑板，创建 run_id
  → OrderParser：解析 30~50 条 raw_text → orders
  → Dispatcher：orders + couriers → assignments（调 capacity/window 校验）
  → Router：assignments → routes（Dijkstra + 贪心插入 + 2-opt）
  → EtaEstimator：routes → estimates（ETA/里程/成本，代码算）
  → AnomalyDetector：注入一个异常（如配送员故障）→ anomalies
  → Resolver：决定 reroute / reassign → actions
      ├─ 若是 reassign → 暂停，等待人工审批
      └─ 若批准 → 写回黑板，Supervisor 动态重规划回 ROUTE
  → EtaEstimator 重算
  → Reporter：基于 Trace 生成复盘报告 + 买家通知话术
  → DONE，输出 Trace 与报告
```

前端全程 SSE 推送 TraceStep，展示 Agent 协同时间线。

---

## 8. 评测指标定义（`evaluation.py`）

内置 10 个固定场景（5 个正常调度 + 5 个异常处置），固定随机种子保证可复现。

| 指标 | 定义 | 目标值 |
| --- | --- | --- |
| 任务成功率 | 端到端完成调度且通过全部 Guardrails 的场景比例 | ≥ 0.9 |
| 工具调用准确率 | 工具名在白名单内且参数校验通过的比例 | 1.0 |
| 数值接地性 | 报告/话术中的数字与黑板工具输出一致的比例 | ≥ 0.95 |
| 异常处置合规率 | 处置动作通过载重/承诺时效/权限校验的比例 | ≥ 0.9 |
| 平均 Agent 步数 | 完成一次任务的 Agent 切换次数 | ≤ 12 |
| 重规划成功率 | 异常导致路线变化后成功重算的比例 | ≥ 0.9 |
| 平均耗时 | 单场景端到端耗时（关闭 LLM 时） | < 1 s |
| 人工审批拦截率 | 需审批动作被正确暂停而非自动执行的比例 | 1.0 |
| 路线合法率 | 产出路线满足"先出库揽收后派送"的比例（不自证指标） | 1.0 |

评测命令输出 Markdown 表格，并写入 `reports/eval_latest.md`，直接作为简历数字来源。

另有一项**补充指标**「LLM 抽取采纳率」（订单中采纳模型抽取结果的比例），只写进报告不进 CI 门禁：
演示模式必然为 0.00，接了真实模型后应当大于 0——用来验证"LLM 负责解析"是不是真的兑现了。

**对照实验**：`make eval` 同时跑 `HARNESS_ENABLED=true` 与 `false` 两条链路，输出对照表（ Harness 模式在异常处置合规率、数值接地性上应明显更高）。这是简历和面试的硬证据。

---

## 9. 一周开发计划（给 Claude 的阶段推进指令）

| 阶段 | 天数 | 任务 | 验收命令 |
| --- | --- | --- | --- |
| P0 骨架 | Day 1 上午 | 目录、配置、FastAPI 入口、SQLite 模型、`generate_data.py` | `python scripts/generate_data.py` 产出 4 个数据文件 |
| P1 工具层 | Day 1 下午–Day 2 | `tools/` 全部函数 + `tests/test_tools.py` | `pytest -q tests/test_tools.py` 全绿 |
| P2 Harness | Day 3 | `harness/` 六个核心组件 + `tests/test_harness.py` | `pytest -q tests/test_harness.py` 全绿 |
| P3 Agents | Day 4 | 七个 Agent + Supervisor 状态机串通 | 手动跑通一次无异常调度，Trace 完整 |
| P4 异常闭环 | Day 5 | AnomalyDetector + Resolver + 人工审批 + 动态重规划 | 注入配送员故障，走完审批与重算 |
| P5 前端与 SSE | Day 6 上午 | `web/` 面板 + 轨迹时间线 | 浏览器能看到实时 Agent 轨迹 |
| P6 评测 | Day 6 下午 | `evaluation.py` + 对照实验 | `make eval` 输出指标表 |
| P7 文档 | Day 7 | README、简历 bullet、面试问答 | README 含架构图与快速开始 |

每阶段完成后**先跑验收命令**，通过再进入下一阶段。不要跳阶段。

---

## 10. 简历写法（最后写 README 时直接使用）

**条目 1（项目主体）**：
> 电商订单履约多智能体调度与异常闭环处置系统（个人项目）：面向电商订单履约场景，设计并实现一个轻量多智能体编排框架（Agent Harness），包含 Supervisor 状态机规划、黑板共享状态、工具注册表、硬约束 Guardrails、检查点续跑与全链路 Tracer；将订单解析、任务分派、路径规划、ETA/成本核算、异常识别与处置拆分为 7 个专职 Agent，异常触发后自动动态重规划并支持人工审批闭环；10 个固定场景评测下任务成功率 XX%、工具调用准确率 100%、数值接地性 XX%、平均 Agent 步数 XX 步。

**条目 2（工程与评测）**：
> 工程化与可观测性：所有数值（ETA、里程、成本、载重校验）由确定性工具计算，LLM 仅负责解析、解释与话术，杜绝数字幻觉；工具采用白名单 + Pydantic 参数校验双重约束；实现 SSE 实时推送 Agent 执行轨迹的前端时间线；内置评测脚本对 Harness 模式与单 Agent 基线做对照，异常处置合规率与数值接地性分别提升 XX / XX 个百分点。

**条目 3（业务建模）**：
> 业务规则抽象：将载重约束、时间窗、延误判定、配送员故障、出库产能见顶与临时加单等 5 类异常抽象为可配置规则引擎与可插拔 VRP 求解器接口；数据由脚本合成并保证可复现，支撑评测指标稳定回归。

> 注：XX 处用 `make eval` 的真实结果填充，不要编造。

---

## 11. 面试问答要点（README 末尾保留）

| 问题 | 回答方向 |
| --- | --- |
| 为什么自研 Harness 而不用 AutoGen/CrewAI | 需要精确控制状态机、黑板版本冲突、Guardrails 拦截与检查点；自研内核代码量小、可解释、便于对照实验；LangGraph 作为可替换后端已留接口 |
| 多 Agent 如何避免互相串味 | 黑板按 key 分区且记录 writer，Agent 只读全量、只写自己负责的 key；写冲突交由 Supervisor 处理；工具调用全部经注册表白名单 |
| 为什么数字不让模型算 | ETA/成本/载重一旦交给 LLM 必然出现算错或编造；代码算事实、模型做解释，数值接地性作为硬指标回归 |
| 异常处置为什么需要人在回路 | reassign/escalate 影响真实运力承诺，属于高风险动作；Harness 强制暂停等待审批，审批率 100% 可作为安全指标 |
| 路径规划为什么不用 OR-Tools | 一周内优先把编排、评测、可观测做扎实；求解器做成可插拔接口，替换不影响上层 Agent 与评测 |
| 与第一个 RAG 项目的关系 | 从单智能体检索规划演进到多智能体协同编排；共享"代码算事实、模型做解释"的设计哲学，形成技术成长线 |
| 如何扩展到真实业务 | 接入真实 GPS/订单流，把异常规则阈值配置化，引入历史案例向量检索（已预留 pgvector 接口），用真实标注数据微调路由策略 |

---

## 12. Claude 执行时的额外约束

- 不要创建 `.md` 文档直到 P7 阶段（README 最后写）。
- 每个 Agent 文件控制在 150 行以内，逻辑下沉到 `tools/`。
- 所有 LLM 调用统一封装在一个 `llm.py` 中，无 Key 时返回结构化占位内容，保证离线可跑。
- 所有阈值（载重缓冲、时间窗缓冲、异常判定阈值、最大步数）集中在 `config.py`，便于配置化展示。
- 评测必须固定随机种子，数字可复现。
- 不要安装重量级依赖（无 torch、无 OR-Tools、无 Milvus）。
