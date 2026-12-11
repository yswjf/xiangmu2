"""OrderParser：把买家留言解析成结构化订单。

分工原则与全项目一致——**代码算事实，模型做解释**：

- **规则解析器（确定性）** 负责节点归属与数值字段：节点归属靠"先出现的是发货仓、
  后出现的是收货点"的位置判定，数值靠正则抽取。这两项必须可复现，否则评测数字会漂。
- **大模型（语义）** 负责买家称谓、加急意图这类语义字段；**当规则解析器没能定位到
  收货点时**，大模型是唯一的兜底来源（模型可能返回节点名，这里统一归一化回节点 ID）。

大模型的返回值逐字段校验后才被采纳，采纳情况记在 ``parse_source`` 上，
评测报告里的「LLM 抽取采纳率」就是从这里统计的。
"""
from __future__ import annotations

import json

from app.agents.base import Agent, AgentResult
from app.core.logging import get_logger
from app.core.prompts import ORDER_PARSER as SYSTEM_PROMPT
from app.tools import parser

logger = get_logger(__name__)

#: 单次请求里的订单条数：一次塞几十条容易被 max_tokens 截断
BATCH_SIZE = 8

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
        adopted_fields = 0
        eligible_fields = 0
        for raw in raw_orders:
            order_id = str(raw.get("id", ""))
            merged = dict(
                rule_orders.get(order_id) or parser.parse_order_text(raw.get("raw_text", ""), nodes, order_id)
            )
            candidate = llm_orders.get(order_id)
            if candidate:
                adopted, eligible = parser.merge_candidate(merged, candidate, nodes)
                adopted_fields += adopted
                eligible_fields += eligible
                if adopted:
                    merged["parse_source"] = "llm"
                    llm_used += 1
            orders.append(merged)

        summary = (
            f"解析 {len(orders)} 条订单，其中 {llm_used} 条采纳了大模型抽取结果"
            f"（采纳字段 {adopted_fields} / 可采纳字段 {eligible_fields}），"
            f"其余由规则解析器兜底"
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
        """调用大模型做结构化抽取（分批，避免输出被截断）。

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
        result: dict[str, dict] = {}
        for start in range(0, len(raw_orders), BATCH_SIZE):
            batch = raw_orders[start : start + BATCH_SIZE]
            payload = [
                {"id": item.get("id"), "raw_text": item.get("raw_text", "")} for item in batch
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
            for item in data.get("orders") or []:
                order_id = str(item.get("id", ""))
                if order_id:
                    result[order_id] = item
        return result


__all__ = ["OrderParserAgent", "BATCH_SIZE"]
