"""OrderParser：把口语化订单文本解析成结构化订单。

优先用大模型做结构化抽取；大模型不可用（演示模式）或返回垃圾数据时，
退回确定性规则解析器，保证链路始终可跑通。
"""
from __future__ import annotations

import json

from app.agents.base import Agent, AgentResult
from app.core.logging import get_logger
from app.tools import parser

logger = get_logger(__name__)

SYSTEM_PROMPT = (
    "你是物流订单解析助手。请从中文口语订单描述中抽取字段，"
    "只返回 JSON 对象，格式为 {\"orders\": [{\"id\": \"...\", \"customer\": \"...\", "
    "\"pickup_node\": \"...\", \"delivery_node\": \"...\", \"weight_kg\": 0, "
    "\"tw_start\": 0, \"tw_end\": 0, \"priority\": \"normal\"}]}。"
    "节点必须是给定的节点 ID，时间窗用 24 小时制小数表示，不要输出任何解释文字。"
)


class OrderParserAgent(Agent):
    """订单解析 Agent。"""

    name = "order_parser"
    action = "parse_orders"

    def run(self) -> AgentResult:
        """解析全部订单。

        :return: 执行结果
        """
        raw_orders = self.ctx.read("orders_raw") or []
        nodes = self.ctx.read("nodes") or {}

        llm_orders = self._parse_by_llm(raw_orders, nodes)
        rule_orders = {item["id"]: item for item in parser.parse_orders(raw_orders, nodes)}

        orders: list[dict] = []
        llm_used = 0
        for raw in raw_orders:
            order_id = str(raw.get("id", ""))
            merged = dict(rule_orders.get(order_id) or parser.parse_order_text(raw.get("raw_text", ""), nodes, order_id))
            candidate = llm_orders.get(order_id)
            if candidate and self._is_valid(candidate, nodes):
                for field_name in ("customer", "pickup_node", "delivery_node", "priority"):
                    if candidate.get(field_name):
                        merged[field_name] = candidate[field_name]
                if candidate.get("weight_kg"):
                    merged["weight_kg"] = float(candidate["weight_kg"])
                if candidate.get("tw_end"):
                    merged["tw_end"] = float(candidate["tw_end"])
                if candidate.get("tw_start"):
                    merged["tw_start"] = float(candidate["tw_start"])
                merged["parse_source"] = "llm"
                llm_used += 1
            orders.append(merged)

        summary = (
            f"解析 {len(orders)} 条订单，其中 {llm_used} 条由大模型抽取，"
            f"{len(orders) - llm_used} 条由规则解析器兜底"
        )
        return AgentResult(
            agent=self.name,
            action=self.action,
            payload={"orders": orders},
            writes={"orders": orders},
            summary=summary,
            prompt_tokens=self.ctx.prompt_tokens,
            completion_tokens=self.ctx.completion_tokens,
            llm_mock=self.ctx.llm_mock,
        )

    # ---------- 内部 ----------

    def _parse_by_llm(self, raw_orders: list[dict], nodes: dict[str, dict]) -> dict[str, dict]:
        """调用大模型做结构化抽取。

        :param raw_orders: 原始订单
        :param nodes: 节点表
        :return: ``{订单 ID: 解析结果}``
        """
        if not raw_orders:
            return {}
        node_table = [
            {"id": node_id, "name": str(node.get("name", ""))}
            for node_id, node in sorted(nodes.items())
        ]
        payload = [
            {"id": item.get("id"), "raw_text": item.get("raw_text", "")} for item in raw_orders
        ]
        user = (
            "可用节点：\n"
            + json.dumps(node_table, ensure_ascii=False)
            + "\n\n订单：\n"
            + json.dumps(payload, ensure_ascii=False)
        )
        data = self.ctx.llm_json(
            [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}],
            mock_content="",
        )
        result: dict[str, dict] = {}
        for item in data.get("orders") or []:
            order_id = str(item.get("id", ""))
            if order_id:
                result[order_id] = item
        return result

    @staticmethod
    def _is_valid(candidate: dict, nodes: dict[str, dict]) -> bool:
        """校验大模型输出是否可用。

        :param candidate: 大模型给出的订单
        :param nodes: 节点表
        :return: 可用返回 True
        """
        if not candidate.get("weight_kg"):
            return False
        pickup = str(candidate.get("pickup_node", ""))
        delivery = str(candidate.get("delivery_node", ""))
        if pickup not in nodes or delivery not in nodes:
            return False
        return float(candidate.get("tw_end", 0) or 0) > float(candidate.get("tw_start", 0) or 0)


__all__ = ["OrderParserAgent"]
