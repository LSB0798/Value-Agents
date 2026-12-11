# tests/unit/test_orchestrator_commands.py
"""Phase 5 v2.3：REPL 命令相关 API 测试。

覆盖：
  - undo：无 store / 有 pending / 正常调用
  - _last_store 在 run() 结束后被设置
  - 连续 undo 到空
"""

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage

from valueagents.orchestrators.conversational import (
    ConversationalOrchestrator,
    AskUserPending,
)
from valueagents.orchestrators.artifact_store import ArtifactStore


@pytest.fixture
def orch():
    o = ConversationalOrchestrator(
        registry=None, llm=None, config={}, verbose=False,
    )
    o._trace = []
    o._pending_targets = []
    o._user_skills = set()
    o._pending_ask = None
    o._no_auto_fill = False
    o._last_store = None
    return o


# ============================================================
# 1. undo 前置条件
# ============================================================

def test_undo_no_last_store(orch):
    """无 _last_store → False。"""
    assert orch._last_store is None
    assert orch.undo() is False


def test_undo_with_pending_returns_false(orch):
    """有 pending_ask 时不允许 undo。"""
    orch._pending_ask = AskUserPending(
        store=None, messages=[], adapter=None, next_step=3,
        target_skill="master_team", missing=[], artifacts_keys=[],
    )
    orch._last_store = ArtifactStore("AAPL", "2026-06-04")
    assert orch.undo() is False


# ============================================================
# 2. undo 正常路径
# ============================================================

def test_undo_after_one_merge(orch):
    """有 _last_store + 有 snapshot → 撤销成功。"""
    store = ArtifactStore("AAPL", "2026-06-04")
    store.merge({"market_report": "test"})
    orch._last_store = store

    assert orch.undo() is True
    assert not store.has("market_report")


def test_undo_twice_then_false(orch):
    """撤销一次后，第二次（无 snapshot）返回 False。"""
    store = ArtifactStore("AAPL", "2026-06-04")
    store.merge({"market_report": "test"})
    orch._last_store = store

    assert orch.undo() is True
    assert orch.undo() is False


# ============================================================
# 3. _last_store 在 run() 结束后被设置
# ============================================================

def test_run_sets_last_store():
    """run() 结束后 _last_store 被设置。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(
        content='{"action": "done", "answer": "done"}'
    )

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )
    orch.run("do nothing", "AAPL", "2026-06-04")

    assert orch._last_store is not None
    assert isinstance(orch._last_store, ArtifactStore)


def test_run_sets_last_store_on_pending_ask():
    """即使 run() 因 ask_first 暂停，_last_store 也被设置（finally 保证）。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(
        content='{"action": "call", "skill": "master_team", "args": {}}'
    )

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )
    orch.run("do something", "AAPL", "2026-06-04")

    # 虽暂停，但 finally 把 store 存下来了
    assert orch._last_store is not None


# ============================================================
# 4. 连续 run 会重置 _last_store
# ============================================================

def test_new_run_reuses_last_store_same_session():
    """v2.3.3：同 ticker + date 的两次 run 复用同一 store（store 非空时）。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(
        content='{"action": "done", "answer": "done"}'
    )

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )

    orch.run("first", "AAPL", "2026-06-04")
    store1 = orch._last_store
    # 🆕 v2.3.6：让 store 非空才能复用
    store1.merge({"market_report": "x"})

    orch.run("second", "AAPL", "2026-06-04")
    store2 = orch._last_store

    assert store1 is store2                # 同一 store
    assert orch._session_store is store1   # 且 session_store 也是同一对象


def test_new_run_creates_fresh_store_if_empty():
    """🆕 v2.3.6：空 store 不复用，新建。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(
        content='{"action": "done", "answer": "done"}'
    )

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )

    orch.run("first", "AAPL", "2026-06-04")
    store1 = orch._last_store
    assert len(store1) == 0    # 空 store

    orch.run("second", "AAPL", "2026-06-04")
    store2 = orch._last_store

    assert store1 is not store2    # 空 store 不复用 → 新 store


def test_new_run_creates_store_on_ticker_change():
    """v2.3.3：ticker 变化时新建 store。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(
        content='{"action": "done", "answer": "done"}'
    )

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )

    orch.run("first", "AAPL", "2026-06-04")
    store1 = orch._last_store

    orch.run("second", "GOOGL", "2026-06-04")
    store2 = orch._last_store

    assert store1 is not store2
    assert store2.ticker == "GOOGL"
