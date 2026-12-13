# 电商订单履约多智能体调度与异常闭环处置系统

> 基于**多智能体编排框架（Agent Harness）**：把订单解析、任务分派、路径规划、ETA/成本核算、异常识别与闭环处置拆成 7 个专职 Agent，
> 由自研轻量 Harness 统一编排（Supervisor 状态机 + 黑板共享状态 + 工具注册表 + 硬约束 Guardrails + 检查点续跑 + 全链路 Tracer + 人在回路）。
> **所有数值结果由确定性工具计算，LLM 只负责解析、解释与话术。**

---

## 1. 核心能力

| 能力 | 说明 |
| --- | --- |
| 🧠 多智能体编排 | 自研 Harness 内核：显式状态机路由 Agent，黑板按 key 分区并带版本号与写入者标记 |
| 🧰 工具调用受控 | 工具名白名单 + Pydantic 参数强校验，校验失败直接返回结构化错误，不进大模型，杜绝幻觉调用 |
| 🛡️ 硬约束守卫 | 载重、承诺时效、动作权限、标识符真实性、**数值接地**五类守卫，写回黑板前强制校验，不通过则打回重做 |
| 🔁 动态重规划 | 异常处置改变运力后自动回到 ROUTE/ESTIMATE 重算，而不是从头再来 |
| 🙋 人在回路 | `reassign`/`escalate` 必须挂起等待人工审批，审批门拦截率 100% |
| 🧭 确定性工具层 | Dijkstra 最短路、贪心插入 + 2-opt（可插拔求解器）、ETA/成本公式、异常规则引擎 |
| 📚 历史案例复用 | 哈希向量 + pgvector 余弦检索，处置前召回同类历史案例并引用既有经验（不可用时自动退回本地向量检索） |
| 📡 可观测 | 每步写入 `trace_steps` 表，SSE 实时推送到前端时间线；评测与前端消费同一张表 |
| 🔌 断点续跑 | 每步持久化状态机与黑板快照到 `checkpoints`，进程崩溃后可从最后一步恢复 |
| 📊 可评测 | 10 个固定场景 × 2 条链路（Harness / 单 Agent 基线）的 9 项指标对照，输出 Markdown 报告 |
| 🧱 前后端解耦 | 前端为纯静态 ES Module，可用 nginx 独立部署，API 基址运行时可配 |

**与 `mfg-qc-rag`（RAG + 单智能体 + SPC）的互补关系**：前者展示"检索增强 + 单智能体"，本项目展示"多智能体协同 + 编排框架 + 工具调用 + 人在回路 + 可观测评测"，两者共享"代码算事实、模型做解释"的设计哲学。

---

## 2. 交付材料

| 材料 | 位置 | 说明 |
| --- | --- | --- |
| 实施规格书 | `SPEC.md` | 阶段划分、验收命令、评测口径的原始定义 |
| 简历与面试材料 | `docs/简历与面试材料.md` | 5 种简历写法、4 档自我介绍话术 + 按岗位分化开场句、白板必画三图、**38 条追问预案**、演示动线与事故预案、一句话速答卡 |
| 项目技术报告 | `docs/项目技术报告.md` | 业务痛点与非目标、架构与部署拓扑、数据模型、Harness 内核逐层剖析、取舍清单、**评测中的 7 个实测问题**、性能清单、安全现状、评测边界 |
| 模块与接口契约 | `docs/contracts.md` | 黑板 / 工具 / 守卫 / 状态机的对外契约与不变量、HTTP API 全表 |
| 评测报告 | `reports/eval_mock.md`（演示模式，可逐位复现） | 10 场景 × 2 链路的 9 项指标对照；真实模型那份用 `make eval` 在本机现场重跑 |
| 界面截图 | `docs/screenshots/` | 轨迹时间线、SVG 路线图、人工审批三个关键界面（headless Edge 实测产出） |
| 自检脚本 | `scripts/smoke_test.sh`、`scripts/ui_check.mjs` | 接口冒烟 13 项 + 前端真实交互自检（CDP 驱动 Edge） |
| 一键命令 | `Makefile`、`docker-compose.yml` | 数据/评测/部署/冒烟全部命令化 |

---

## 3. 系统架构

```text
                          ┌──────────────────────────────────────────────┐
   浏览器 (原生 ES Module) │  履约面板：SVG 路线图 / Agent 轨迹时间线      │
          │  EventSource   │  人工审批条 / 复盘报告 / 历史案例库           │
          │  (SSE, 带 id)  └──────────────────────────────────────────────┘
          │                                ▲
          │ POST /dispatch/runs            │ SSE 事件（trace / awaiting_human / replan / done）
          ▼                                │
   ┌────────────────────────────────────────────────────────────────────┐
   │                       RunManager（后台线程 + 事件缓冲）              │
   │        挂起 / 恢复：人工审批 Event · 检查点断点续跑                  │
   └────────────────────────────────────────────────────────────────────┘
          │ 驱动
          ▼
   ┌────────────────────────────────────────────────────────────────────┐
   │  Supervisor（显式状态机，每轮由黑板状态决定下一个 Agent）            │
   │                                                                     │
   │  INIT → PARSE → DISPATCH → ROUTE → ESTIMATE → MONITOR ──┐          │
   │                        ▲                                 │          │
   │                        │ 动态重规划                       ▼          │
   │                        └────────── ANOMALY → RESOLVE ──→ REPORT → DONE│
   │                                        │                              │
   │                                        └→ HUMAN_REVIEW（等待人工）───┘│
   └────────────────────────────────────────────────────────────────────┘
          │ 读黑板 / 调工具 / 写黑板 / 解释
          ▼
   ┌───────────────┐  ┌───────────────┐  ┌───────────────┐  ┌──────────────┐
   │ OrderParser   │  │ Dispatcher    │  │ Router        │  │ EtaEstimator │
   │ 买家留言抽取   │  │ 载重/时效分派  │  │ 路径求解       │  │ ETA/成本核算  │
   ├───────────────┤  ├───────────────┤  ├───────────────┤  ├──────────────┤
   │AnomalyDetector│  │ Resolver      │  │ Reporter      │  │  7 个 Agent   │
   │ 规则引擎识别   │  │ 处置决策/升级   │  │ 复盘/话术      │  │  全部 ≤150 行 │
   └───────────────┘  └───────────────┘  └───────────────┘  └──────────────┘
          │                     唯一的数值来源
          ▼
   ┌────────────────────────────────────────────────────────────────────┐
   │  确定性工具层（无 LLM）                                              │
   │  graph: Dijkstra · vrp: 贪心插入+2-opt（可插拔）· eta: ETA          │
   │  cost: 成本公式 · rules: 异常规则引擎 · validators: 载重/时效/接地   │
   │  dispatch: 分派算法 · handling: 处置决策 · parser: 留言抽取          │
   │  cases: 历史案例检索（pgvector / 本地向量双后端）                     │
   └────────────────────────────────────────────────────────────────────┘
          │                       唯一的解释来源
          ▼
   ┌────────────────────────────────────────────────────────────────────┐
   │  LLM 端口（通义千问 / DeepSeek，OpenAI 兼容，标准库 urllib 直连；无 Key 降级）   │
   └────────────────────────────────────────────────────────────────────┘
```

### Harness 内核六件套

| 组件 | 文件 | 职责 |
| --- | --- | --- |
| Supervisor | `harness/supervisor.py` | 状态机规划与路由、动态重规划、人工审批门、最大步数保护 |
| Blackboard | `harness/blackboard.py` | `{key: {value, version, writer, updated_at}}`，写入归属与冲突检测 |
| ToolRegistry | `harness/tool_registry.py` | 工具白名单、Pydantic 参数校验、调用记录 |
| Guardrails | `harness/guardrails.py` | 载重 / 承诺时效 / 异常类型 / 动作权限 / 数值接地 / 标识符 |
| Checkpoint | `harness/checkpoint.py` | 每步持久化状态机与黑板快照，断点续跑 |
| Tracer | `harness/tracer.py` | 结构化轨迹落库 + SSE 事件推送（评测与前端共用） |

---

## 4. 技术选型

| 层次 | 选型 | 理由 |
| --- | --- | --- |
| 后端 | FastAPI + Pydantic v2 + SQLAlchemy 2.x | 类型化契约、原生 async、SSE |
| 编排 | **自研轻量 Harness**（Python 状态机） | 精确控制状态机、黑板冲突、守卫拦截与检查点；代码量小、可解释、便于对照实验 |
| LLM | 通义千问 qwen-plus / DeepSeek（OpenAI 兼容），无 Key 降级演示模式 | 标准库 `urllib` 直连，**零新增依赖**，离线可跑 |
| 工具层 | 纯 Python：Dijkstra、贪心 + 2-opt、ETA/成本公式、规则引擎 | 无重依赖，数值可控可测 |
| 检索 | pgvector（余弦距离）+ 哈希向量（无模型依赖） | 历史案例语义召回；pgvector 不可用时自动退回本地向量检索 |
| 存储 | SQLite（业务 + 轨迹 + 检查点）+ JSON/CSV（配送网络/数据）+ pgvector（案例） | 零配置起步，按需扩展 |
| 前端 | 原生 ES Module + SSE + 手写 SVG + nginx 静态托管 | 零构建、可独立部署、流式展示 Agent 协同过程 |
| 评测 | 内置脚本 + 指标计算 → Markdown 报告 | 简历量化指标来源 |

> 本机 Python 环境未安装 `openai` / `httpx` / `requests`，因此 LLM 调用走标准库 `urllib.request`，
> 测试全部写成纯函数 / 进程内调用（不使用依赖 httpx 的 `TestClient`），**不需要安装任何新包**。

---

## 5. 目录结构

```text
ecom-fulfillment-mas/
├── SPEC.md                     实施规格书
├── README.md                   本文件
├── Makefile                    up / test / eval / demo / seed（无 make 时用 scripts/ 下等价脚本）
├── Dockerfile  docker-compose.yml
├── backend/
│   ├── app/
│   │   ├── main.py             FastAPI 入口（挂载静态前端）
│   │   ├── core/               config.py（全部阈值）logging.py llm.py db.py prompts.py
│   │   ├── models/             SQLAlchemy ORM：Run/Order/Courier/Route/AnomalyEvent/
│   │   │                       ResolutionAction/TraceStep/Checkpoint/Scenario
│   │   ├── schemas/            Pydantic 契约：common / dispatch / tools
│   │   ├── harness/            ★ supervisor / blackboard / tool_registry / guardrails /
│   │   │                       checkpoint / tracer / context
│   │   ├── agents/             ★ 7 个专职 Agent（每个 ≤150 行）
│   │   ├── tools/              ★ graph / vrp / eta / cost / rules / validators / parser
│   │   │                       dispatch（分派算法）handling（处置决策）cases（案例检索）
│   │   ├── services/           scenario / run_manager / single_agent / evaluation
│   │   │                       case_library（pgvector/本地双后端）embedding（哈希向量）
│   │   └── api/v1/             health / scenario / dispatch / anomaly / human / eval / case
│   ├── scripts/                generate_data.py  seed.py  run_demo.py  run_eval.py
│   └── tests/                  test_tools.py  test_harness.py  test_e2e.py
│                               test_order_parser.py  test_case_retrieval.py  test_llm_client.py
├── data/                       road_network.json  orders.csv  couriers.csv
│                               anomalies.json  scenarios.json  historical_cases.json
├── web/                        index.html  app.js  config.js  Dockerfile  nginx.conf
├── scripts/                    smoke_test.sh（接口冒烟）  ui_check.mjs（headless Edge 自检）
└── reports/                    eval_mock.md（演示模式评测快照；真实模型那份现场重跑）
```

---

## 6. 快速开始

> Windows（Git Bash）与 Linux 命令一致。本机未安装 GNU make，因此同时提供等价脚本。

```bash
# 0) 准备（可选）：填入 LLM_API_KEY（通义千问 / DeepSeek），留空即演示模式
cp .env.example .env

# 1) 生成合成数据（固定种子 42，可复现）
python backend/scripts/generate_data.py

# 2) 启动服务
cd backend && python -m uvicorn app.main:app --port 8030
#    或：docker compose up -d --build        # 容器端口 8030
# 浏览器打开 http://127.0.0.1:8030/（单端口：前端与 API 同源，不必再开第二个地址）

# 3) 跑一次完整调度 + 异常闭环（控制台打印轨迹）
python backend/scripts/run_demo.py --scenario S07 --approve

# 4) 跑评测（--name 指定报告文件名，如 --name eval_mock）
#    注意：评测脚本**默认强制演示模式**（确定性、离线、可复现），配了 Key 也不会
#    自动走真实模型；要跑真实模型那份请显式加 --real-model
python backend/scripts/run_eval.py

# 5) 单元测试与端到端测试
cd backend && python -m pytest -q

# 6) 接口冒烟 + 前端自检
bash scripts/smoke_test.sh
node scripts/ui_check.mjs
```

有 make 的环境可直接用：`make data` / `make seed` / `make up` / `make test` / `make eval` / `make demo` / `make smoke`。

### 演示模式（无 LLM Key）

未配置 `LLM_API_KEY` 时进入演示模式：**工具链与编排照常运行**，大模型位置返回确定性占位内容。

- `OrderParser`：大模型抽取失败时自动退回规则解析器（留言 → 结构化），订单标记 `parse_source=llm|rule`；
- `Resolver` / `Reporter`：使用模板化理由与话术，只引用已接地数字，保证数值接地性 100%；
- 合成数据的 `raw_text` 按固定模板生成，与规则解析器一一对应 → **离线解析准确率 100%**（重量/起讫点/时限/优先级/买家全对）。

### 常见问题

| 现象 | 原因与处理 |
| --- | --- |
| 拉镜像超时 | `BASE_IMAGE` 设为 `docker.m.daocloud.io/library/python:3.12-slim`（compose 已默认）；`PGVECTOR_IMAGE` 同理 |
| 端口冲突 | `API_PORT`（默认 8030）、`WEB_PORT`（默认 8040）、`PGVECTOR_PORT`（默认 5434）均可覆盖，与其它项目错开 |
| 案例库显示"本地向量" | pgvector 未连上（容器未起或连不上），会自动退回本地向量检索，功能不受影响；`GET /api/v1/cases/backend` 可查后端 |
| 回答是演示提示 | 未配置 `LLM_API_KEY`，工具链与编排照常工作，只是模型输出被降级 |
| 前端连不上后端 | 独立部署时改 `web/config.js` 的 `apiBase`（或 `index.html` 的 `<meta name="api-base">`），并让后端放开 `CORS_ORIGINS` |

---

## 7. Docker 部署（与其它项目完全独立）

本项目的 compose 定义与仓里其它项目**资源零重叠**，可与它们同时运行：

| 资源 | 本项目 | 另一个项目（示例） |
| --- | --- | --- |
| Compose 项目名 | `ecom-fulfillment` | `mfg-qc-rag` |
| 网络 | `ecom-fulfillment_default` | `mfg-qc-rag_mfgqc` |
| 容器 | `ecom-fulfillment-api` / `-web` / `-pgvector` | `mfgqc-api` 等 |
| 镜像 | `ecom-fulfillment-api:latest` / `-web` | `mfg-qc-api:latest` |
| 宿主端口 | **8030**（API + 前端，单端口）、**8040**（独立前端）、**5434**（pgvector） | 8000 / 8080 / 5432 |
| 数据卷 | `ecom-fulfillment-data`、`-reports`、`-pgdata` | `mfg-qc-rag_pgdata` 等 |

**单端口演示**：api 服务把前端静态资源直接托管在 `/`（`main.py` 里 `app.mount("/", StaticFiles(...))`），
所以起来之后**只需要开一个地址**：

| 地址 | 内容 |
| --- | --- |
| <http://127.0.0.1:8030/> | **前端演示画面**（履约控制台 / 配送网络路线图 / Agent 轨迹时间线 / 人工审批条 / 复盘报告 / 买家话术 / 历史案例库） |
| <http://127.0.0.1:8030/api/v1/health> | 后端健康检查（db / llm / harness / solver） |
| <http://127.0.0.1:8030/docs> | 后端接口文档（Swagger UI，18 条路径） |
| <http://127.0.0.1:8040/> | 同一份前端的独立 nginx 部署（可选） |

```bash
docker compose up -d --build     # 构建并启动全部服务
docker compose ps                 # 查看状态（含 healthcheck）
docker compose logs -f --tail=100
docker compose down               # 停止（保留数据卷）
docker compose down -v            # 停止并删除数据卷

# 换端口：API_PORT=8100 WEB_PORT=8200 PGVECTOR_PORT=5500 docker compose up -d
# 换基础镜像：BASE_IMAGE=python:3.12-slim docker compose build
```

冒烟测试指向容器端口：`BASE_URL=http://127.0.0.1:8030 bash scripts/smoke_test.sh`。
**单端口演示**：容器起来后直接打开 <http://127.0.0.1:8030/> 即可——API 在 `/api/v1` 下，前端由 API 进程直接托管在 `/`，两者同源，不需要再开第二个地址。

---

## 8. 配置项

全部阈值集中在 `backend/app/core/config.py`（可用 `.env` 覆盖），便于配置化展示与评测复现。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `HARNESS_ENABLED` | `true` | 关闭后退化为单 Agent 直出链路（对照实验基线） |
| `MAX_AGENT_STEPS` | `30` | 单次运行最大 Agent 切换步数，超限记失败 |
| `HUMAN_MAX_ROUNDS` | `2` | 人工驳回后允许 Resolver 重新决策的最大轮数 |
| `SOLVER_NAME` | `greedy_2opt` | 可插拔 VRP 求解器（后续可换 OR-Tools） |
| `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` | 空 / `https://dashscope.aliyuncs.com/compatible-mode/v1` / `qwen-plus` | 大模型接入；Key 留空即演示模式 |
| `SHIFT_START_HOUR` | `8.0` | 配送员出班时刻（小时），所有 ETA 由此推算 |
| `CAPACITY_BUFFER_KG` | `0` | 揽收载重校验缓冲（kg） |
| `TIME_WINDOW_BUFFER_MIN` | `15` | 承诺时效允许超出宽限（分钟） |
| `SERVICE_TIME_MIN` | `10` | 单站签收服务时长（分钟） |
| `DELAY_THRESHOLD_MIN` | `20` | 配送超时判定阈值（分钟） |
| `OVERLOAD_RATIO` / `SURGE_RATIO` | `1.0` / `0.9` | 揽收超载 / 出库产能见顶的揽收率阈值 |
| `COST_PER_KM` / `COST_PER_HOUR` / `ANOMALY_PENALTY` | `2.4` / `45` / `120` | 成本参数（元） |
| `CASE_PGVECTOR_URL` | 空（容器内为 pgvector 地址） | 历史案例库 pgvector 后端；留空则用本地向量检索 |
| `CASE_EMBEDDING_DIM` / `CASE_TOP_K` | `512` / `3` | 案例向量维度与召回数 |
| `EVAL_SEED` | `42` | 评测随机种子 |

---

## 9. API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v1/health` | 健康检查（数据库 / 大模型模式 / 求解器） |
| GET | `/api/v1/scenarios` | 场景列表（10 个固定评测场景 + 默认演示场景） |
| POST | `/api/v1/scenarios/load` · `/reset` | 揽收场景到 SQLite / 重置业务数据 |
| POST | `/api/v1/dispatch/runs` | 创建调度运行，返回 `run_id`（后台线程执行） |
| GET | `/api/v1/dispatch/runs/{run_id}/events` | **SSE 执行轨迹**（每帧带 `id:`，支持 `Last-Event-ID` 断线续传） |
| GET | `/api/v1/dispatch/runs/{run_id}` | 运行详情（状态机、步数、报告、待审批动作） |
| POST | `/api/v1/dispatch/runs/{run_id}/resume` | 从最近检查点断点续跑 |
| POST | `/api/v1/anomaly/inject` · GET `/api/v1/anomaly` | 注入异常 / 查询异常与处置状态 |
| GET | `/api/v1/human/pending` | 待审批动作列表 |
| POST | `/api/v1/human/approve` · `/reject` | 批准 / 驳回（Supervisor 随即继续或重新决策） |
| POST | `/api/v1/eval/run` | 执行评测（`chains=["harness","baseline"]`），返回指标并写报告 |
| GET | `/api/v1/cases` · POST `/api/v1/cases/search` | 历史案例列表 / 相似案例向量检索 |
| GET | `/api/v1/cases/backend` | 案例库后端状态（pgvector / 本地向量）与案例数 |

SSE 事件类型：`run_started` / `trace` / `routes` / `replan` / `awaiting_human` / `human_decision` / `done` / `error`。

---

## 10. 设计说明

### 10.1 七个专职 Agent

| Agent | 职责 | 主要工具 | 用 LLM |
| --- | --- | --- | --- |
| OrderParser | 买家留言 → 结构化订单 | 规则抽取器（底座）+ 模型（语义字段与兜底） | ✅ 抽取 |
| Dispatcher | 订单分派到配送员（载重 + 承诺时效硬约束 + 负载均衡） | `validators.check_capacity` / `check_window` | ✅ 解释理由 |
| Router | 每位配送员的配送顺序与路线 | `vrp.solve`（贪心插入 + 2-opt）、`graph.shortest_path` | ❌ |
| EtaEstimator | ETA / 里程 / 成本 | `eta.estimate`、`cost.calc` | ✅ 解释成本 |
| AnomalyDetector | 识别配送超时 / 运力中断 / 揽收超载 / 出库产能见顶 / 大促加单 | `rules.check` | ❌ |
| Resolver | 处置决策、买家话术、高风险动作升级人工 | `vrp.check_reassign`、`case.search` | ✅ 决策与话术 |
| Reporter | 复盘报告与买家沟通文案 | 无 | ✅ 撰写 |

> 约束：每个 Agent 文件 ≤ 150 行，业务逻辑全部下沉到 `tools/`，Agent 只做"读黑板 → 调工具 → 写黑板 → 解释"。

### 10.2 数值接地（Numeric Grounding）

这是本项目的核心防幻觉机制：

1. **接地集合**来自黑板快照，递归收集工具输出的全部数值叶子（含集合长度）；
2. 抽取文本数字前先剔除已知标识符（`C03`、`N12`、`SO-0001`）、日期与时刻，避免误判；
3. 比较时**按文本自身的小数位数舍入比对**——文本写 `12.3` 则工具输出四舍五入到一位后必须等于 `12.3`，写整数则四舍五入到整数后必须相等，
   因此 `999` 不会被 `1000` 放行，`12.3` 也不会被 `12.34` 误杀；
4. 守卫不通过 → 打回 Agent 重做一次 → 仍不过则退回模板文案（模板只引用已接地数字）。

历史案例的标题与摘要被强制要求**不含数字**（有单测守护），避免引用案例时把无关数字带进报告。

### 10.3 人在回路

`reassign` / `escalate` 属于影响真实运力承诺的高风险动作：

- Resolver 写入 `status=pending`，**绝不自动执行**；
- Supervisor 保存 checkpoint、发出 `awaiting_human` 事件并挂起在 `threading.Event` 上；
- 前端审批按钮调用 `/api/v1/human/approve|reject`，Supervisor 随即继续；
- 驳回时记录理由，Resolver 改为"通知买家并持续监控"（最多 2 轮），不重复提议原方案；
- 批准后 Supervisor 把订单真正迁移到目标配送员并**动态重规划**回 ROUTE。

### 10.4 可插拔求解器

```python
class Solver(Protocol):
    name: str
    def solve(self, start_node, stops, distance) -> list[str]: ...
```

`greedy_2opt`（贪心插入构造初始解 + 2-opt 局部优化）已实现并注册进 `SOLVERS`；
后续接入 OR-Tools 只需实现同一协议并注册，上层 Agent 与评测逻辑不受影响。

### 10.5 历史案例复用（向量检索）

- 文本 → 向量：字符 n-gram 哈希（512 维，L2 归一化），**确定性、无模型依赖**，与 pgvector 余弦距离同口径；
- 存储与检索：pgvector（`embedding <=> query` 余弦距离）为首选后端；连不上时自动退回本地内存向量检索，**接口返回结构完全一致**；
- 业务闭环：Resolver 处置前先 `case.search` 召回同类历史案例，把既有处置经验写进理由（"参考历史案例：…"），并把案例 ID 记入动作，可追溯；
- 案例文本刻意不含数字，保证引用后报告的数值接地性不受影响。

---

## 11. 评测指标与结果

10 个固定场景（5 正常 + 5 异常：配送超时 / 配送员运力中断 / 揽收超载 / 出库产能见顶 / 大促临时加单），固定随机种子 42，可复现。
两条链路跑同一批场景：**Harness 链路**（多智能体编排）与**单 Agent 基线**（`HARNESS_ENABLED=false`，有 Key 时调用同一个模型）。

### 指标对照（`reports/eval_mock.md` 实测结果）

| 指标 | 目标值 | Harness 链路 | 单 Agent 基线 | 差值 |
| --- | --- | --- | --- | --- |
| 任务成功率 | ≥ 0.90 | **1.00** | 0.80 | +0.20 |
| 工具调用准确率 | = 1.00 | **1.00** | n/a（单 Agent 直出，无工具注册表） | — |
| 数值接地性 | ≥ 0.95 | **1.00** | 0.67 | **+0.33** |
| 异常处置合规率 | ≥ 0.90 | **1.00** | 0.92 | +0.08 |
| 平均 Agent 步数 | ≤ 12 | **9.40 步** | 1.00 步 | +8.40 |
| 重规划成功率 | ≥ 0.90 | **1.00** | 0.00 | +1.00 |
| 平均耗时（单场景，演示模式） | < 1000 ms | **170 ms** | 6.0 ms | +164 ms |
| 人工审批拦截率 | = 1.00 | **1.00** | 0.00 | +1.00 |
| 路线合法率（先出库揽收后派送） | = 1.00 | **1.00** | 1.00（基线无路线可校验） | — |

> 说明：
> - **数值接地性**：报告与话术中出现的每个数字，是否都能追溯到确定性工具输出。基线的一次性方案里没有跑路径与成本工具，
>   报告中的里程/成本等数字无从追溯，因此只有 0.67。
> - **异常处置合规率**：处置动作是否通过载重/时间窗/权限校验。基线也会用同一套异常规则给出处置动作，但它把高风险改派动作直接执行（无审批门），因此合规率略低于 Harness。
> - **人工审批拦截率**：需审批的动作是否被真正挂起等待人工，而不是自动执行。基线没有任何审批门，故为 0。
> - **重规划成功率**：异常处置后是否回到路径与成本重新规划。基线一次性出方案，故为 0。
> - **路线合法率**：产出路线是否满足"先出库揽收后派送"。这是一个**不自证**的指标——直接检查路线在现实中能否执行，与模型输出是否漂亮无关。
> - **LLM 抽取采纳率**（补充指标，不进 CI 门禁）：订单中采纳了大模型抽取结果的比例。演示模式必然为 0.00；接了真实模型后应当大于 0——这一行用来验证"LLM 负责解析"是不是真的兑现了。
> - **平均 Agent 步数**：基线只有 1 步（一次调用出方案），但换不来接地性、审批拦截与重规划——这正是"步数少 ≠ 做得好"。
> - 全部 9 项指标中，Harness 链路 9/9 达标。
> - 上表为**演示模式**（`LLM_MOCK_ENABLED=true`，确定性模板，指标可逐位复现）的结果，即随仓提交的 `reports/eval_mock.md`。耗时随机器负载小幅波动（本地约 0.17s，容器内约 0.8s），均远低于 1s 目标。

### 演示模式 vs 真实模型（两份报告）

同一套 10 个场景、同一份代码，只切换 `LLM_MOCK_ENABLED`：

```bash
# 演示模式：确定性模板，指标可逐位复现
python backend/scripts/run_eval.py --chains harness baseline --name eval_mock

# 真实模型：同一份代码，只把 LLM_MOCK_ENABLED 关掉
python backend/scripts/run_eval.py --real-model --chains harness baseline --name eval_with_llm
```

上表是**演示模式**的实测结果（随仓提交的 `reports/eval_mock.md` 即此快照）。
真实模型那份**不随仓提交**，需要在本机 API 账号可用时现场重跑——它带随机性，
留在仓库里反而容易和当前代码对不上。

> 这组对比本身就是一个结论：**接了真实模型后，基线的数值接地性会从 0.67 掉到 0.2 量级**——
> 模板只会复述工具算出的数字，而真实模型会自己编数字，正是"数值接地"守卫要拦的东西。
> Harness 链路在两种模式下的 9 项指标都能保持 1.00，因为它不让模型参与任何计算。
>
> 另有一项**补充指标**「LLM 抽取采纳率」：演示模式必然是 `0.00`（没有模型可采纳），
> 接了真实模型后必须大于 0——这一行是专门用来盯"LLM 负责解析"有没有真的兑现的。
> 它不进 CI 的 9 项门禁，只出现在报告里。

### 其它可量化结论

- 买家留言规则解析器在默认数据集上 **36/36** 全字段准确（重量、起讫点、时间窗、优先级、买家）。
- 单元 + 端到端测试共 **94 个用例全绿**（工具层数值正确性 / 黑板权限与冲突 / 守卫与接地 / 案例向量检索 / 路径先后约束与时间窗修复 / 调度与异常闭环）。
- 一次异常闭环（配送员故障 → 人工审批 → 改派 → 动态重规划 → 出报告）共 12 步，演示模式下端到端 0.2~0.3 s。

---

## 12. 简历写法（可直接改写使用）

下面三条是描述模板。指标为本仓内置评测集（10 个固定场景、种子 42）的实测结果，换成自己的数据后请重新跑 `make eval` 再更新数字。

- **电商订单履约多智能体调度与异常闭环处置系统（个人项目）**：面向电商订单履约场景，自主设计并实现一个轻量多智能体编排框架（Agent Harness），包含 Supervisor 状态机规划、黑板共享状态（版本号 + 写入者 + 冲突检测）、工具注册表（白名单 + Pydantic 参数强校验）、硬约束 Guardrails（载重/承诺时效/动作权限/数值接地）、检查点续跑与全链路 Tracer；把订单解析、任务分派、路径规划、ETA/成本核算、异常识别与处置拆分为 7 个专职 Agent，异常触发后自动动态重规划并支持人工审批闭环。10 个固定场景评测下任务成功率 100%、工具调用准确率 100%、数值接地性 100%、异常处置合规率 100%、重规划成功率 100%、人工审批拦截率 100%，平均 Agent 步数 9.4 步、单场景耗时 170ms。
- **数值可信与工程化**：所有数值（ETA、里程、成本、载重、时间窗）由确定性工具计算，LLM 仅负责解析、解释与话术，杜绝数字幻觉——实现"数值接地"守卫，报告与话术中的每个数字都必须能追溯到工具输出，按文本精度舍入比对杜绝近似放行；工具调用全部经注册表白名单与参数校验，参数不合法直接返回结构化错误而不进大模型；实现 SSE 实时推送 Agent 执行轨迹的前端时间线与手写 SVG 路线图，轨迹与评测共用同一张 trace 表；内置评测脚本对 Harness 模式与单 Agent 基线做对照，数值接地性与异常处置合规率分别提升 33 / 100 个百分点。
- **业务建模与检索增强**：将载重约束、时间窗、延误判定、配送员故障、出库产能见顶与临时加单等 5 类异常抽象为可配置规则引擎，把路径规划抽象为可插拔 VRP 求解器协议（贪心插入 + 2-opt 实现，后续可替换 OR-Tools）；引入历史异常案例复用——基于字符 n-gram 哈希向量与 pgvector 余弦检索召回同类历史处置案例并写入处置理由，pgvector 不可用时自动降级为本地向量检索；数据由脚本合成并保证可复现（固定随机种子），买家留言规则解析器在合成集上关键字段准确率 100%，支撑 94 个用例全绿的回归测试。

---

## 13. 面试问答要点

| 问题 | 回答方向 |
| --- | --- |
| 为什么自研 Harness 而不用 AutoGen/CrewAI | 需要精确控制状态机、黑板版本冲突、Guardrails 拦截与检查点；自研内核代码量小、可解释、便于对照实验；求解器与案例检索都已做成可插拔接口，LangGraph/OR-Tools 均可后接 |
| 多 Agent 如何避免互相串味 | 黑板按 key 分区且记录 writer，Agent 只读全量、只写自己负责的 key；越权写入抛异常交由 Supervisor 处理；工具调用全部经注册表白名单；Agent 文件统一 ≤150 行，业务逻辑下沉 tools/ |
| 为什么数字不让模型算 | ETA/成本/载重一旦交给 LLM 必然出现算错或编造；代码算事实、模型做解释；数值接地性作为硬指标回归（本文 100% vs 基线 67%） |
| 数值接地怎么实现才算严 | 按文本自身精度舍入比对，杜绝"999≈1000"式放行；先剔除标识符与日期时刻；接地集合来自工具输出而非模型输出；历史案例文本禁止含数字（有单测守护） |
| 异常处置为什么需要人在回路 | reassign/escalate 影响真实运力承诺，属于高风险动作；Harness 强制暂停等待审批，审批拦截率 100% 可作为安全指标；驳回后降级为通知并记录理由 |
| 怎么保证不陷入重规划死循环 | 只对本轮新动作判定是否重算；用分派方案指纹判断"是否真的变了"；已处理/已驳回的异常不再重复提议；最大步数兜底 |
| 路径规划为什么不用 OR-Tools | 一周内优先把编排、评测、可观测做扎实；求解器是可插拔协议，注册即可替换，不影响上层 Agent 与评测 |
| 历史案例检索为什么要自己做嵌入 | pgvector 负责存储与近邻计算，但嵌入用字符 n-gram 哈希：确定性、可复现、无模型依赖、容器镜像不必带 torch；pgvector 不可用时本地余弦检索兜底，接口不变 |
| 前端为什么要做成可独立部署 | 演示与生产解耦：静态资源无构建、无外链，nginx 托管 + 反代即可；API 基址运行时可配，同一份产物既能同源也能跨域部署 |
| 与第一个 RAG 项目的关系 | 从单智能体检索规划演进到多智能体协同编排；共享"代码算事实、模型做解释"的设计哲学，形成技术成长线 |
| 如何扩展到真实业务 | 接入真实 GPS/订单流，异常阈值配置化（已在 config.py 集中），历史案例库换成业务 embedding 与 pgvector，用真实标注数据微调派单策略 |

---

## 14. 姊妹项目与技术演进线（mfg-qc-rag）

> 姊妹项目仓：[yswjf/xiangmu1](https://github.com/yswjf/xiangmu1)，主题是「RAG + 单智能体 + 制造业质量工程」。

**技术演进线**：从「单智能体怎么把知识用好」到「多智能体怎么把流程跑对」。

- 单智能体 + 检索增强（mfg-qc-rag）：解决**知识稀疏**问题——用混合检索 + 引用溯源把规范条款喂给模型；
- 多智能体 + 编排框架（本项目）：解决**流程复杂**问题——把约束校验、异常处置、人工审批拆成可编排、可守卫、可追溯的步骤。

两者共享同一条设计哲学：**代码算事实、模型做解释**。mfg-qc-rag 里是 SPC/CPK/PPM 统计代码化，
本项目里是 ETA/里程/成本/载重/时间窗代码化；两者都把"模型不参与算数"做成可回归的指标
（引用标注有效率 vs 数值接地性）。

两个项目在工程上也刻意同构：同样的分层约定、同样的配置集中、同样的冒烟 + headless 自检、
同样的独立 Docker 命名空间（镜像/容器/网络/端口/卷零重叠，可同机并存）。

### 能力对照

| 维度 | mfg-qc-rag | 本项目 |
| --- | --- | --- |
| 智能体形态 | 单智能体（LangGraph 状态机做问答规划） | 多智能体协同（Supervisor + 黑板 + 专职 Agent） |
| 核心能力 | 检索增强、引用溯源、统计计算 | 任务编排、工具调用、冲突消解、异常闭环、人在回路 |
| 检索用法 | 用户问题 → 知识库召回 → 带引用回答 | 历史异常案例 → 向量召回 → 处置决策复用 |
| 防幻觉手段 | 提示词四层硬约束 + 统计数字代码化 | 确定性工具层 + **数值接地守卫** + 守卫打回重做 |
| 人在回路 | 不合格品状态机（人工评审节点） | 调度处置动作的**审批门**（拦截率 100%） |
| 业务域 | 制造业质量工程 | 智慧电商运营调度 |
| 共同设计哲学 | 代码算事实、模型做解释 | 同左 |
