"""EtaEstimator：计算 ETA、里程与履约成本。

所有数值由确定性工具计算（``eta.estimate`` + ``cost.calc``），
大模型只负责解释成本构成——和 Dispatcher 一样，模型不碰数字。
"""
from __future__ import annotations

from app.agents.base import Agent, AgentResult
from app.core.config import settings
from app.core.prompts import ETA_ESTIMATOR as SYSTEM_PROMPT
from app.tools.eta import merge_arrivals
from app.core.logging import get_logger

logger = get_logger(__name__)


class EtaEstimatorAgent(Agent):
    """ETA / 成本核算 Agent。"""

    name = "eta_estimator"
    action = "estimate_eta_cost"

    def run(self) -> AgentResult:
        """计算全部路线的 ETA 与成本。

        :return: 执行结果
        """
        routes = self.ctx.read("routes") or []
        couriers = {str(item.get("id")): item for item in (self.ctx.read("couriers") or [])}
        orders = {str(item.get("id")): item for item in (self.ctx.read("orders") or [])}
        anomalies = self.ctx.read("anomalies") or []

        # 异常按目标配送员归集，用于计算该车的异常罚金
        anomalies_by_courier: dict[str, int] = {}
        for anomaly in anomalies:
            target = str(anomaly.get("target_id", "") or "")
            if target:
                anomalies_by_courier[target] = anomalies_by_courier.get(target, 0) + 1

        estimates: list[dict] = []
        total_distance = 0.0
        total_duration = 0.0
        total_cost = 0.0
        distance_cost = 0.0
        labor_cost = 0.0
        late_count = 0
        for route in routes:
            courier_id = str(route.get("courier_id", ""))
            courier = couriers.get(courier_id, {})
            speed = float(courier.get("speed_kmh", 30.0) or 30.0)
            stops = [
                {
                    "node": str(stop.get("node", "")),
                    "order_id": str(stop.get("order_id", "")),
                    "kind": str(stop.get("kind", "delivery")),
                    "tw_end": float(stop.get("tw_end", 0.0) or 0.0),
                    "service_min": settings.service_time_min,
                }
                for stop in route.get("stops", [])
            ]
            start_hour = settings.shift_start_hour
            eta_result = self.ctx.call_tool(
                "eta.estimate",
                {
                    "courier_id": courier_id,
                    "speed_kmh": speed,
                    "start_node": str(route.get("start_node", "")),
                    "stops": stops,
                    "start_hour": start_hour,
                },
            )
            if not eta_result.ok:
                logger.warning("ETA 计算失败 %s: %s", courier_id, eta_result.error)
                continue
            estimate = eta_result.value
            load = sum(
                float(orders.get(str(order_id), {}).get("weight_kg", 0.0) or 0.0)
                for order_id in route.get("order_ids", [])
            )
            anomaly_count = anomalies_by_courier.get(courier_id, 0)
            cost_result = self.ctx.call_tool(
                "cost.calc",
                {
                    "distance_km": float(estimate.get("total_distance_km", 0.0)),
                    "duration_h": float(estimate.get("total_duration_h", 0.0)),
                    "load_kg": load,
                    "anomaly_count": anomaly_count,
                },
            )
            cost = cost_result.value if cost_result.ok else {}
            estimates.append(
                {
                    "courier_id": courier_id,
                    "total_distance_km": float(estimate.get("total_distance_km", 0.0)),
                    "total_duration_h": float(estimate.get("total_duration_h", 0.0)),
                    "finish_hour": float(estimate.get("finish_hour", 0.0)),
                    "finish_text": str(estimate.get("finish_text", "")),
                    "late_count": int(estimate.get("late_count", 0)),
                    "max_late_min": float(estimate.get("max_late_min", 0.0)),
                    "load_kg": round(load, 1),
                    "cost": cost,
                    "stops": estimate.get("stops", []),
                }
            )
            total_distance += float(estimate.get("total_distance_km", 0.0))
            total_duration += float(estimate.get("total_duration_h", 0.0))
            total_cost += float(cost.get("total", 0.0) or 0.0)
            distance_cost += float(cost.get("distance_cost", 0.0) or 0.0)
            labor_cost += float(cost.get("labor_cost", 0.0) or 0.0)
            late_count += int(estimate.get("late_count", 0))

        estimates.append(
            {
                "courier_id": "TOTAL",
                "total_distance_km": round(total_distance, 2),
                "total_duration_h": round(total_duration, 3),
                "load_kg": round(sum(item["load_kg"] for item in estimates), 1),
                "late_count": late_count,
                "cost": {
                    "distance_cost": round(distance_cost, 2),
                    "labor_cost": round(labor_cost, 2),
                    "penalty": 0.0,
                    "total": round(total_cost, 2),
                    "unit": "元",
                },
            }
        )

        cost_narration = self._explain_cost(total_distance, total_duration, total_cost, late_count)
        summary = (
            f"总里程 {round(total_distance, 1)} 公里，总工时 {round(total_duration, 2)} 小时，"
            f"成本 {round(total_cost, 2)} 元，迟单 {late_count} 条。{cost_narration}"
        )
        return AgentResult(
            agent=self.name,
            action=self.action,
            payload={
                "estimates": estimates,
                "routes": merge_arrivals(routes, estimates),
                "summary": summary,
            },
            writes={"estimates": estimates},
            summary=summary,
            prompt_tokens=self.ctx.prompt_tokens,
            completion_tokens=self.ctx.completion_tokens,
            llm_mock=self.ctx.llm_mock,
        )


    # ---------- 内部 ----------

    def _explain_cost(
        self, total_distance: float, total_duration: float, total_cost: float, late_count: int
    ) -> str:
        """调用大模型解释成本构成（演示模式退回模板）。

        模板里的每个数字都来自确定性工具输出，这样"数值接地"守卫才拦得住
        模型自己编出来的数字。

        :param total_distance: 总里程（km）
        :param total_duration: 总工时（小时）
        :param total_cost: 总成本（元）
        :param late_count: 超时单量
        :return: 成本构成说明
        """
        template = (
            f"履约成本由里程成本与人力成本构成：总里程 {round(total_distance, 1)} 公里，"
            f"总工时 {round(total_duration, 2)} 小时，合计 {round(total_cost, 2)} 元，"
            f"其中超时订单 {late_count} 条。"
        )
        if self.ctx.llm_mock:
            return template
        text = self.ctx.llm_text(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": template},
            ],
            mock_content=template,
        )
        return text or template


__all__ = ["EtaEstimatorAgent"]
