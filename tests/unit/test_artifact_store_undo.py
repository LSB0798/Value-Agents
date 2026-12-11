# tests/unit/test_artifact_store_undo.py
"""Phase 5 v2.1：ArtifactStore snapshot / undo 单元测试。

覆盖：
  - merge 一次后 undo → artifacts 恢复
  - merge 两次后 undo → 回到第一次 merge 后的状态
  - 空 store undo → False
  - 连续 undo 到空 → 最后一次返回 False
  - max_snapshots 限制（超出时 pop 最老的）
  - undo 后 cache 被清
  - clear 清空 snapshot
"""

import pytest

from valueagents.orchestrators.artifact_store import ArtifactStore


@pytest.fixture
def store():
    return ArtifactStore("AAPL", "2026-03-03")


# ============================================================
# 1. 基本 undo
# ============================================================

def test_undo_after_one_merge(store):
    """merge 一次后 undo → artifacts 恢复为空。"""
    store.merge({"market_report": "test"})
    assert store.has("market_report")
    assert store.snapshot_count() == 1

    ok = store.undo()
    assert ok is True
    assert not store.has("market_report")
    assert store.snapshot_count() == 0


def test_undo_after_two_merges(store):
    """merge 两次后 undo → 回到只有第一次 merge 后的状态。"""
    store.merge({"market_report": "a"})
    store.merge({"news_report": "b"})
    assert store.has("market_report")
    assert store.has("news_report")

    store.undo()
    assert store.has("market_report")
    assert not store.has("news_report")

    store.undo()
    assert not store.has("market_report")
    assert store.snapshot_count() == 0


def test_undo_empty_store(store):
    """空 store undo → False。"""
    assert store.undo() is False
    assert store.snapshot_count() == 0


def test_undo_until_empty(store):
    """连续 undo 到空后，再 undo 返回 False。"""
    store.merge({"market_report": "a"})
    store.merge({"news_report": "b"})

    assert store.undo() is True
    assert store.undo() is True
    assert store.undo() is False   # 已经没有 snapshot


# ============================================================
# 2. max_snapshots 限制
# ============================================================

def test_max_snapshots_limit():
    """超过 max_snapshots 时，最老的 snapshot 被丢弃。"""
    store = ArtifactStore("AAPL", "2026-03-03", max_snapshots=3)

    # merge 5 次，但只保留最近 3 个 snapshot
    for i in range(5):
        store.merge({f"report_{i}": f"value_{i}"})

    assert store.snapshot_count() == 3

    # undo 3 次后，只能回到 merge 2 次后的状态（即只有 report_0, report_1）
    store.undo()   # 回到 merge 4 次后
    store.undo()   # 回到 merge 3 次后
    store.undo()   # 回到 merge 2 次后

    assert store.snapshot_count() == 0
    assert store.has("report_0")
    assert store.has("report_1")
    assert not store.has("report_2")   # 第 3 次 merge 的结果已被"遗忘"
    assert not store.has("report_3")
    assert not store.has("report_4")


# ============================================================
# 3. undo 后 cache 被清
# ============================================================

def test_undo_clears_cache(store):
    """undo 后 cache 被清空（避免 cache 与 artifacts 不一致）。"""
    store.merge({"market_report": "a"})
    store.cache_put("market_analyst", {}, {"market_report": "cached"})
    assert store.cache_size() == 1

    store.undo()
    assert store.cache_size() == 0


# ============================================================
# 4. merge 跳过 None / 空串 / _EXCLUDE_KEYS 时 snapshot 也要存
# ============================================================

def test_merge_with_only_excluded_keys_still_snapshots(store):
    """即使 outputs 全被过滤，snapshot 也要存（一致性：每次 merge 对应一个 snapshot）。"""
    store.merge({"market_report": "a"})
    written = store.merge({"messages": "should be excluded", "used_skills": {}})

    # 没有实际写入，但 snapshot 存了
    assert written == {}
    assert store.snapshot_count() == 2

    # undo 后仍然只有 market_report
    store.undo()
    assert store.has("market_report")


# ============================================================
# 5. clear 清空 snapshot
# ============================================================

def test_clear_clears_snapshots(store):
    """clear 后 snapshot_count 归零。"""
    store.merge({"market_report": "a"})
    store.merge({"news_report": "b"})
    assert store.snapshot_count() == 2

    store.clear()
    assert store.snapshot_count() == 0
    assert not store.has("market_report")
    assert not store.has("news_report")
