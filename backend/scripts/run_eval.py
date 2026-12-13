"""评测脚本：在 10 个固定场景上跑两条链路，输出指标与 Markdown 报告。

**默认走演示模式**（确定性模板，指标可逐位复现、离线可跑）。
要跑真实模型必须显式加 ``--real-model`` —— 否则评测结果会随模型版本、
网络与账号额度漂移，门禁就没法当回归用。

用法::

    python backend/scripts/run_eval.py                              # 演示模式（默认）
    python backend/scripts/run_eval.py --chains harness
    python backend/scripts/run_eval.py --name eval_mock
    python backend/scripts/run_eval.py --real-model --name eval_with_llm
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
        "--real-model",
        action="store_true",
        help="调用真实大模型（默认走演示模式，保证可复现与离线可跑）",
    )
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
