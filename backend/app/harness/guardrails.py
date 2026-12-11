"""Guardrails：Agent 输出写回黑板前的硬约束校验。

校验不通过则打回重做（最多一次），仍不通过则退回确定性模板。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.harness.blackboard import Blackboard
from app.tools import validators

logger = get_logger(__name__)

#: 必须人工确认、不允许自动执行的动作
HUMAN_REQUIRED_ACTIONS: frozenset[str] = frozenset({"reassign", "escalate"})

#: 合法的异常类型
VALID_ANOMALY_TYPES: frozenset[str] = frozenset(
    {"delivery_delay", "courier_breakdown", "overload", "warehouse_surge", "rush_order"}
)


@dataclass
class GuardrailResult:
    """一次校验的结果。"""

    ok: bool
    violations: list[str] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        """转成可 JSON 化的字典（写入轨迹）。

        :return: 结果字典
        """
        return {
            "ok": self.ok,
            "violations": list(self.violations),
            "checked": list(self.checked),
        }


class Guardrails:
    """硬约束校验器。"""

    def __init__(self) -> None:
        self.capacity_buffer_kg = settings.capacity_buffer_kg
        self.time_window_buffer_min = settings.time_window_buffer_min

    # ---------- 单项校验 ----------

    def check_capacity(self, assignments: list[dict], couriers: list[dict]) -> GuardrailResult:
        """校验每位配送员的揽收不超过额定载重。

        :param assignments: 分派方案
        :param couriers: 配送员池
        :return: 校验结果
        """
        capacity = {str(courier.get("id")): float(courier.get("capacity_kg", 0.0)) for courier in couriers}
        violations: list[str] = []
        checked: list[str] = []
        for assignment in assignments:
            courier_id = str(assignment.get("courier_id", ""))
            load = float(assignment.get("load_kg", 0.0))
            limit = capacity.get(courier_id)
            if limit is None:
                violations.append(f"分派方案引用了不存在的配送员 {courier_id}")
                continue
            checked.append(courier_id)
            result = validators.check_capacity(limit, load, self.capacity_buffer_kg)
            if not result["ok"]:
                violations.append(f"配送员 {courier_id} {result['violation']}")
        return GuardrailResult(ok=not violations, violations=violations, checked=checked)

    def check_window(self, routes: list[dict]) -> GuardrailResult:
        """校验路线上各订单是否在时间窗内完成。

        :param routes: 路线列表
        :return: 校验结果
        """
        violations: list[str] = []
        checked: list[str] = []
        for route in routes:
            courier_id = str(route.get("courier_id", ""))
            stops = route.get("stops") or []
            result = validators.check_window(stops, self.time_window_buffer_min)
            checked.append(courier_id)
            for violation in result["violations"]:
                violations.append(
                    f"配送员 {courier_id} 订单 {violation.get('order_id')} 超时 {violation.get('late_min')} 分钟"
                )
        return GuardrailResult(ok=not violations, violations=violations, checked=checked)

    def check_precedence(self, routes: list[dict]) -> GuardrailResult:
        """校验路线上每个订单都是"先出库揽收、后派送"。

        违反先后约束的路线在现实中无法执行（车还没装上货就要签收），
        属于硬约束，必须在写回黑板前拦下。

        :param routes: 路线列表
        :return: 校验结果
        """
        violations: list[str] = []
        checked: list[str] = []
        for route in routes:
            courier_id = str(route.get("courier_id", ""))
            checked.append(courier_id)
            stops = route.get("stops") or []
            positions: dict[str, dict[str, int]] = {}
            for index, stop in enumerate(stops):
                order_id = str(stop.get("order_id", ""))
                kind = str(stop.get("kind", ""))
                if not order_id or kind not in {"pickup", "delivery"}:
                    continue
                positions.setdefault(order_id, {})[kind] = index
            for order_id, kinds in positions.items():
                pickup = kinds.get("pickup")
                delivery = kinds.get("delivery")
                if pickup is None or delivery is None:
                    continue
                if delivery < pickup:
                    violations.append(
                        f"配送员 {courier_id} 订单 {order_id} 先派送后出库揽收（违反先后约束）"
                    )
        return GuardrailResult(ok=not violations, violations=violations, checked=checked)

    def check_orders(self, orders: list[dict]) -> GuardrailResult:
        """校验订单解析结果的字段完整性。

        :param orders: 订单列表
        :return: 校验结果
        """
        violations: list[str] = []
        for order in orders:
            order_id = str(order.get("id", ""))
            for field_name in ("fulfillment_node", "delivery_node"):
                if not order.get(field_name):
                    violations.append(f"订单 {order_id} 缺少 {field_name}")
            weight = float(order.get("weight_kg", 0.0) or 0.0)
            if weight <= 0:
                violations.append(f"订单 {order_id} 重量非法：{weight}")
            if float(order.get("tw_end", 0.0) or 0.0) <= float(order.get("tw_start", 0.0) or 0.0):
                violations.append(f"订单 {order_id} 时间窗非法")
        return GuardrailResult(ok=not violations, violations=violations, checked=["orders"])

    def check_anomalies(self, anomalies: list[dict]) -> GuardrailResult:
        """校验异常事件的类型与必要字段。

        :param anomalies: 异常列表
        :return: 校验结果
        """
        violations: list[str] = []
        for anomaly in anomalies:
            anomaly_type = str(anomaly.get("type", ""))
            if anomaly_type not in VALID_ANOMALY_TYPES:
                violations.append(f"未知异常类型：{anomaly_type}")
            if not anomaly.get("target_id"):
                violations.append(f"异常 {anomaly_type} 缺少 target_id")
        return GuardrailResult(ok=not violations, violations=violations, checked=["anomalies"])

    def check_action_permission(self, actions: list[dict]) -> GuardrailResult:
        """校验高风险动作是否处于待审批状态（不得自动执行）。

        :param actions: 处置动作列表
        :return: 校验结果
        """
        violations: list[str] = []
        for action in actions:
            action_type = str(action.get("action_type", ""))
            status = str(action.get("status", "pending"))
            if action_type in HUMAN_REQUIRED_ACTIONS and status not in {"pending", "approved", "rejected"}:
                violations.append(f"动作 {action_type} 状态异常：{status}")
            if action_type in HUMAN_REQUIRED_ACTIONS and status == "executed":
                violations.append(f"动作 {action_type} 未经人工确认即被自动执行")
        return GuardrailResult(ok=not violations, violations=violations, checked=["actions"])

    def check_grounding(self, text: str, blackboard: Blackboard) -> GuardrailResult:
        """校验文本中的数字都能追溯到确定性工具输出。

        :param text: 待校验文本
        :param blackboard: 黑板
        :return: 校验结果
        """
        grounded = blackboard.numbers()
        identifiers = blackboard.identifiers()
        result = validators.grounding_check(text, grounded, identifiers)
        violations = [
            f"数值 {item.get('value')} 无法追溯到工具输出" for item in result["violations"]
        ]
        return GuardrailResult(
            ok=result["ok"],
            violations=violations,
            checked=[f"grounding({result['checked']} 个数值, 接地 {result['grounded']})"],
        )

    def check_identifiers(self, text: str, blackboard: Blackboard) -> GuardrailResult:
        """校验文本中的标识符与地点名真实存在。

        :param text: 待校验文本
        :param blackboard: 黑板
        :return: 校验结果
        """
        known = list(blackboard.identifiers())
        for node in (blackboard.read("nodes") or {}).values():
            if isinstance(node, dict):
                known.append(str(node.get("id", "")))
                known.append(str(node.get("name", "")))
        result = validators.check_identifiers(text, [item for item in known if item])
        violations = [f"未知标识符 {item}" for item in result["unknown_identifiers"]]
        violations += [f"未知地点名 {item}" for item in result["unknown_places"]]
        return GuardrailResult(ok=result["ok"], violations=violations, checked=["identifiers"])

    # ---------- 统一入口 ----------

    def validate(self, agent: str, payload: Any, blackboard: Blackboard) -> GuardrailResult:
        """按 Agent 职责校验其输出。

        :param agent: Agent 名
        :param payload: Agent 输出
        :param blackboard: 黑板
        :return: 校验结果
        """
        if not isinstance(payload, dict):
            return GuardrailResult(ok=True, checked=[f"{agent}:noop"])

        if agent == "order_parser":
            return self.check_orders(payload.get("orders") or [])
        if agent == "dispatcher":
            return self.check_capacity(
                payload.get("assignments") or [], blackboard.read("couriers") or []
            )
        if agent == "router":
            return self.check_precedence(payload.get("routes") or [])
        if agent == "eta_estimator":
            # 时间窗校验放在 ETA 之后：只有算完到达时刻才知道是否超时，
            # 路由阶段（router）尚未产生 arrival_hour。
            return self.check_window(payload.get("routes") or [])
        if agent == "anomaly_detector":
            return self.check_anomalies(payload.get("anomalies") or [])
        if agent == "resolver":
            return self.check_action_permission(payload.get("actions") or [])

        # 其余 Agent（解释、报告、处置理由）校验数值接地与标识符真实性
        texts: list[str] = []
        for key in ("summary", "report", "customer_message", "rationale", "text"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                texts.append(value)
        if isinstance(payload.get("report"), dict):
            for value in payload["report"].values():
                if isinstance(value, str):
                    texts.append(value)
                elif isinstance(value, list):
                    texts.extend(item for item in value if isinstance(item, str))
        if not texts:
            return GuardrailResult(ok=True, checked=[f"{agent}:noop"])
        merged = "\n".join(texts)
        grounding = self.check_grounding(merged, blackboard)
        identifiers = self.check_identifiers(merged, blackboard)
        return GuardrailResult(
            ok=grounding.ok and identifiers.ok,
            violations=grounding.violations + identifiers.violations,
            checked=grounding.checked + identifiers.checked,
        )


__all__ = ["Guardrails", "GuardrailResult", "HUMAN_REQUIRED_ACTIONS", "VALID_ANOMALY_TYPES"]
