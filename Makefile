# 便捷命令（Docker 版；本机若无 GNU make，可用 scripts/ 下的等价脚本）
#
# 说明：make 未安装时，直接使用等价命令：
#   python backend/scripts/generate_data.py    # 造数据
#   python backend/scripts/seed.py             # 写 SQLite
#   python backend/scripts/run_eval.py         # 评测并出报告
#   python backend/scripts/run_demo.py         # 跑一次完整履约调度 + 异常闭环
#   bash scripts/smoke_test.sh                 # 接口冒烟
#   cd backend && python -m pytest -q          # 单元测试

.PHONY: help data seed up down logs test eval eval-real eval-gate demo smoke smoke-docker web-up web-down clean

help:
	@echo "make data   生成合成数据（配送网络/订单/配送员/异常/场景）"
	@echo "make seed   把场景数据写入 SQLite"
	@echo "make up     启动 API 服务（首次会构建镜像）"
	@echo "make down   停止服务"
	@echo "make logs   查看日志"
	@echo "make test   运行后端单元测试"
	@echo "make eval   运行评测（演示模式，确定性可复现）并生成 reports/eval_latest.md"
	@echo "make eval-real  运行评测（真实模型，需配 LLM_API_KEY，结果不随仓提交）"
	@echo "make demo   跑一次完整履约调度 + 异常闭环（控制台打印轨迹）"
	@echo "make smoke  执行接口冒烟测试"
	@echo "make smoke-docker  对 Docker 容器（8010 端口）执行接口冒烟测试"
	@echo "make web-up  只启动独立前端（nginx 静态托管，8020 端口）"
	@echo "make web-down  停止独立前端"
	@echo "make clean  停止服务并清空数据卷"

data:
	docker compose run --rm api python scripts/generate_data.py

seed:
	docker compose run --rm api python scripts/seed.py

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

test:
	docker compose run --rm api python -m pytest -q

eval:
	docker compose run --rm api python scripts/run_eval.py

# 真实模型那一份（需在 .env 配好 LLM_API_KEY；带随机性，不随仓提交）
eval-real:
	docker compose run --rm api python scripts/run_eval.py --real-model --name eval_with_llm

eval-gate:
	docker compose run --rm api python scripts/check_eval_gates.py

demo:
	docker compose run --rm api python scripts/run_demo.py

smoke:
	bash scripts/smoke_test.sh

smoke-docker:
	BASE_URL=http://127.0.0.1:8010 bash scripts/smoke_test.sh

web-up:
	docker compose up -d --build web

web-down:
	docker compose stop web

clean:
	docker compose down -v
