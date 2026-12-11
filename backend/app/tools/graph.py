"""配送网络图与 Dijkstra 最短路（确定性，无大模型参与）。

边权即里程（km）。全对最短路矩阵按需预计算并缓存，供路径与 ETA 工具复用。
"""
from __future__ import annotations

import heapq
import json
from dataclasses import dataclass
from pathlib import Path

from app.core.config import settings
from app.core.logging import get_logger
from app.harness.tool_registry import tool
from app.schemas.tools import GraphDistanceParams, GraphPathParams

logger = get_logger(__name__)


@dataclass(frozen=True)
class Node:
    """网络节点。"""

    id: str
    name: str
    x: float
    y: float
    type: str = "point"


class RoadNetwork:
    """无向带权配送网络。"""

    def __init__(self, data: dict) -> None:
        """从字典构造配送网络。

        :param data: ``{"nodes": [...], "edges": [...]}`` 结构
        """
        self.nodes: dict[str, Node] = {
            item["id"]: Node(
                id=item["id"],
                name=item.get("name", item["id"]),
                x=float(item.get("x", 0.0)),
                y=float(item.get("y", 0.0)),
                type=item.get("type", "point"),
            )
            for item in data.get("nodes", [])
        }
        self.adjacency: dict[str, list[tuple[str, int]]] = {node_id: [] for node_id in self.nodes}
        for edge in data.get("edges", []):
            source, target = edge["from"], edge["to"]
            weight = int(edge["distance"])
            if source in self.adjacency and target in self.adjacency:
                self.adjacency[source].append((target, weight))
                self.adjacency[target].append((source, weight))
        self._dist_cache: dict[str, dict[str, int]] = {}
        self._path_cache: dict[str, dict[str, list[str]]] = {}

    # ---------- 图算法 ----------

    def _dijkstra(self, source: str) -> dict[str, int]:
        """从单点出发求最短距离。

        :param source: 起点节点 ID
        :return: 节点 ID 到最短距离的映射
        """
        cached = self._dist_cache.get(source)
        if cached is not None:
            return cached
        dist: dict[str, int] = {source: 0}
        heap: list[tuple[int, str]] = [(0, source)]
        visited: set[str] = set()
        while heap:
            current, node = heapq.heappop(heap)
            if node in visited:
                continue
            visited.add(node)
            for neighbour, weight in self.adjacency.get(node, []):
                candidate = current + weight
                if candidate < dist.get(neighbour, 1 << 60):
                    dist[neighbour] = candidate
                    heapq.heappush(heap, (candidate, neighbour))
        self._dist_cache[source] = dist
        return dist

    def _shortest_path(self, source: str, target: str) -> list[str]:
        """求两点间最短路径（节点序列）。

        :param source: 起点节点 ID
        :param target: 终点节点 ID
        :return: 节点序列，不连通时返回空列表
        """
        if source not in self.nodes or target not in self.nodes:
            return []
        if source == target:
            return [source]
        dist = {source: 0}
        prev: dict[str, str] = {}
        heap: list[tuple[int, str]] = [(0, source)]
        visited: set[str] = set()
        while heap:
            current, node = heapq.heappop(heap)
            if node in visited:
                continue
            visited.add(node)
            if node == target:
                break
            for neighbour, weight in self.adjacency.get(node, []):
                candidate = current + weight
                if candidate < dist.get(neighbour, 1 << 60):
                    dist[neighbour] = candidate
                    prev[neighbour] = node
                    heapq.heappush(heap, (candidate, neighbour))
        if target not in dist:
            return []
        path = [target]
        while path[-1] != source:
            path.append(prev[path[-1]])
        path.reverse()
        return path

    def distance(self, source: str, target: str) -> int:
        """两点间最短距离。

        :param source: 起点节点 ID
        :param target: 终点节点 ID
        :return: 距离（km），不连通返回 -1
        """
        if source not in self.nodes or target not in self.nodes:
            return -1
        if source == target:
            return 0
        return self._dijkstra(source).get(target, -1)

    def shortest_path(self, source: str, target: str) -> tuple[list[str], int]:
        """两点间最短路径与距离。

        :param source: 起点节点 ID
        :param target: 终点节点 ID
        :return: (节点序列, 距离)
        """
        path = self._shortest_path(source, target)
        if not path:
            return [], -1
        return path, self.distance(source, target)

    def distance_matrix(self, nodes: list[str]) -> dict[str, dict[str, int]]:
        """求节点集合两两之间的最短距离矩阵。

        :param nodes: 节点 ID 列表
        :return: ``{起点: {终点: 距离}}``
        """
        result: dict[str, dict[str, int]] = {}
        for source in nodes:
            if source not in self.nodes:
                continue
            row = self._dijkstra(source)
            result[source] = {target: row.get(target, -1) for target in nodes if target in self.nodes}
        return result

    def node_name(self, node_id: str) -> str:
        """取节点名称。

        :param node_id: 节点 ID
        :return: 节点名称，未知节点返回 ID 本身
        """
        node = self.nodes.get(node_id)
        return node.name if node else node_id


_NETWORK: RoadNetwork | None = None


def load_network(path: str | Path | None = None) -> RoadNetwork:
    """从 JSON 文件加载配送网络。

    :param path: 配送网络文件路径，缺省取 ``data/road_network.json``
    :return: 配送网络对象
    """
    target = Path(path) if path else Path(settings.data_dir) / "road_network.json"
    data = json.loads(target.read_text(encoding="utf-8"))
    return RoadNetwork(data)


def get_network(path: str | Path | None = None) -> RoadNetwork:
    """获取进程内配送网络单例。

    :param path: 配送网络文件路径
    :return: 配送网络对象
    """
    global _NETWORK
    if _NETWORK is None:
        _NETWORK = load_network(path)
        logger.info("配送网络已加载：%d 个节点", len(_NETWORK.nodes))
    return _NETWORK


def reset_network() -> None:
    """清空配送网络缓存（测试用）。"""
    global _NETWORK
    _NETWORK = None


@tool(
    name="graph.shortest_path",
    description="查询两个节点之间的最短路径与里程",
    params_model=GraphPathParams,
)
def shortest_path(params: GraphPathParams) -> dict:
    """最短路工具。

    :param params: 查询参数
    :return: 路径与里程
    """
    network = get_network()
    path, distance = network.shortest_path(params.from_node, params.to_node)
    return {
        "from": params.from_node,
        "to": params.to_node,
        "path": path,
        "distance_km": distance,
    }


@tool(
    name="graph.distance_matrix",
    description="批量查询若干节点两两之间的最短里程",
    params_model=GraphDistanceParams,
)
def distance_matrix(params: GraphDistanceParams) -> dict:
    """距离矩阵工具。

    :param params: 查询参数
    :return: 距离矩阵
    """
    network = get_network()
    nodes = params.nodes or list(network.nodes)
    return {"nodes": nodes, "matrix": network.distance_matrix(nodes)}


__all__ = ["Node", "RoadNetwork", "load_network", "get_network", "reset_network"]
