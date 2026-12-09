"""测试环境的前置配置。

单元测试必须是**离线可复现**的：无论本机 ``.env`` 里是否配置了真实的大模型
Key，测试都强制走演示模式（确定性模板输出），避免测试过程发起网络请求、
产生费用，且保证断言稳定。

需要验证真实模型链路时，请显式跑评测脚本（``scripts/run_eval.py``），
而不是在单元测试里调用模型。
"""
from __future__ import annotations

import os

# 必须在导入 app.core.config 之前设置：配置对象在导入期就会被读取并缓存。
os.environ["LLM_MOCK_ENABLED"] = "true"
