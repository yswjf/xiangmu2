"""评测回归门禁：跑一遍固定场景评测，指标不达标则退出码非 0。

供 CI 使用（``make eval-gate``）。口径与 ``scripts/run_eval.py`` 完全一致：
10 个固定场景、种子 42、Harness 与单 Agent 基线两条链路。

**默认强制演示模式**：门禁必须是确定性、离线、可复现的，而且不能取决于
运行者账号里还有没有额度（额度耗尽时每个模型调用都要等满超时重试，
门禁会从 2 秒拖成几分钟）。要跑真实模型门禁请显式加 ``--real-model``。

用法::

    python backend/scripts/check_eval_gates.py
    python backend/scripts/check_eval_gates.py --chains harness
    python backend/scripts/check_eval_gates.py --real-model
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# --real-model 必须在本文件导入 app.* 之前判定：配置对象在导入期就会读取环境
# 变量并缓存 settings，等到 main() 里再设环境变量就晚了。
if "--real-model" not in sys.argv:
    os.environ["LLM_MOCK_ENABLED"] = "true"

from app.core.db import init_db  # noqa: E402
from app.core.logging import setup_logging  # noqa: E402
from app.services.evaluation import (  # noqa: E402
    BASELINE,
    HARNESS,
    TARGETS,
    render_markdown,
    run_evaluation,
    write_report,
)

#: 指标判定规则：方向 + 目标值（与 evaluation.TARGETS 一致）
#:   "min" 表示越高越好（>= 目标值），"max" 表示越低越好（<= 目标值）
GATES: tuple[tuple[str, str, str, float], ...] = (
    ("任务成功率", "success_rate", "min", TARGETS["任务成功率"]),
    ("工具调用准确率", "tool_accuracy", "min", TARGETS["工具调用准确率"]),
    ("数值接地性", "grounding", "min", TARGETS["数值接地性"]),
    ("异常处置合规率", "compliance", "min", TARGETS["异常处置合规率"]),
    ("平均 Agent 步数", "avg_steps", "max", TARGETS["平均 Agent 步数"]),
    ("重规划成功率", "replan_rate", "min", TARGETS["重规划成功率"]),
    ("平均耗时（ms）", "avg_duration_ms", "max", TARGETS["平均耗时（ms）"]),
    ("人工审批拦截率", "approval_rate", "min", TARGETS["人工审批拦截率"]),
    ("路线合法率（先出库揽收后派送）", "route_validity", "min", TARGETS["路线合法率"]),
)

#: 真实模型模式下的单场景耗时上限（毫秒）；演示模式的严格目标见 TARGETS
REAL_LLM_DURATION_LIMIT_MS = 180_000.0


def main() -> int:
    """执行评测门禁。

    :return: 0 表示全部达标，1 表示有指标未达标
    """
    parser = argparse.ArgumentParser(description="评测回归门禁")
    parser.add_argument(
        "--chains", nargs="+", default=[HARNESS], choices=[HARNESS, BASELINE], help="要跑的链路"
    )
    parser.add_argument("--no-report", action="store_true", help="不写 Markdown 报告")
    parser.add_argument(
        "--real-model",
        action="store_true",
        help="调用真实大模型（默认强制演示模式，保证门禁确定性且不依赖账号额度）",
    )
    args = parser.parse_args()

    setup_logging()
    init_db()

    result = run_evaluation(tuple(args.chains))
    if not args.no_report:
        write_report(result)

    metrics = result["chains"].get(HARNESS)
    if metrics is None:
        print("门禁失败：没有 Harness 链路的评测结果")
        return 1

    print("\n=== 评测门禁（Harness 链路）===")
    failures: list[str] = []
    is_mock = bool(result.get("llm_mock"))
    for label, attr, direction, target in GATES:
        value = getattr(metrics, attr)
        # 耗时目标衡量的是"确定性编排链路"的延迟，只在演示模式下有意义；
        # 接了真实模型后端到端延迟由模型决定，改用宽松上限并标注。
        if attr == "avg_duration_ms" and not is_mock:
            limit = REAL_LLM_DURATION_LIMIT_MS
            print(
                f"{'PASS' if value <= limit else 'FAIL'}  {label:<16} {value:<10} "
                f"(要求 <= {limit}，真实模型模式下的宽松上限)"
            )
            if value > limit:
                failures.append(f"{label} {value} 超过 {limit}")
            continue
        ok = value >= target if direction == "min" else value <= target
        mark = "PASS" if ok else "FAIL"
        symbol = ">=" if direction == "min" else "<="
        print(f"{mark}  {label:<16} {value:<10} (要求 {symbol} {target})")
        if not ok:
            failures.append(f"{label} {value} 未满足 {symbol} {target}")

    if failures:
        print("\n门禁失败：")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("\n门禁通过：全部指标达标")
    print(render_markdown(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
