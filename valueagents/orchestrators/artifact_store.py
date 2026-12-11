# valueagents/orchestrators/artifact_store.py
"""
ArtifactStore — 对话式编排器的中间产物黑板。

职责：
  - 持有 ticker / end_date / artifacts（skill 的产物）
  - merge: 把 skill outputs 合并进来（过滤内部字段、空值）
  - get / has / keys: 只读访问
  - summary: 给 LLM 看的摘要（类型感知截断，防 prompt 膨胀）
  - cache: 同一 skill 同一 args 缓存结果，避免重复调用

不持有：
  - messages（会无限膨胀，不能进 artifact）
  - memory 对象（AgentState 字段，不属于产物）
  - _config / used_skills / sender（内部状态）
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Optional


# 不进入 artifact 的字段（中间过程 / 会无限膨胀 / 非产物）
_EXCLUDE_KEYS: set[str] = {
    # LangChain 消息列表：会无限累积
    "messages",
    # 运行时配置
    "_config",
    # memory 对象（阶段 4a 引入）
    "_bull_memory",
    "_bear_memory",
    "_trader_memory",
    "_invest_judge_memory",
    "_portfolio_manager_memory",
    # bull/bear researcher 的内部字段
    "used_skills",
    "bull_conclusions",
    "bear_conclusions",
    "bull_tool_decision",
    "bear_tool_decision",
    # trader 的内部字段
    "sender",
}


# 🆕 v2.3.4：后缀匹配的 key（master skill 产物）
# master skill 的 produces 为空，不应写入 artifacts。
# SkillAdapter._wrap_master_output 返回 {name}_signal / _confidence / _reasoning，
# 这些字段在 merge 时应被过滤。
_EXCLUDE_SUFFIXES: tuple[str, ...] = (
    "_signal",
    "_confidence",
    "_reasoning",
)


def _is_excluded(key: str) -> bool:
    """判断 key 是否应被排除。"""
    if key in _EXCLUDE_KEYS:
        return True
    if key.endswith(_EXCLUDE_SUFFIXES):
        return True
    return False


class ArtifactStore:
    """对话式编排器的中间产物黑板。

    Usage:
        store = ArtifactStore("GOOGL", "2026-06-20")
        store.merge({"market_report": "..."})
        assert store.has("market_report")
        print(store.summary())
    """

    def __init__(self, ticker: str, end_date: str, max_snapshots: int = 10):
        self.ticker = ticker
        self.end_date = end_date
        self.artifacts: dict[str, Any] = {}
        # skill_name::args_hash -> outputs，防重复调用
        self._cache: dict[str, dict[str, Any]] = {}
        # 🆕 v2.1：snapshot stack，每次 merge 前存一份
        self._snapshots: list[dict[str, Any]] = []
        self._max_snapshots = max_snapshots

    # ============================================================
    # 合并
    # ============================================================
    def merge(self, outputs: dict[str, Any]) -> dict[str, Any]:
        self._snapshots.append(dict(self.artifacts))
        if len(self._snapshots) > self._max_snapshots:
            self._snapshots.pop(0)

        written: dict[str, Any] = {}
        for k, v in outputs.items():
            if _is_excluded(k):             # 🆕 改用 _is_excluded
                continue
            if v is None or v == "":
                continue
            self.artifacts[k] = v
            written[k] = v
        return written

    # ============================================================
    # 只读访问
    # ============================================================
    def get(self, key: str, default: Any = None) -> Any:
        return self.artifacts.get(key, default)

    def has(self, key: str) -> bool:
        """key 存在且值非空。"""
        return key in self.artifacts and self.artifacts[key] not in (None, "")

    def keys(self) -> list[str]:
        return sorted(self.artifacts.keys())

    def to_dict(self) -> dict[str, Any]:
        """浅拷贝，供 SkillContext.artifacts 使用。"""
        return dict(self.artifacts)

    def clear(self) -> None:
        self.artifacts.clear()
        self._cache.clear()
        self._snapshots.clear()

    def undo(self) -> bool:
        """撤销最近一次 merge（回到上一个 snapshot）。

        Returns:
            True  — 成功回退
            False — 没有可回退的 snapshot

        v2.1 行为：
          - 清空 cache（cache 与 artifacts 不一致，保守起见全清）
          - 不改 _snapshots 的 max 限制（undo 不消耗配额）
        """
        if not self._snapshots:
            return False
        self.artifacts = self._snapshots.pop()
        # cache 与 artifacts 已经不一致，全部清掉
        # （下次同 skill + 同 args 会重新跑，但保证正确性）
        self._cache.clear()
        return True

    def snapshot_count(self) -> int:
        """当前可 undo 的次数。"""
        return len(self._snapshots)

    def __len__(self) -> int:
        return len(self.artifacts)

    def __contains__(self, key: str) -> bool:
        return self.has(key)

    def __repr__(self) -> str:
        return f"ArtifactStore(ticker={self.ticker!r}, date={self.end_date!r}, keys={self.keys()})"

    # ============================================================
    # 调用缓存：同一 skill 同一 args 不重复跑
    # ============================================================
    @staticmethod
    def _cache_key(skill_name: str, args: dict[str, Any]) -> str:
        try:
            args_str = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
        except Exception:
            args_str = str(sorted(args.items()))
        h = hashlib.md5(args_str.encode()).hexdigest()[:12]
        return f"{skill_name}::{h}"

    def cache_get(self, skill_name: str, args: dict[str, Any]) -> Optional[dict[str, Any]]:
        return self._cache.get(self._cache_key(skill_name, args))

    def cache_put(self, skill_name: str, args: dict[str, Any], outputs: dict[str, Any]) -> None:
        self._cache[self._cache_key(skill_name, args)] = dict(outputs)

    def cache_size(self) -> int:
        return len(self._cache)

    # ============================================================
    # 摘要（给 LLM 看）
    # ============================================================
    def summary(self, max_chars: int = 2000, per_key_chars: int = 300) -> str:
        """给 LLM 看的 artifacts 摘要。

        - str 值：单行化后截断到 per_key_chars
        - dict 值：只显示 keys（不展开内容）
        - list 值：只显示长度
        - 整体超过 max_chars 再截断

        Returns:
            多行文本，每行形如 `- market_report: All indicator data ...`
            空 store 返回 `(empty)`
        """
        if not self.artifacts:
            return "(empty)"

        lines: list[str] = []
        for k in self.keys():
            v = self.artifacts[k]
            lines.append(f"- {k}: {self._format_value(v, per_key_chars)}")

        text = "\n".join(lines)
        if len(text) > max_chars:
            text = text[: max_chars - 3] + "..."
        return text

    @staticmethod
    def _format_value(v: Any, limit: int) -> str:
        if isinstance(v, str):
            s = v.replace("\n", " ").strip()
            return s if len(s) <= limit else s[: limit - 3] + "..."
        if isinstance(v, dict):
            keys = list(v.keys())
            shown = keys[:8]
            extra = "..." if len(keys) > 8 else ""
            return f"<dict keys={shown}{extra}>"
        if isinstance(v, list):
            return f"<list len={len(v)}>"
        return repr(v)[:limit]

    # ============================================================
    # 诊断
    # ============================================================
    def stats(self) -> dict[str, Any]:
        """给调试用：各 key 的字符数 / 类型。"""
        return {
            k: {
                "type": type(v).__name__,
                "size": len(v) if hasattr(v, "__len__") else None,
            }
            for k, v in self.artifacts.items()
        }
