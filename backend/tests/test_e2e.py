"""端到端测试：进程内跑完整调度与异常闭环（不依赖 HTTP 与真实模型）。"""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.llm import AgentLLM
from app.harness.blackboard import Blackboard
from app.harness.checkpoint import CheckpointStore
from app.harness.context import HarnessContext
from app.harness.guardrails import Guardrails
from app.harness.supervisor import Supervisor
from app.harness.tracer import Tracer
from app.models import Base
from app.services.scenario import build_scenario, load_default_scenario
from app.tools import validators


def _make_session_factory(tmp_path: Path):
    """基于临时文件创建会话工厂。

    :param tmp_path: 临时目录
    :return: 会话工厂
    """
    engine = create_engine(
        f"sqlite:///{tmp_path / 'e2e_test.db'}", future=True, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def _make_context(run_id: str, factory) -> HarnessContext:
    """构造测试用上下文。

    :param run_id: 运行 ID
    :param factory: 会话工厂
    :return: 上下文
    """
    return HarnessContext(
        run_id=run_id,
        scenario_id="test",
        blackboard=Blackboard(),
        tracer=Tracer(run_id, sink=None, session_factory=factory),
        guardrails=Guardrails(),
        checkpoints=CheckpointStore(session_factory=factory),
        llm=AgentLLM(),
    )


def _normal_scenario():
    """构造一个无异常的固定场景。

    :return: 场景数据
    """
    return build_scenario(
        {
            "id": "T-NORMAL",
            "name": "端到端正常场景",
            "kind": "normal",
            "seed": 4242,
            "config": {"order_count": 18, "courier_count": 6, "anomaly": None},
        }
    )


def _breakdown_scenario():
    """构造一个注入配送员故障的场景。

    :return: 场景数据
    """
    return build_scenario(
        {
            "id": "T-BREAKDOWN",
            "name": "端到端故障场景",
            "kind": "anomaly",
            "seed": 4243,
            "config": {
                "order_count": 18,
                "courier_count": 6,
                "anomaly": {"type": "courier_breakdown", "target": "C02", "params": {}},
            },
        }
    )


# ---------- 正常调度 ----------


def test_normal_dispatch_completes(tmp_path):
    """无异常调度应跑通并产出报告。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-normal", factory)
    supervisor = Supervisor(context, _normal_scenario())
    outcome = supervisor.run()

    assert outcome.status == "done"
    assert outcome.error == ""
    assert outcome.report
    overview = outcome.report["overview"]
    assert overview["assigned_count"] > 0
    assert overview["total_distance_km"] > 0
    assert overview["total_cost"] > 0


def test_trace_contains_all_agents(tmp_path):
    """轨迹里应出现场景揽收与各专职 Agent。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-trace", factory)
    Supervisor(context, _normal_scenario()).run()

    agents = [record.agent for record in context.tracer.records()]
    for name in (
        "scenario_loader",
        "order_parser",
        "dispatcher",
        "router",
        "eta_estimator",
        "anomaly_detector",
        "reporter",
    ):
        assert name in agents, f"轨迹缺少 {name}"


def test_resolver_runs_when_anomaly_detected(tmp_path):
    """出现异常时 Resolver 必须参与处置。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-trace-anomaly", factory)

    def gate(action: dict) -> dict:
        return {"decision": "approve", "approved_by": "测试审批人", "reason": ""}

    Supervisor(context, _breakdown_scenario(), human_gate=gate).run()
    agents = [record.agent for record in context.tracer.records()]
    assert "anomaly_detector" in agents
    assert "resolver" in agents


def test_normal_dispatch_stays_within_step_budget(tmp_path):
    """正常调度应在 12 步以内完成（SPEC 目标）。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-steps", factory)
    outcome = Supervisor(context, _normal_scenario()).run()
    assert outcome.steps <= 12


def test_report_numbers_are_grounded(tmp_path):
    """报告里的每个数字都必须能追溯到黑板中的工具输出。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-grounding", factory)
    outcome = Supervisor(context, _normal_scenario()).run()

    blackboard = context.blackboard
    result = validators.grounding_check(
        outcome.report.get("summary", ""), blackboard.numbers(), blackboard.identifiers()
    )
    assert result["ok"], f"报告出现无法接地的数字：{result['violations']}"
    assert result["checked"] > 0


def test_capacity_and_window_guardrails_pass(tmp_path):
    """分派与路线必须通过载重与时间窗守卫。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-guard", factory)
    Supervisor(context, _normal_scenario()).run()

    couriers = context.read("couriers") or []
    capacity = context.guardrails.check_capacity(context.read("assignments") or [], couriers)
    assert capacity.ok, capacity.violations

    window = context.guardrails.check_window(context.read("routes") or [])
    assert window.ok, window.violations


def test_tool_calls_are_whitelisted(tmp_path):
    """所有工具调用都必须来自白名单且参数校验通过。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-tools", factory)
    Supervisor(context, _normal_scenario()).run()

    for record in context.tracer.records():
        for call in record.tool_calls:
            assert call["name"] in context.tools.names()
            assert call["ok"] is True


# ---------- 异常闭环 ----------


def test_breakdown_triggers_human_approval_and_replan(tmp_path):
    """配送员故障应挂起等待人工确认，批准后动态重规划并出报告。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-anomaly", factory)
    presented: list[dict] = []

    def gate(action: dict) -> dict:
        presented.append(action)
        return {"decision": "approve", "approved_by": "测试审批人", "reason": ""}

    outcome = Supervisor(context, _breakdown_scenario(), human_gate=gate).run()

    assert outcome.status == "done"
    assert presented, "没有出现需要人工确认的动作"
    assert presented[0]["action_type"] in {"reassign", "escalate"}
    assert presented[0]["status"] == "pending"
    assert outcome.replans >= 1, "批准后应触发动态重规划"

    actions = context.read("actions") or []
    approved = [item for item in actions if item.get("status") == "approved"]
    assert approved, "应存在已批准的动作"
    assert approved[0]["approved_by"] == "测试审批人"


def test_risky_action_is_not_executed_automatically(tmp_path):
    """高风险动作不得自动执行。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-risk", factory)
    presented: list[dict] = []

    def gate(action: dict) -> dict:
        presented.append(action)
        assert action["status"] == "pending"
        return {"decision": "approve", "approved_by": "测试审批人", "reason": ""}

    Supervisor(context, _breakdown_scenario(), human_gate=gate).run()
    for action in context.read("actions") or []:
        if action.get("action_type") in {"reassign", "escalate"}:
            assert action.get("status") in {"pending", "approved", "rejected"}


def test_rejected_action_falls_back_to_notify(tmp_path):
    """人工驳回后 Resolver 改为通知买家，不重复提议原方案。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-reject", factory)

    def gate(action: dict) -> dict:
        return {"decision": "reject", "approved_by": "测试审批人", "reason": "运力不足"}

    outcome = Supervisor(context, _breakdown_scenario(), human_gate=gate).run()
    assert outcome.status == "done"

    actions = context.read("actions") or []
    rejected = [item for item in actions if item.get("status") == "rejected"]
    assert rejected, "应记录被驳回的动作"
    assert any(item.get("action_type") == "notify" for item in actions)


def test_checkpoint_allows_resume(tmp_path):
    """每步都应写入检查点，可据此恢复。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-ckpt", factory)
    Supervisor(context, _normal_scenario()).run()

    store = CheckpointStore(session_factory=factory)
    latest = store.latest("run-ckpt")
    assert latest is not None
    assert latest.state
    assert "orders" in latest.blackboard

    restored = Blackboard()
    restored.restore(latest.blackboard)
    assert restored.read("orders")


def test_default_scenario_orders_are_parsed_accurately():
    """规则解析器对默认数据集的关键字段应当完全准确。"""
    scenario = load_default_scenario()
    truth = {str(item["id"]): item for item in scenario.orders}
    from app.tools import parser

    parsed = parser.parse_orders(scenario.orders, scenario.nodes())
    assert len(parsed) == len(truth)
    for item in parsed:
        expected = truth[item["id"]]
        assert item["weight_kg"] == pytest.approx(expected["weight_kg"])
        assert item["fulfillment_node"] == expected["fulfillment_node"]
        assert item["delivery_node"] == expected["delivery_node"]
        assert item["tw_end"] == pytest.approx(expected["tw_end"])
        assert item["priority"] == expected["priority"]
        assert item["customer"] == expected["customer"]


def test_customer_message_is_a_message_not_an_instruction(tmp_path):
    """买家通知话术必须是成品文案，不能是给模型的指令。

    这条守护一个曾经出现过的真实回归：把"让模型解释"抽成基类方法后，
    演示模式把**用户消息**当成了降级文案直接返回，界面上的"买家通知话术"
    卡片显示的是"异常类型 courier_breakdown，买家 王女士，请写一条通知话术。"
    ——一句指令。之所以没被数值接地守卫发现，是因为那句话里没有任何数字。
    """
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-copy", factory)

    def gate(action: dict) -> dict:
        return {"decision": "approve", "approved_by": "测试审批人", "reason": ""}

    Supervisor(context, _breakdown_scenario(), human_gate=gate).run()

    actions = context.read("actions") or []
    messages = [str(item.get("customer_message", "")) for item in actions]
    messages = [item for item in messages if item]
    assert messages, "异常场景应生成买家通知话术"
    for message in messages:
        assert "请写一条通知话术" not in message, message
        assert "异常类型" not in message, message
        assert "您好" in message, message
        # 成品话术里应带上订单号与配送员编号，说明确实引用了业务数据
        assert "SO-" in message, message


def test_resolver_rationale_is_not_an_instruction(tmp_path):
    """处置理由同样不能退化成给模型的指令。"""
    factory = _make_session_factory(tmp_path)
    context = _make_context("run-rationale", factory)

    def gate(action: dict) -> dict:
        return {"decision": "approve", "approved_by": "测试审批人", "reason": ""}

    Supervisor(context, _breakdown_scenario(), human_gate=gate).run()

    for action in context.read("actions") or []:
        rationale = str(action.get("rationale", ""))
        if not rationale:
            continue
        assert "请润色以下理由" not in rationale, rationale
        assert "处置参数" not in rationale, rationale
