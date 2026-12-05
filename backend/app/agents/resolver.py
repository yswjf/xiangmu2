"""Resolver：异常处置决策、处置话术与人工升级。

- 低风险动作（reroute / notify / split）直接执行；
- 高风险动作（reassign / escalate）写入待审批状态，由 Supervisor 挂起等待人工确认。
"""
from __future__ import annotations

import uuid

from app.agents.base import Agent, AgentResult
from app.core.config import settings
from app.core.logging import get_logger
from app.harness.guardrails import HUMAN_REQUIRED_ACTIONS

logger = get_logger(__name__)

SYSTEM_PROMPT = (
    "你是物流异常处置专家。请针对异常给出处置理由与面向客户的通知话术，"
    "只使用给定数据中出现的数字，不要编造任何数值。"
)


class ResolverAgent(Agent):
    """异常处置 Agent。"""

    name = "resolver"
    action = "resolve_anomalies"

    def run(self) -> AgentResult:
        """对全部异常做出处置决策。

        :return: 执行结果
        """
        anomalies = self.ctx.read("anomalies") or []
        handled = set(self.ctx.read("handled_anomalies") or [])
        feedback = self.ctx.read("human_feedback") or []
        rejected_events = {str(item.get("event_id", "")) for item in feedback}

        # 保留此前已决策的动作（已批准 / 已驳回 / 已执行），保证处置轨迹完整
        actions: list[dict] = [
            item
            for item in (self.ctx.read("actions") or [])
            if item.get("status") in {"approved", "rejected", "executed"}
        ]
        for anomaly in anomalies:
            anomaly_id = str(anomaly.get("id", ""))
            if anomaly_id in rejected_events:
                actions.append(
                    self._build_action(
                        anomaly,
                        action_type="notify",
                        params={"vehicle_id": str(anomaly.get("target_id", ""))},
                        rationale="人工驳回原处置方案，改为通知客户并持续监控运力",
                    )
                )
                continue
            if anomaly_id in handled:
                continue
            for action in self._decide(anomaly):
                actions.append(action)

        pending = [item for item in actions if item.get("status") == "pending"]
        actions_summary = {
            "action_count": len(actions),
            "pending_count": len(pending),
            "approved_count": sum(1 for item in actions if item.get("status") == "approved"),
            "rejected_count": sum(1 for item in actions if item.get("status") == "rejected"),
            "executed_count": sum(1 for item in actions if item.get("status") == "executed"),
        }
        summary = f"生成 {len(actions)} 条处置动作，其中 {len(pending)} 条需要人工确认"
        return AgentResult(
            agent=self.name,
            action=self.action,
            payload={"actions": actions},
            writes={"actions": actions, "actions_summary": actions_summary},
            summary=summary,
            prompt_tokens=self.ctx.prompt_tokens,
            completion_tokens=self.ctx.completion_tokens,
            llm_mock=self.ctx.llm_mock,
        )

    # ---------- 决策 ----------

    def _decide(self, anomaly: dict) -> list[dict]:
        """对单个异常做出处置决策。

        :param anomaly: 异常事件
        :return: 处置动作列表
        """
        anomaly_type = str(anomaly.get("type", ""))
        handler = {
            "vehicle_breakdown": self._handle_breakdown,
            "overload": self._handle_overload,
            "delay": self._handle_delay,
            "capacity_surge": self._handle_surge,
            "insert_order": self._handle_insert,
        }.get(anomaly_type, self._handle_notify)
        return handler(anomaly)

    def _handle_breakdown(self, anomaly: dict) -> list[dict]:
        """车辆故障：把未完成订单改派给其他车辆（需人工确认）。"""
        assignments = self.ctx.read("assignments") or []
        vehicles = {str(item.get("id")): item for item in (self.ctx.read("vehicles") or [])}
        broken = str(anomaly.get("target_id", ""))
        source = next((item for item in assignments if str(item.get("vehicle_id")) == broken), None)
        if not source or not source.get("order_ids"):
            return [self._notify(anomaly, "车辆故障但没有待转移订单，需人工确认后续安排")]

        order_ids = [str(item) for item in source.get("order_ids", [])]
        moves = self._plan_redistribution(assignments, vehicles, broken, order_ids)
        if not moves:
            return [self._escalate(anomaly, f"车辆 {broken} 故障且没有其他车辆可以承接 {len(order_ids)} 条订单")]
        targets = "、".join(move["to_vehicle"] for move in moves)
        return [
            self._build_action(
                anomaly,
                action_type="reassign",
                params={
                    "from_vehicle": broken,
                    "to_vehicle": moves[0]["to_vehicle"],
                    "order_ids": [oid for move in moves for oid in move["order_ids"]],
                    "moves": moves,
                },
                rationale=(
                    f"车辆 {broken} 发生故障，其承接的 {len(order_ids)} 条订单改派给车辆 {targets}，"
                    f"改派后载重不超过额定容量"
                ),
            )
        ]

    def _handle_overload(self, anomaly: dict) -> list[dict]:
        """超载：优先改派（需人工确认），否则升级人工。"""
        assignments = self.ctx.read("assignments") or []
        vehicles = {str(item.get("id")): item for item in (self.ctx.read("vehicles") or [])}
        target_vehicle = str(anomaly.get("target_id", ""))
        source = next(
            (item for item in assignments if str(item.get("vehicle_id")) == target_vehicle), None
        )
        if not source or not source.get("order_ids"):
            return [self._notify(anomaly, "超载车辆上没有可转移的订单")]
        order_ids = [str(item) for item in source.get("order_ids", [])]
        moved = order_ids[-1:]
        target = self._find_target(assignments, vehicles, target_vehicle, moved)
        if target is None:
            return [self._escalate(anomaly, f"车辆 {target_vehicle} 超载且没有车辆可以接收订单，需人工调度")]
        return [
            self._build_action(
                anomaly,
                action_type="reassign",
                params={
                    "from_vehicle": target_vehicle,
                    "to_vehicle": target,
                    "order_ids": moved,
                },
                rationale=(
                    f"车辆 {target_vehicle} 装载超出额定载重，将其中 {len(moved)} 条订单改派给车辆 {target}"
                ),
            )
        ]

    def _handle_delay(self, anomaly: dict) -> list[dict]:
        """延误：可改派则改派（需人工确认），否则通知客户。"""
        assignments = self.ctx.read("assignments") or []
        vehicles = {str(item.get("id")): item for item in (self.ctx.read("vehicles") or [])}
        target_vehicle = str(anomaly.get("target_id", ""))
        source = next(
            (item for item in assignments if str(item.get("vehicle_id")) == target_vehicle), None
        )
        if not source or not source.get("order_ids"):
            return [self._notify(anomaly, "车辆延误但没有可改派的订单")]
        order_ids = [str(item) for item in source.get("order_ids", [])]
        moves = self._plan_redistribution(assignments, vehicles, target_vehicle, order_ids)
        if not moves:
            return [self._notify(anomaly, f"车辆 {target_vehicle} 延误，无其他车辆可改派，先通知客户")]
        targets = "、".join(move["to_vehicle"] for move in moves)
        return [
            self._build_action(
                anomaly,
                action_type="reassign",
                params={
                    "from_vehicle": target_vehicle,
                    "to_vehicle": moves[0]["to_vehicle"],
                    "order_ids": [oid for move in moves for oid in move["order_ids"]],
                    "moves": moves,
                },
                rationale=(
                    f"车辆 {target_vehicle} 预计送达时间超出订单时间窗，"
                    f"将其承接的 {len(order_ids)} 条订单改派给车辆 {targets}"
                ),
            )
        ]

    def _handle_surge(self, anomaly: dict) -> list[dict]:
        """爆仓：暂缓插单并通知客户。"""
        return [
            self._build_action(
                anomaly,
                action_type="notify",
                params={"vehicle_id": str(anomaly.get("target_id", ""))},
                rationale=(
                    f"车辆 {anomaly.get('target_id')} 装载率接近上限，"
                    f"暂停接受新的插单并通知相关客户"
                ),
            )
        ]

    def _handle_insert(self, anomaly: dict) -> list[dict]:
        """临时插单：重排路线并通知客户。"""
        return [
            self._build_action(
                anomaly,
                action_type="reroute",
                params={"vehicle_id": str(anomaly.get("target_id", ""))},
                rationale=(
                    f"车辆 {anomaly.get('target_id')} 收到临时插单，重新规划配送顺序并重新估算到达时间"
                ),
            )
        ]

    def _handle_notify(self, anomaly: dict) -> list[dict]:
        """兜底：仅通知。"""
        return [self._notify(anomaly, "异常影响范围可控，先行通知客户")]

    # ---------- 辅助 ----------

    def _plan_redistribution(
        self,
        assignments: list[dict],
        vehicles: dict[str, dict],
        source_vehicle: str,
        order_ids: list[str],
    ) -> list[dict]:
        """把源车辆的订单逐条贪心分配给可接收的车辆。

        :param assignments: 分派方案
        :param vehicles: 车辆池
        :param source_vehicle: 源车辆 ID
        :param order_ids: 待转移订单
        :return: 转移方案列表 ``[{"to_vehicle": ..., "order_ids": [...]}]``
        """
        orders = {str(item.get("id")): item for item in (self.ctx.read("orders") or [])}
        moves: list[dict] = []
        for order_id in order_ids:
            order = orders.get(str(order_id))
            if order is None:
                continue
            target = self._find_target(
                assignments, vehicles, source_vehicle, [str(order_id)], extra_moves=moves
            )
            if target is None:
                continue
            for move in moves:
                if move["to_vehicle"] == target:
                    move["order_ids"].append(str(order_id))
                    break
            else:
                moves.append({"to_vehicle": target, "order_ids": [str(order_id)]})
        return moves

    def _find_target_with_subset(
        self,
        assignments: list[dict],
        vehicles: dict[str, dict],
        source_vehicle: str,
        order_ids: list[str],
    ) -> tuple[str | None, list[str]]:
        """在保证可行的前提下，尽量多地转移订单。

        :param assignments: 分派方案
        :param vehicles: 车辆池
        :param source_vehicle: 源车辆 ID
        :param order_ids: 待转移订单
        :return: (目标车辆 ID, 实际转移的订单)，没有可行车辆时目标为 None
        """
        for size in range(len(order_ids), 0, -1):
            subset = order_ids[:size]
            target = self._find_target(assignments, vehicles, source_vehicle, subset)
            if target is not None:
                return target, subset
        return None, []

    def _find_target(
        self,
        assignments: list[dict],
        vehicles: dict[str, dict],
        source_vehicle: str,
        order_ids: list[str],
        extra_moves: list[dict] | None = None,
    ) -> str | None:
        """寻找可以接收订单的车辆。

        :param assignments: 分派方案
        :param vehicles: 车辆池
        :param source_vehicle: 源车辆 ID
        :param order_ids: 待转移订单
        :param extra_moves: 本轮已规划的转移（用于累计校验）
        :return: 目标车辆 ID，没有可用车辆时返回 None
        """
        orders = {str(item.get("id")): item for item in (self.ctx.read("orders") or [])}
        moving = [orders[order_id] for order_id in order_ids if order_id in orders]
        if not moving:
            return None
        for assignment in assignments:
            vehicle_id = str(assignment.get("vehicle_id", ""))
            if vehicle_id == source_vehicle:
                continue
            vehicle = vehicles.get(vehicle_id)
            if not vehicle:
                continue
            # 目标车辆已承接的订单 + 待转移订单一起校验，避免改派后再次超载
            existing = [
                orders[str(order_id)]
                for order_id in assignment.get("order_ids", [])
                if str(order_id) in orders
            ]
            for move in extra_moves or []:
                if move["to_vehicle"] == vehicle_id:
                    existing.extend(
                        orders[order_id]
                        for order_id in move["order_ids"]
                        if str(order_id) in orders
                    )
            result = self.ctx.call_tool(
                "vrp.check_reassign",
                {
                    "vehicle_id": vehicle_id,
                    "capacity_kg": float(vehicle.get("capacity_kg", 0.0) or 0.0),
                    "speed_kmh": float(vehicle.get("speed_kmh", 30.0) or 30.0),
                    "start_node": str(vehicle.get("start_node", "")),
                    "orders": existing + moving,
                    "buffer_min": settings.time_window_buffer_min,
                    "start_hour": settings.shift_start_hour,
                },
            )
            if result.ok and result.value.get("feasible"):
                return vehicle_id
        return None

    def _build_action(
        self,
        anomaly: dict,
        action_type: str,
        params: dict,
        rationale: str,
    ) -> dict:
        """构造一条处置动作。

        :param anomaly: 异常事件
        :param action_type: 动作类型
        :param params: 动作参数
        :param rationale: 处置理由
        :return: 动作字典
        """
        status = "pending" if action_type in HUMAN_REQUIRED_ACTIONS else "executed"
        rationale = self._explain(rationale, params)
        return {
            "id": uuid.uuid4().hex,
            "event_id": str(anomaly.get("id", "")),
            "action_type": action_type,
            "params": params,
            "rationale": rationale,
            "customer_message": self._customer_message(anomaly, params, rationale),
            "status": status,
            "severity": str(anomaly.get("severity", "medium")),
        }

    def _notify(self, anomaly: dict, rationale: str) -> dict:
        """构造一条通知动作。

        :param anomaly: 异常事件
        :param rationale: 理由
        :return: 动作字典
        """
        return self._build_action(
            anomaly,
            action_type="notify",
            params={"vehicle_id": str(anomaly.get("target_id", ""))},
            rationale=rationale,
        )

    def _escalate(self, anomaly: dict, rationale: str) -> dict:
        """构造一条升级人工的动作。

        :param anomaly: 异常事件
        :param rationale: 理由
        :return: 动作字典
        """
        return self._build_action(
            anomaly,
            action_type="escalate",
            params={"vehicle_id": str(anomaly.get("target_id", ""))},
            rationale=rationale,
        )

    def _explain(self, rationale: str, params: dict) -> str:
        """调用大模型润色处置理由（演示模式使用模板）。

        :param rationale: 模板理由
        :param params: 动作参数
        :return: 理由文本
        """
        if self.ctx.llm_mock:
            return rationale
        text = self.ctx.llm_text(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"处置类型 {params}，请润色以下理由：{rationale}"},
            ],
            mock_content=rationale,
        )
        return text or rationale

    def _customer_message(self, anomaly: dict, params: dict, rationale: str) -> str:
        """生成客户通知话术。

        :param anomaly: 异常事件
        :param params: 动作参数
        :param rationale: 理由
        :return: 话术文本
        """
        order_ids = params.get("order_ids") or []
        orders = {str(item.get("id")): item for item in (self.ctx.read("orders") or [])}
        order_id = str(order_ids[0]) if order_ids else ""
        order = orders.get(order_id, {})
        customer = str(order.get("customer", "客户"))
        action_type = str(params.get("action_type", "notify"))
        target = str(params.get("to_vehicle", "")) or str(params.get("vehicle_id", ""))
        template = (
            f"{customer}您好，您的订单 {order_id} 因{self._anomaly_label(anomaly)}需要调整，"
            f"已安排车辆 {target} 接续处理，我们会持续跟进并第一时间同步进展。"
        )
        if self.ctx.llm_mock:
            return template
        text = self.ctx.llm_text(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"异常类型 {action_type}，客户 {customer}，请写一条通知话术。"},
            ],
            mock_content=template,
        )
        return text or template

    @staticmethod
    def _anomaly_label(anomaly: dict) -> str:
        """把异常类型转成中文说明。

        :param anomaly: 异常事件
        :return: 中文说明
        """
        return {
            "delay": "配送车辆延误",
            "vehicle_breakdown": "配送车辆临时故障",
            "overload": "装载量超出车辆额定载重",
            "capacity_surge": "车辆装载接近上限",
            "insert_order": "调度新增临时订单",
        }.get(str(anomaly.get("type", "")), "运力安排调整")


__all__ = ["ResolverAgent"]
