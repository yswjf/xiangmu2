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

#: 允许大模型覆盖的语义字段（数值字段一律以规则解析器为准）
SEMANTIC_FIELDS = ("customer", "priority")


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
                adopted, eligible = self._merge_candidate(merged, candidate, nodes)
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

    @staticmethod
    def _merge_candidate(merged: dict, candidate: dict, nodes: dict[str, dict]) -> tuple[int, int]:
        """把大模型的抽取结果合并进规则解析结果。

        合并规则：

        - 节点归属以规则解析器为准（位置判定是确定性的）；只有规则解析器**没找到**
          收货点时，才接受大模型给出的节点（名称会先归一化回节点 ID）。
        - 语义字段（买家称谓、加急标记）只要大模型给出的值合法就采纳。
        - 数值字段（重量、时效窗）一律不采纳——它们是评测可复现性的锚点。

        :param merged: 规则解析结果（原地修改）
        :param candidate: 大模型给出的候选
        :param nodes: 节点表
        :return: ``(采纳字段数, 可采纳字段总数)``
        """
        adopted = 0
        eligible = 0

        # 语义字段：合法就采纳
        for field_name in SEMANTIC_FIELDS:
            value = candidate.get(field_name)
            if not value:
                continue
            eligible += 1
            if field_name == "priority":
                if str(value) not in {"normal", "urgent"}:
                    continue
            if not str(value).strip():
                continue
            merged[field_name] = str(value)
            adopted += 1

        # 节点兜底：规则解析器没定位到收货点时，用大模型的结果（名称归一化）
        delivery = str(candidate.get("delivery_node", "")).strip()
        if not merged.get("delivery_node") and delivery:
            eligible += 1
            resolved = OrderParserAgent._resolve_node(delivery, nodes)
            if resolved:
                merged["delivery_node"] = resolved
                adopted += 1

        return adopted, eligible

    @staticmethod
    def _resolve_node(value: str, nodes: dict[str, dict]) -> str:
        """把节点名或节点 ID 归一化成节点 ID。

        大模型看到的是"id + 名称"的节点表，最自然的输出是把**名称**抄回来，
        直接用 ID 判断会全部落空——这正是历史上"大模型抽取结果一条都没被采纳"的根因。

        :param value: 模型给出的节点名或节点 ID
        :param nodes: 节点表
        :return: 命中的节点 ID，未命中返回空串
        """
        text = value.strip()
        if not text:
            return ""
        if text in nodes:
            return text
        for node_id, node in nodes.items():
            if str(node.get("name", "")) == text:
                return node_id
        # 退一步做包含匹配（模型可能多带了后缀或空格）
        for node_id, node in nodes.items():
            name = str(node.get("name", ""))
            if name and (name in text or text in name):
                return node_id
        return ""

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


__all__ = ["OrderParserAgent", "BATCH_SIZE", "SEMANTIC_FIELDS"]
