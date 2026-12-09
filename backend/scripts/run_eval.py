"""评测脚本：在 10 个固定场景上跑两条链路，输出指标与 Markdown 报告。

用法::

    python backend/scripts/run_eval.py
    python backend/scripts/run_eval.py --chains harness
    python backend/scripts/run_eval.py --name eval_with_llm
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.db import init_db  # noqa: E402
from app.core.logging import setup_logging  # noqa: E402
from app.services.evaluation import (  # noqa: E402
    BASELINE,
    HARNESS,
    render_markdown,
    run_evaluation,
    write_report,
)


def main() -> None:
    """执行评测并打印结果。"""
    parser = argparse.ArgumentParser(description="多智能体调度系统评测")
    parser.add_argument(
        "--chains",
        nargs="+",
        default=[HARNESS, BASELINE],
        choices=[HARNESS, BASELINE],
        help="要跑的链路",
    )
    parser.add_argument("--no-report", action="store_true", help="不写 Markdown 报告")
    parser.add_argument(
        "--name",
        default="eval_latest",
        help="报告文件名主干（不含扩展名）；演示模式与真实模型可并列保存",
    )
    args = parser.parse_args()

    setup_logging()
    init_db()

    result = run_evaluation(tuple(args.chains))
    print(render_markdown(result))
    if not args.no_report:
        path = write_report(result, name=args.name)
        print(f"报告已写入：{path}")


if __name__ == "__main__":
    main()
