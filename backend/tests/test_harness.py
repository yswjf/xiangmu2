"""Harness 内核单元测试：黑板、守卫、检查点、追踪器。"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.harness.blackboard import (
    Blackboard,
    BlackboardConflict,
    WritePermissionError,
)
from app.harness.checkpoint import CheckpointStore
from app.harness.guardrails import Guardrails
from app.harness.tracer import Tracer
from app.models import Base


def _make_session_factory(tmp_path: Path):
    """基于临时文件创建会话工厂（测试不污染正式库）。

    :param tmp_path: 临时目录
    :return: 会话工厂
    """
    engine = create_engine(
        f"sqlite:///{tmp_path / 'harness_test.db'}", future=True, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


# ---------- 黑板 ----------


def test_blackboard_write_and_read():
    board = Blackboard()
    version = board.write("orders", [{"id": "SO-0001"}], "order_parser")
    assert version == 1
    assert board.read("orders")[0]["id"] == "SO-0001"
    assert board.has("orders") is True
    assert board.version("orders") == 1


def test_blackboard_rejects_unauthorized_write():
    board = Blackboard()
    with pytest.raises(WritePermissionError):
        board.write("orders", [], "dispatcher")


def test_blackboard_rejects_unknown_key():
    board = Blackboard()
    with pytest.raises(WritePermissionError):
        board.write("not_registered", 1, "dispatcher")


def test_blackboard_detects_version_conflict():
    board = Blackboard()
    board.write("orders", [], "order_parser")
    with pytest.raises(BlackboardConflict):
        board.write("orders", [], "order_parser", expected_version=99)


def test_blackboard_snapshot_restore_roundtrip():
    board = Blackboard()
    board.write("couriers", [{"id": "C01"}], "scenario_loader")
    board.write("orders", [{"id": "SO-0001"}], "order_parser")
    snapshot = board.snapshot()

    restored = Blackboard()
    restored.restore(snapshot)
    assert restored.read("orders") == [{"id": "SO-0001"}]
    assert restored.version("orders") == 1


def test_blackboard_numbers_and_identifiers():
    board = Blackboard()
    board.write(
        "estimates",
        [{"courier_id": "C01", "total_distance_km": 120.5, "stops": [{"arrival_hour": 9.25}]}],
        "eta_estimator",
    )
    board.write("orders", [{"id": "SO-0001", "fulfillment_node": "N03"}], "order_parser")
    numbers = board.numbers()
    assert 120.5 in numbers
    assert 9.25 in numbers
    identifiers = board.identifiers()
    assert "C01" in identifiers
    assert "SO-0001" in identifiers
    assert "N03" in identifiers


# ---------- Guardrails ----------


def _board_with_couriers() -> Blackboard:
    board = Blackboard()
    board.write(
        "couriers",
        [{"id": "C01", "capacity_kg": 1000.0}, {"id": "C02", "capacity_kg": 2000.0}],
        "scenario_loader",
    )
    return board


def test_guardrail_capacity_catches_overload():
    guardrails = Guardrails()
    result = guardrails.check_capacity(
        [{"courier_id": "C01", "load_kg": 1500.0}], _board_with_couriers().read("couriers")
    )
    assert result.ok is False
    assert "C01" in result.violations[0]


def test_guardrail_window_catches_late_stop():
    guardrails = Guardrails()
    routes = [
        {
            "courier_id": "C01",
            "stops": [{"order_id": "SO-0001", "arrival_hour": 10.0, "tw_end": 9.0, "node": "N03"}],
        }
    ]
    result = guardrails.check_window(routes)
    assert result.ok is False


def test_guardrail_grounding_catches_fabricated_number():
    guardrails = Guardrails()
    board = _board_with_couriers()
    board.write("estimates", [{"total_distance_km": 120.0}], "eta_estimator")
    ok = guardrails.check_grounding("本次配送里程 120 公里", board)
    assert ok.ok is True
    bad = guardrails.check_grounding("本次配送里程 999 公里", board)
    assert bad.ok is False


def test_guardrail_identifiers_catches_fake_courier():
    guardrails = Guardrails()
    board = _board_with_couriers()
    result = guardrails.check_identifiers("由 C99 执行本次任务", board)
    assert result.ok is False
    assert "C99" in result.violations[0]


def test_guardrail_blocks_auto_execution_of_risky_action():
    guardrails = Guardrails()
    result = guardrails.check_action_permission([{"action_type": "reassign", "status": "executed"}])
    assert result.ok is False
    pending = guardrails.check_action_permission([{"action_type": "reassign", "status": "pending"}])
    assert pending.ok is True


def test_guardrail_validate_dispatches_by_agent():
    guardrails = Guardrails()
    board = _board_with_couriers()
    result = guardrails.validate(
        "dispatcher",
        {"assignments": [{"courier_id": "C01", "load_kg": 500.0}]},
        board,
    )
    assert result.ok is True
    bad = guardrails.validate(
        "dispatcher", {"assignments": [{"courier_id": "C01", "load_kg": 5000.0}]}, board
    )
    assert bad.ok is False


def test_guardrail_validates_order_fields():
    guardrails = Guardrails()
    result = guardrails.validate(
        "order_parser",
        {"orders": [{"id": "SO-0001", "fulfillment_node": "", "delivery_node": "N02",
                     "weight_kg": 100.0, "tw_start": 8.0, "tw_end": 12.0}]},
        Blackboard(),
    )
    assert result.ok is False


# ---------- 检查点 ----------


def test_checkpoint_save_and_latest(tmp_path):
    store = CheckpointStore(session_factory=_make_session_factory(tmp_path))
    board = Blackboard()
    board.write("orders", [{"id": "SO-0001"}], "order_parser")
    store.save("run-1", 3, "PARSE", board.snapshot())

    latest = store.latest("run-1")
    assert latest is not None
    assert latest.state == "PARSE"
    assert latest.step_no == 3
    assert latest.blackboard["orders"]["value"][0]["id"] == "SO-0001"


def test_checkpoint_history_keeps_order(tmp_path):
    store = CheckpointStore(session_factory=_make_session_factory(tmp_path))
    for step in range(3):
        store.save("run-2", step, f"S{step}", {})
    history = store.history("run-2")
    assert [item.step_no for item in history] == [0, 1, 2]


def test_checkpoint_latest_returns_none_for_unknown_run(tmp_path):
    store = CheckpointStore(session_factory=_make_session_factory(tmp_path))
    assert store.latest("missing") is None


# ---------- Tracer ----------


def test_tracer_records_steps_and_pushes_events(tmp_path):
    events: list[dict] = []
    tracer = Tracer("run-3", sink=events.append, session_factory=_make_session_factory(tmp_path))
    record = tracer.step(
        agent="dispatcher",
        action="assign_orders",
        state="DISPATCH",
        output_summary="分派 2 单",
        tool_calls=[{"name": "validators.check_capacity", "ok": True}],
        guardrail={"ok": True},
        latency_ms=12,
    )
    assert record.step_no == 1
    assert tracer.step_no == 1
    assert events[0]["type"] == "trace"
    assert events[0]["agent"] == "dispatcher"


def test_tracer_persists_steps(tmp_path):
    from sqlalchemy import select

    from app.models import TraceStep

    factory = _make_session_factory(tmp_path)
    tracer = Tracer("run-4", sink=None, session_factory=factory)
    tracer.step(agent="router", action="solve_routes", state="ROUTE")
    with factory() as session:
        rows = session.scalars(select(TraceStep).where(TraceStep.run_id == "run-4")).all()
    assert len(rows) == 1
    assert rows[0].agent == "router"


def test_tracer_emit_pushes_event(tmp_path):
    events: list[dict] = []
    tracer = Tracer("run-5", sink=events.append, session_factory=_make_session_factory(tmp_path))
    tracer.emit("awaiting_human", {"action_id": "act-1"})
    assert events[0]["type"] == "awaiting_human"
    assert events[0]["action_id"] == "act-1"
