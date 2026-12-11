"""OrderParser 的模型采纳路径单元测试。

这一组用例针对的是一个真实缺陷：模型看到的是"id + 名称"的节点表，最自然的输出
是把**名称**抄回来；而校验逻辑只认节点 ID，于是模型结果被逐条判废，
"LLM 负责解析"这句话从来没有真正兑现过。

这里用桩件替代真实模型，不发起网络请求。
"""
from __future__ import annotations

from app.agents.order_parser import OrderParserAgent
from app.harness.blackboard import Blackboard
from app.harness.context import HarnessContext
from app.services.scenario import NODE_NAMES


class _StubLLM:
    """桩件模型：按预设返回 JSON。"""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.mock = False
        self.calls = 0

    def json(self, messages, mock_content: str = "", **kwargs):
        """返回预设 JSON。

        :param messages: 提示词
        :param mock_content: 演示模式占位内容
        :return: (解析结果, prompt tokens, completion tokens)
        """
        self.calls += 1
        return self.payload, 100, 50

    def text(self, messages, mock_content: str = "", **kwargs):
        """返回固定文本。

        :param messages: 提示词
        :param mock_content: 演示模式占位内容
        :return: 文本
        """
        self.calls += 1
        return "桩件输出", 10, 10


def _context(llm: _StubLLM) -> HarnessContext:
    """构造只带黑板与桩件模型的上下文。

    :param llm: 桩件模型
    :return: 上下文
    """
    return HarnessContext(
        run_id="parser-test",
        scenario_id="test",
        blackboard=Blackboard(),
        tracer=None,
        guardrails=None,
        checkpoints=None,
        llm=llm,
    )


def _nodes() -> dict[str, dict]:
    """构造两个节点的节点表。

    :return: 节点表
    """
    return {
        "N01": {"id": "N01", "name": NODE_NAMES[0]},
        "N14": {"id": "N14", "name": NODE_NAMES[13]},
    }


def test_llm_node_names_are_normalized_to_ids():
    """模型回传节点名时，要归一化成节点 ID 再采纳。"""
    nodes = _nodes()
    llm = _StubLLM(
        {
            "orders": [
                {
                    "id": "SO-0001",
                    "customer": "李女士",
                    "priority": "urgent",
                    "fulfillment_node": NODE_NAMES[0],
                    "delivery_node": NODE_NAMES[13],
                    "weight_kg": 999,
                    "tw_start": 9,
                    "tw_end": 18,
                }
            ]
        }
    )
    ctx = _context(llm)
    ctx.write("orders_raw", [{"id": "SO-0001", "raw_text": _raw_text(nodes)}], "scenario_loader")
    ctx.write("nodes", nodes, "scenario_loader")

    result = OrderParserAgent(ctx).run()
    order = result.writes["orders"][0]

    assert order["parse_source"] == "llm"
    # 语义字段采纳模型的
    assert order["customer"] == "李女士"
    assert order["priority"] == "urgent"
    # 数值字段仍以规则解析器为准（评测可复现性的锚点）
    assert order["weight_kg"] != 999


def test_llm_cannot_override_deterministic_node_assignment():
    """规则解析器已经定位到节点时，不允许模型改写节点归属。"""
    nodes = _nodes()
    llm = _StubLLM(
        {
            "orders": [
                {
                    "id": "SO-0001",
                    "customer": "李女士",
                    "priority": "urgent",
                    "fulfillment_node": NODE_NAMES[13],
                    "delivery_node": NODE_NAMES[0],
                }
            ]
        }
    )
    ctx = _context(llm)
    ctx.write("orders_raw", [{"id": "SO-0001", "raw_text": _raw_text(nodes)}], "scenario_loader")
    ctx.write("nodes", nodes, "scenario_loader")

    order = OrderParserAgent(ctx).run().writes["orders"][0]

    assert order["fulfillment_node"] == "N01"
    assert order["delivery_node"] == "N14"


def test_llm_rescues_missing_delivery_node():
    """规则解析器定位不到收货点时，模型是唯一的兜底来源。"""
    nodes = _nodes()
    # 留言里只提了发货仓，没有收货点
    raw = f"王先生，{NODE_NAMES[0]}那边有 200 公斤的件，麻烦今天发出去。"
    llm = _StubLLM(
        {"orders": [{"id": "SO-0001", "delivery_node": NODE_NAMES[13], "customer": "王先生"}]}
    )
    ctx = _context(llm)
    ctx.write("orders_raw", [{"id": "SO-0001", "raw_text": raw}], "scenario_loader")
    ctx.write("nodes", nodes, "scenario_loader")

    order = OrderParserAgent(ctx).run().writes["orders"][0]

    assert order["delivery_node"] == "N14"
    assert order["parse_source"] == "llm"


def test_batching_limits_one_request():
    """订单要分批送进模型，避免单次输出被 max_tokens 截断。"""
    nodes = _nodes()
    raw = _raw_text(nodes)
    raw_orders = [{"id": f"SO-{index:04d}", "raw_text": raw} for index in range(1, 21)]
    llm = _StubLLM({"orders": []})
    ctx = _context(llm)
    ctx.write("orders_raw", raw_orders, "scenario_loader")
    ctx.write("nodes", nodes, "scenario_loader")

    OrderParserAgent(ctx).run()

    assert llm.calls == 3  # 20 单 / 每批 8 单


def _raw_text(nodes: dict[str, dict]) -> str:
    """构造一条含两个节点名的买家留言。

    :param nodes: 节点表
    :return: 留言文本
    """
    return (
        f"李女士，{nodes['N01']['name']}那边有 200 公斤的件，"
        f"送到 {nodes['N14']['name']}，下午三点前送到就行。"
    )
