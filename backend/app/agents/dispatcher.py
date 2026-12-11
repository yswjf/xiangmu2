"""Dispatcher：把订单分配给配送员，满足载重与时间窗硬约束。

分派算法在 ``tools/dispatch.py`` 中（确定性），大模型只负责解释分配理由。
"""
from __future__ import annotations

from app.agents.base import Agent, AgentResult
from app.core.logging import get_logger
from app.core.prompts import DISPATCHER as SYSTEM_PROMPT
from app.tools.dispatch import assign_orders, validate_assignments
from app.tools.graph import get_network

logger = get_logger(__name__)



class DispatcherAgent(Agent):
    """订单分派 Agent。"""

    name = "dispatcher"
    action = "assign_orders"

    def run(self) -> AgentResult:
        """完成订单分派。

        :return: 执行结果
        """
        orders = self.ctx.read("orders") or []
        couriers = self.ctx.read("couriers") or []
        network = get_network()

        result = assign_orders(orders, couriers, network)
        assignments = result["assignments"]
        unassigned = result["unassigned"]

        capacity_violations, window_violations = self._validate(assignments, couriers, network)
        dispatch_summary = {
            "assigned_count": sum(len(item["order_ids"]) for item in assignments),
            "unassigned_count": len(unassigned),
            "courier_count": len(assignments),
        }
        rationale = self._explain(assignments, unassigned)
        payload = {
            "assignments": assignments,
            "unassigned": [str(item.get("id")) for item in unassigned],
            "rationale": rationale,
            "capacity_violations": capacity_violations,
            "window_violations": window_violations,
        }
        summary = (
            f"分派 {dispatch_summary['assigned_count']} 条订单到 "
            f"{dispatch_summary['courier_count']} 位配送员，未分配 {dispatch_summary['unassigned_count']} 条"
        )
        return AgentResult(
            agent=self.name,
            action=self.action,
            payload=payload,
            writes={"assignments": assignments, "dispatch_summary": dispatch_summary},
            summary=summary,
            prompt_tokens=self.ctx.prompt_tokens,
            completion_tokens=self.ctx.completion_tokens,
            llm_mock=self.ctx.llm_mock,
        )

    # ---------- 内部 ----------

    def _validate(self, assignments: list[dict], couriers: list[dict], network):
        """用确定性校验器复核载重与时间窗。

        :param assignments: 分派方案
        :param couriers: 配送员池
        :param network: 配送网络
        :return: (载重违规, 时间窗违规)
        """
        orders = {str(item.get("id")): item for item in (self.ctx.read("orders") or [])}
        return validate_assignments(
            assignments, couriers, orders, network, self.ctx.call_tool
        )

    def _explain(self, assignments: list[dict], unassigned: list[dict]) -> str:
        """调用大模型解释分派理由（演示模式退回模板）。

        :param assignments: 分派方案
        :param unassigned: 未分配订单
        :return: 解释文本
        """
        template = (
            f"共 {len(assignments)} 位配送员承担履约任务，"
            f"每位配送员按载重与承诺时效择优承接订单；"
            f"其中未分配订单 {len(unassigned)} 条。"
        )
        if self.ctx.llm_mock:
            return template
        lines = [f"- {item['courier_id']}：{item['reason']}" for item in assignments[:8]]
        text = self.ctx.llm_text(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": "\n".join(lines)},
            ],
            mock_content=template,
        )
        return text or template


__all__ = ["DispatcherAgent"]
