"""确定性工具层：所有数值结果都由这里的纯函数计算，大模型不参与。

导入本包即完成所有工具的注册（工具名白名单）。
"""
from __future__ import annotations

from app.tools import cases, cost, eta, graph, rules, validators, vrp
from app.harness.tool_registry import TOOL_REGISTRY

__all__ = ["graph", "vrp", "eta", "cost", "rules", "validators", "cases", "TOOL_REGISTRY"]
