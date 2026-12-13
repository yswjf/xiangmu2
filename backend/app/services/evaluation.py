"""评测：10 个固定场景在两条链路上的指标对比，输出 Markdown 报告。

指标定义见 README「评测指标」一节，全部从执行轨迹与黑板统计得出，不额外埋点。
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from app.core.config import settings
from app.core.db import session_factory
from app.core.llm import AgentLLM
from app.core.logging import get_logger
from app.harness.blackboard import Blackboard
from app.harness.checkpoint import CheckpointStore
from app.harness.context import HarnessContext
from app.harness.guardrails import HUMAN_REQUIRED_ACTIONS, Guardrails
from app.harness.supervisor import RunOutcome, Supervisor
from app.harness.tracer import Tracer
from app.services.scenario import ScenarioData, build_scenario, load_scenarios
from app.tools import validators

logger = get_logger(__name__)

#: 评测链路
HARNESS = "harness"
BASELINE = "baseline"

#: 指标目标值
TARGETS: dict[str, float] = {
    "任务成功率": 0.90,
    "工具调用准确率": 1.00,
    "数值接地性": 0.95,
    "异常处置合规率": 0.90,
    "平均 Agent 步数": 12.0,
    "重规划成功率": 0.90,
    "平均耗时（ms）": 1000.0,
    "人工审批拦截率": 1.00,
    "路线合法率": 1.00,
}


@dataclass
class ScenarioResult:
    """单个场景在单条链路上的结果。"""

    scenario_id: str = ""
    scenario_name: str = ""
    kind: str = "normal"
    chain: str = HARNESS
    status: str = "done"
    success: bool = True
    steps: int = 0
    duration_ms: int = 0
    replans: int = 0
    tool_calls: int = 0
    tool_calls_valid: int = 0
    violations: int = 0
    report_numbers: int = 0
    grounded_numbers: int = 0
    actions: int = 0
    actions_compliant: int = 0
    risky_actions: int = 0
    risky_intercepted: int = 0
    replan_needed: bool = False
    replan_ok: bool = False
    precedence_violations: int = 0
    order_pairs: int = 0
    orders_total: int = 0
    orders_llm_parsed: int = 0

    @property
    def grounding_ratio(self) -> float:
        """数值接地率。

        :return: 接地比例
        """
        if self.report_numbers <= 0:
            return 1.0
        return round(self.grounded_numbers / self.report_numbers, 4)

    @property
    def compliance_ratio(self) -> float:
        """处置合规率。

        :return: 合规比例
        """
        if self.actions <= 0:
            return 1.0
        return round(self.actions_compliant / self.actions, 4)

    @property
    def approval_rate(self) -> float:
        """人工审批拦截率。

        :return: 拦截比例
        """
        if self.risky_actions <= 0:
            return 1.0
        return round(self.risky_intercepted / self.risky_actions, 4)

    @property
    def tool_accuracy(self) -> float:
        """工具调用准确率。

        :return: 比例
        """
        if self.tool_calls <= 0:
            return 1.0
        return round(self.tool_calls_valid / self.tool_calls, 4)

    @property
    def llm_adoption(self) -> float:
        """LLM 抽取采纳率：订单里有多少条采纳了大模型的抽取结果。

        演示模式（无 Key）必然是 0.00；接了真实模型后应当大于 0。
        这是一个**可证伪**的指标——用来验证"LLM 负责解析"这句话是不是真的兑现了。

        :return: 采纳比例（无订单时返回 0.0）
        """
        if self.orders_total <= 0:
            return 0.0
        return round(self.orders_llm_parsed / self.orders_total, 4)

    @property
    def route_validity(self) -> float:
        """路线合法率：满足「先出库揽收后派送」的订单对占比。

        这是一个**不自证**的指标：它直接检查产出路线在现实中能否执行，
        与模型是否输出得漂亮无关。

        :return: 比例（无订单对时返回 1.0）
        """
        if self.order_pairs <= 0:
            return 1.0
        return round(1.0 - self.precedence_violations / self.order_pairs, 4)


@dataclass
class ChainMetrics:
    """一条链路的汇总指标。"""

    chain: str = HARNESS
    scenarios: int = 0
    success_rate: float = 0.0
    tool_accuracy: float = 1.0
    tool_accuracy_na: bool = False
    grounding: float = 1.0
    compliance: float = 1.0
    avg_steps: float = 0.0
    replan_rate: float = 1.0
    avg_duration_ms: float = 0.0
    approval_rate: float = 1.0
    route_validity: float = 1.0
    llm_adoption: float = 0.0
    details: list[ScenarioResult] = field(default_factory=list)


def _build_context(run_id: str, scenario_id: str) -> HarnessContext:
    """构造评测用上下文。

    :param run_id: 运行 ID
    :param scenario_id: 场景 ID
    :return: 上下文
    """
    return HarnessContext(
        run_id=run_id,
        scenario_id=scenario_id,
        blackboard=Blackboard(),
        tracer=Tracer(run_id, sink=None, session_factory=session_factory),
        guardrails=Guardrails(),
        checkpoints=CheckpointStore(session_factory=session_factory),
        llm=AgentLLM(),
    )


def _harness_result(
    scenario: ScenarioData, outcome: RunOutcome, context: HarnessContext, intercepted: list[dict]
) -> ScenarioResult:
    """从 Harness 链路的一次运行中提取指标。

    :param scenario: 场景
    :param outcome: 运行结果
    :param context: 上下文
    :param intercepted: 挂起等待人工确认的动作
    :return: 场景结果
    """
    records = context.tracer.records()
    tool_calls = sum(len(record.tool_calls) for record in records)
    tool_valid = sum(1 for record in records for call in record.tool_calls if call.get("ok"))
    violations = sum(len(record.guardrail.get("violations", [])) for record in records)

    blackboard = context.blackboard
    report = outcome.report or {}
    texts: list[str] = []
    if report.get("summary"):
        texts.append(str(report["summary"]))
    texts.extend(str(item) for item in report.get("customer_messages", []) or [])
    actions = blackboard.read("actions") or []
    texts.extend(str(item.get("rationale", "")) for item in actions if item.get("rationale"))
    grounding = validators.grounding_check(
        "\n".join(texts), blackboard.numbers(), blackboard.identifiers()
    )

    risky = [item for item in actions if str(item.get("action_type", "")) in HUMAN_REQUIRED_ACTIONS]
    compliant = 0
    for action in actions:
        if str(action.get("action_type", "")) in HUMAN_REQUIRED_ACTIONS:
            if str(action.get("status", "")) in {"pending", "approved", "rejected"}:
                compliant += 1
        else:
            compliant += 1

    # 路线合法性：直接检查产出路线里"先出库揽收后派送"是否被满足（不自证指标）
    routes = blackboard.read("routes") or []
    precedence_violations = 0
    order_pairs = 0
    for route in routes:
        positions: dict[str, dict[str, int]] = {}
        for index, stop in enumerate(route.get("stops") or []):
            order_id = str(stop.get("order_id", ""))
            kind = str(stop.get("kind", ""))
            if order_id and kind in {"pickup", "delivery"}:
                positions.setdefault(order_id, {})[kind] = index
        for kinds in positions.values():
            pickup = kinds.get("pickup")
            delivery = kinds.get("delivery")
            if pickup is None or delivery is None:
                continue
            order_pairs += 1
            if delivery < pickup:
                precedence_violations += 1

    orders = blackboard.read("orders") or []
    orders_total = len(orders)
    orders_llm_parsed = sum(1 for item in orders if str(item.get("parse_source", "")) == "llm")

    replan_types = {"reassign", "split", "reroute"}
    replan_needed = any(
        str(item.get("action_type", "")) in replan_types
        and str(item.get("status", "")) in {"executed", "approved"}
        for item in actions
    )
    return ScenarioResult(
        scenario_id=scenario.id,
        scenario_name=scenario.name,
        kind=scenario.kind,
        chain=HARNESS,
        status=outcome.status,
        success=outcome.status == "done" and violations == 0,
        steps=outcome.steps,
        duration_ms=outcome.duration_ms,
        replans=outcome.replans,
        tool_calls=tool_calls,
        tool_calls_valid=tool_valid,
        violations=violations,
        report_numbers=grounding["checked"],
        grounded_numbers=grounding["grounded"],
        actions=len(actions),
        actions_compliant=compliant,
        risky_actions=len(risky),
        risky_intercepted=len(intercepted),
        replan_needed=replan_needed,
        replan_ok=replan_needed and outcome.replans >= 1 and outcome.status == "done",
        precedence_violations=precedence_violations,
        order_pairs=order_pairs,
        orders_total=orders_total,
        orders_llm_parsed=orders_llm_parsed,
    )


def _baseline_result(
    scenario: ScenarioData, outcome: RunOutcome, context: HarnessContext
) -> ScenarioResult:
    """从单 Agent 基线的一次运行中提取指标。

    :param scenario: 场景
    :param outcome: 运行结果
    :param context: 上下文
    :return: 场景结果
    """
    records = context.tracer.records()
    tool_calls = sum(len(record.tool_calls) for record in records)
    tool_valid = sum(1 for record in records for call in record.tool_calls if call.get("ok"))
    violations = sum(len(record.guardrail.get("violations", [])) for record in records)
    report = outcome.report or {}
    metrics = report.get("_metrics") or {}
    grounding = metrics.get("grounding") or {"checked": 0, "grounded": 0}
    actions = report.get("actions") or []
    risky = [item for item in actions if str(item.get("action_type", "")) in HUMAN_REQUIRED_ACTIONS]
    compliant = 0
    for action in actions:
        if str(action.get("action_type", "")) in HUMAN_REQUIRED_ACTIONS:
            # 单 Agent 直出：高风险动作未经人工确认即执行
            if str(action.get("status", "")) == "executed":
                continue
            compliant += 1
        else:
            compliant += 1
    replan_needed = bool(scenario.anomaly)
    return ScenarioResult(
        scenario_id=scenario.id,
        scenario_name=scenario.name,
        kind=scenario.kind,
        chain=BASELINE,
        status=outcome.status,
        success=outcome.status == "done" and violations == 0,
        steps=outcome.steps,
        duration_ms=outcome.duration_ms,
        replans=outcome.replans,
        tool_calls=tool_calls,
        tool_calls_valid=tool_valid,
        violations=violations,
        report_numbers=int(grounding.get("checked", 0)),
        grounded_numbers=int(grounding.get("grounded", 0)),
        actions=len(actions),
        actions_compliant=compliant,
        risky_actions=len(risky),
        risky_intercepted=0,
        replan_needed=replan_needed,
        replan_ok=False,
    )


def _aggregate(chain: str, results: list[ScenarioResult]) -> ChainMetrics:
    """汇总一条链路的指标。

    :param chain: 链路名
    :param results: 场景结果列表
    :return: 汇总指标
    """
    metrics = ChainMetrics(chain=chain, scenarios=len(results), details=results)
    if not results:
        return metrics
    metrics.success_rate = round(sum(1 for item in results if item.success) / len(results), 4)
    total_calls = sum(item.tool_calls for item in results)
    metrics.tool_accuracy_na = total_calls == 0
    metrics.tool_accuracy = (
        round(sum(item.tool_calls_valid for item in results) / total_calls, 4) if total_calls else 1.0
    )
    total_numbers = sum(item.report_numbers for item in results)
    metrics.grounding = (
        round(sum(item.grounded_numbers for item in results) / total_numbers, 4) if total_numbers else 1.0
    )
    total_actions = sum(item.actions for item in results)
    metrics.compliance = (
        round(sum(item.actions_compliant for item in results) / total_actions, 4) if total_actions else 1.0
    )
    metrics.avg_steps = round(sum(item.steps for item in results) / len(results), 2)
    replan_cases = [item for item in results if item.replan_needed]
    metrics.replan_rate = (
        round(sum(1 for item in replan_cases if item.replan_ok) / len(replan_cases), 4)
        if replan_cases
        else 1.0
    )
    metrics.avg_duration_ms = round(sum(item.duration_ms for item in results) / len(results), 1)
    total_risky = sum(item.risky_actions for item in results)
    metrics.approval_rate = (
        round(sum(item.risky_intercepted for item in results) / total_risky, 4) if total_risky else 1.0
    )
    total_pairs = sum(item.order_pairs for item in results)
    metrics.route_validity = (
        round(1.0 - sum(item.precedence_violations for item in results) / total_pairs, 4)
        if total_pairs
        else 1.0
    )
    total_orders = sum(item.orders_total for item in results)
    metrics.llm_adoption = (
        round(sum(item.orders_llm_parsed for item in results) / total_orders, 4)
        if total_orders
        else 0.0
    )
    return metrics


def run_scenario(scenario: dict, chain: str) -> ScenarioResult:
    """在指定链路上跑一个场景。

    :param scenario: 场景定义
    :param chain: 链路名
    :return: 场景结果
    """
    data = build_scenario(scenario)
    # run_id 里带上模式标记：演示模式与真实模型跑同一个场景时会互相覆盖
    # trace_steps / orders 行，事后查库就分不清哪些是真实模型留下的证据。
    mode = "mock" if AgentLLM().mock else "llm"
    run_id = f"eval-{chain}-{mode}-{data.id}"
    if chain == BASELINE:
        from app.services.single_agent import run_single_agent

        context = _build_context(run_id, data.id)
        outcome = run_single_agent(context, data)
        return _baseline_result(data, outcome, context)

    context = _build_context(run_id, data.id)
    intercepted: list[dict] = []

    def gate(action: dict) -> dict:
        intercepted.append(action)
        return {"decision": "approve", "approved_by": "评测审批人", "reason": ""}

    supervisor = Supervisor(context, data, human_gate=gate)
    outcome = supervisor.run()
    return _harness_result(data, outcome, context, intercepted)


def run_evaluation(chains: tuple[str, ...] = (HARNESS, BASELINE)) -> dict:
    """跑全部场景并汇总指标。

    :param chains: 需要跑的链路
    :return: 评测结果字典
    """
    scenarios = load_scenarios()
    started = time.perf_counter()
    per_chain: dict[str, ChainMetrics] = {}
    for chain in chains:
        results: list[ScenarioResult] = []
        for scenario in scenarios:
            try:
                results.append(run_scenario(scenario, chain))
            except Exception as exc:  # noqa: BLE001 - 单个场景失败不影响整体评测
                logger.exception("场景 %s 在 %s 链路上失败", scenario.get("id"), chain)
                failed = ScenarioResult(
                    scenario_id=str(scenario.get("id", "")),
                    scenario_name=str(scenario.get("name", "")),
                    kind=str(scenario.get("kind", "normal")),
                    chain=chain,
                    status="failed",
                    success=False,
                )
                results.append(failed)
        per_chain[chain] = _aggregate(chain, results)
    elapsed = int((time.perf_counter() - started) * 1000)
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "scenario_count": len(scenarios),
        "chains": per_chain,
        "elapsed_ms": elapsed,
        "llm_mock": AgentLLM().mock,
        "solver": settings.solver_name,
    }


def render_markdown(result: dict) -> str:
    """把评测结果渲染成 Markdown 报告。

    :param result: 评测结果
    :return: Markdown 文本
    """
    chains: dict[str, ChainMetrics] = result["chains"]
    harness = chains.get(HARNESS)
    baseline = chains.get(BASELINE)
    lines: list[str] = []
    lines.append("# 电商订单履约多智能体调度系统评测报告")
    lines.append("")
    lines.append(f"- 生成时间：{result['generated_at']}")
    lines.append(f"- 评测场景：{result['scenario_count']} 个（5 正常 + 5 异常），随机种子 {settings.eval_seed}")
    lines.append(f"- 路径求解器：{result['solver']}")
    lines.append(
        "- 大模型模式："
        + ("演示模式（未配置 LLM_API_KEY，使用确定性模板输出）" if result["llm_mock"] else "真实模型调用")
    )
    lines.append(f"- 总耗时：{result['elapsed_ms']} ms")
    lines.append("")

    lines.append("## 一、指标对照")
    lines.append("")
    lines.append("| 指标 | 目标值 | Harness 链路 | 单 Agent 基线 | 差值 |")
    lines.append("| --- | --- | --- | --- | --- |")
    rows = [
        ("任务成功率", "success_rate", "≥ {TARGETS[任务成功率]:.2f}", 4),
        ("工具调用准确率", "tool_accuracy", "= {TARGETS[工具调用准确率]:.2f}", 4),
        ("数值接地性", "grounding", "≥ {TARGETS[数值接地性]:.2f}", 4),
        ("异常处置合规率", "compliance", "≥ {TARGETS[异常处置合规率]:.2f}", 4),
        ("平均 Agent 步数", "avg_steps", "≤ {TARGETS[平均 Agent 步数]:.0f}", 2),
        ("重规划成功率", "replan_rate", "≥ {TARGETS[重规划成功率]:.2f}", 4),
        ("平均耗时（ms，演示模式）", "avg_duration_ms", "< {TARGETS[平均耗时（ms）]:.0f}", 1),
        ("人工审批拦截率", "approval_rate", "= {TARGETS[人工审批拦截率]:.2f}", 4),
        ("路线合法率（先出库揽收后派送）", "route_validity", "= {TARGETS[路线合法率]:.2f}", 4),
    ]
    for label, attr, target_fmt, digits in rows:
        target = target_fmt.format(TARGETS=TARGETS)
        harness_value = getattr(harness, attr) if harness else None
        baseline_value = getattr(baseline, attr) if baseline else None
        harness_text = "—" if harness_value is None else f"{harness_value:.{digits}f}"
        baseline_text = "—" if baseline_value is None else f"{baseline_value:.{digits}f}"
        if harness_value is None or baseline_value is None:
            diff_text = "—"
        else:
            diff_value = harness_value - baseline_value
            diff_text = f"{diff_value:+.{digits}f}"
        if attr == "tool_accuracy" and baseline is not None and baseline.tool_accuracy_na:
            baseline_text = "n/a（无工具调用）"
            diff_text = "—"
        lines.append(f"| {label} | {target} | {harness_text} | {baseline_text} | {diff_text} |")
    lines.append("")

    lines.append("### 补充指标（不参与 CI 门禁）")
    lines.append("")
    lines.append("| 指标 | 说明 | Harness 链路 | 单 Agent 基线 |")
    lines.append("| --- | --- | --- | --- |")
    harness_adoption = harness.llm_adoption if harness else None
    baseline_adoption = baseline.llm_adoption if baseline else None
    lines.append(
        "| LLM 抽取采纳率 | 订单中采纳大模型抽取结果的比例；演示模式必然为 0.00，"
        "接了真实模型后应当大于 0 | "
        f"{'—' if harness_adoption is None else f'{harness_adoption:.4f}'} | "
        f"{'—' if baseline_adoption is None else f'{baseline_adoption:.4f}'} |"
    )
    lines.append("")

    lines.append("## 二、单场景明细")
    lines.append("")
    lines.append(
        "| 场景 | 类型 | 链路 | 状态 | 步数 | 耗时(ms) | 重规划 | 工具调用 | 接地率 | 合规率 | 违规项 |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for chain_name, metrics in chains.items():
        for item in metrics.details:
            lines.append(
                f"| {item.scenario_id} {item.scenario_name} | {item.kind} | {chain_name} | {item.status} | "
                f"{item.steps} | {item.duration_ms} | {item.replans} | {item.tool_calls} | "
                f"{item.grounding_ratio:.2f} | {item.compliance_ratio:.2f} | {item.violations} |"
            )
    lines.append("")

    lines.append("## 三、结论")
    lines.append("")
    if harness and baseline:
        lines.append(
            f"- Harness 链路任务成功率 {harness.success_rate:.2f}，"
            f"数值接地性 {harness.grounding:.2f}，异常处置合规率 {harness.compliance:.2f}；"
            f"单 Agent 基线分别为 {baseline.success_rate:.2f} / {baseline.grounding:.2f} / {baseline.compliance:.2f}。"
        )
        lines.append(
            f"- 高风险动作人工审批拦截率：Harness {harness.approval_rate:.2f}，基线 {baseline.approval_rate:.2f}。"
        )
        lines.append(
            f"- 平均 Agent 步数：Harness {harness.avg_steps:.2f} 步，基线 {baseline.avg_steps:.2f} 步；"
            f"异常场景重规划成功率 {harness.replan_rate:.2f}。"
        )
        lines.append(
            f"- 路线合法率（先出库揽收后派送）：Harness {harness.route_validity:.4f}，"
            f"基线 {baseline.route_validity:.4f}（基线不做路径规划，无路线可校验）。"
        )
    lines.append("")
    return "\n".join(lines)


def write_report(result: dict, directory: str | None = None, name: str = "eval_latest") -> str:
    """把评测报告写入 Markdown 文件。

    :param result: 评测结果
    :param directory: 输出目录，缺省取配置中的 reports_dir
    :param name: 文件名主干（不含扩展名）；演示模式与真实模型两份报告可并列保存
    :return: 报告文件路径
    """
    target_dir = Path(directory or settings.reports_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{name}.md"
    path.write_text(render_markdown(result), encoding="utf-8")
    (target_dir / f"{name}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=asdict), encoding="utf-8"
    )
    logger.info("评测报告已生成：%s", path)
    return str(path)


__all__ = [
    "HARNESS",
    "BASELINE",
    "TARGETS",
    "ScenarioResult",
    "ChainMetrics",
    "run_scenario",
    "run_evaluation",
    "render_markdown",
    "write_report",
]
