"""黑板：带版本号的共享状态容器。

规则：

- Agent 只能读全量、只写自己负责的 key；
- 写入需声明 writer，越权写入抛 :class:`WritePermissionError`；
- 乐观并发校验失败抛 :class:`BlackboardConflict`，交由 Supervisor 处理。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.core.logging import get_logger

logger = get_logger(__name__)


class BlackboardError(Exception):
    """黑板相关异常基类。"""


class WritePermissionError(BlackboardError):
    """越权写入（写了不属于自己的 key）。"""


class BlackboardConflict(BlackboardError):
    """写入冲突（版本不匹配或被他人占用）。"""


#: key 的归属：key -> 允许写入的 writer 列表
KEY_OWNERS: dict[str, tuple[str, ...]] = {
    "orders_raw": ("scenario_loader",),
    "nodes": ("scenario_loader",),
    "vehicles": ("scenario_loader",),
    "anomaly_plan": ("scenario_loader", "supervisor"),
    "orders": ("order_parser",),
    "assignments": ("dispatcher", "supervisor"),
    "dispatch_summary": ("dispatcher",),
    "routes": ("router", "supervisor"),
    "estimates": ("eta_estimator",),
    "anomalies": ("anomaly_detector",),
    "actions": ("resolver", "supervisor"),
    "actions_summary": ("resolver", "supervisor"),
    "handled_anomalies": ("supervisor",),
    "human_feedback": ("supervisor",),
    "report": ("reporter",),
    "grounding": ("supervisor",),
}

#: 标识符模式，用于收集已知 ID
IDENTIFIER_RE = re.compile(r"\b(?:N\d{2,3}|V\d{2,3}|ORD-\d{3,6})\b")


@dataclass
class Entry:
    """黑板中的一个键值条目。"""

    value: Any
    version: int
    writer: str
    updated_at: str
    history: list[str] = field(default_factory=list)


class Blackboard:
    """共享状态容器。"""

    def __init__(self, owners: dict[str, tuple[str, ...] | str] | None = None) -> None:
        """构造黑板。

        :param owners: key 归属表，缺省用 :data:`KEY_OWNERS`
        """
        raw = owners or KEY_OWNERS
        self.owners: dict[str, tuple[str, ...]] = {
            key: (value if isinstance(value, tuple) else (value,)) for key, value in raw.items()
        }
        self._entries: dict[str, Entry] = {}
        self._version = 0

    # ---------- 读写 ----------

    def owner(self, key: str) -> tuple[str, ...]:
        """返回 key 的归属 agent 列表。

        :param key: 键名
        :return: 归属 agent 名元组，未登记的 key 返回空元组
        """
        return self.owners.get(key, ())

    def read(self, key: str, default: Any = None) -> Any:
        """读取一个键。

        :param key: 键名
        :param default: 缺省值
        :return: 键值
        """
        entry = self._entries.get(key)
        return entry.value if entry else default

    def write(self, key: str, value: Any, writer: str, expected_version: int | None = None) -> int:
        """写入一个键。

        :param key: 键名
        :param value: 值
        :param writer: 写入者（必须是该 key 的归属 agent）
        :param expected_version: 期望的当前版本，用于乐观并发校验
        :return: 写入后的版本号
        :raises WritePermissionError: 越权写入
        :raises BlackboardConflict: 版本冲突
        """
        expected_owners = self.owners.get(key)
        if expected_owners is None:
            raise WritePermissionError(f"未登记的键：{key}")
        if writer not in expected_owners:
            raise WritePermissionError(
                f"{writer} 无权写入 {key}（归属：{', '.join(expected_owners)}）"
            )
        current = self._entries.get(key)
        if current is not None and expected_version is not None and current.version != expected_version:
            raise BlackboardConflict(
                f"{key} 版本冲突：当前 {current.version}，期望 {expected_version}（写入者 {current.writer}）"
            )
        if current is not None and current.writer not in expected_owners:
            raise BlackboardConflict(f"{key} 已被 {current.writer} 占用")
        self._version += 1
        stamp = datetime.now().isoformat(timespec="seconds")
        entry = self._entries.get(key)
        if entry is None:
            entry = Entry(value=value, version=0, writer=writer, updated_at=stamp)
            self._entries[key] = entry
        entry.value = value
        entry.version += 1
        entry.writer = writer
        entry.updated_at = stamp
        entry.history.append(stamp)
        logger.debug("黑板写入 %s by %s (v%s)", key, writer, entry.version)
        return entry.version

    def has(self, key: str) -> bool:
        """判断键是否存在。

        :param key: 键名
        :return: 存在返回 True
        """
        return key in self._entries

    def version(self, key: str) -> int:
        """返回键的当前版本。

        :param key: 键名
        :return: 版本号，不存在时返回 0
        """
        entry = self._entries.get(key)
        return entry.version if entry else 0

    def keys(self) -> list[str]:
        """列出所有已写入的键。

        :return: 键名列表
        """
        return sorted(self._entries)

    # ---------- 快照与恢复 ----------

    def snapshot(self) -> dict[str, dict]:
        """导出可 JSON 化的快照。

        :return: ``{key: {value, version, writer, updated_at}}``
        """
        return {
            key: {
                "value": entry.value,
                "version": entry.version,
                "writer": entry.writer,
                "updated_at": entry.updated_at,
            }
            for key, entry in self._entries.items()
        }

    def restore(self, snapshot: dict[str, dict]) -> None:
        """从快照恢复黑板（断点续跑用）。

        :param snapshot: :meth:`snapshot` 的输出
        """
        self._entries = {}
        for key, payload in (snapshot or {}).items():
            self._entries[key] = Entry(
                value=payload.get("value"),
                version=int(payload.get("version", 0)),
                writer=payload.get("writer", ""),
                updated_at=payload.get("updated_at", ""),
            )
            self._version = max(self._version, int(payload.get("version", 0)))

    # ---------- 派生数据 ----------

    def numbers(self) -> list[float]:
        """收集黑板中出现的全部数值（含集合长度），作为数值接地的白名单。

        :return: 数值列表
        """
        collected: list[float] = []

        def walk(value: Any) -> None:
            if isinstance(value, bool):
                return
            if isinstance(value, (int, float)):
                collected.append(float(value))
                return
            if isinstance(value, dict):
                collected.append(float(len(value)))
                for item in value.values():
                    walk(item)
                return
            if isinstance(value, (list, tuple)):
                collected.append(float(len(value)))
                for item in value:
                    walk(item)

        for entry in self._entries.values():
            walk(entry.value)
            if isinstance(entry.value, (list, tuple, dict)):
                collected.append(float(len(entry.value)))
        return collected

    def identifiers(self) -> list[str]:
        """收集黑板中出现过的标识符（节点 / 车辆 / 订单 ID）。

        :return: 标识符列表
        """
        found: set[str] = set()

        def walk(value: Any) -> None:
            if isinstance(value, str):
                found.update(IDENTIFIER_RE.findall(value))
            elif isinstance(value, dict):
                for item in value.values():
                    walk(item)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    walk(item)

        for entry in self._entries.values():
            walk(entry.value)
        return sorted(found)


__all__ = [
    "Blackboard",
    "Entry",
    "BlackboardError",
    "WritePermissionError",
    "BlackboardConflict",
    "KEY_OWNERS",
]
