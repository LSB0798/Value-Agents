# tests/unit/test_orchestrator_session.py
"""Phase 5 v2.3.3：跨 run 会话连续性测试。

覆盖：
  - _is_new_topic_request 关键词匹配
  - 第一次 run 创建 session_store
  - 第二次 run 复用 session_store
  - ticker / date 变化时新建
  - 「新话题」清空 session
  - clear_session() 清空所有状态
  - render_trace() 显示 session 状态
  - trace 在复用 session 时保留
"""

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage

from valueagents.orchestrators.conversational import (
    ConversationalOrchestrator, TraceEvent,
)
from valueagents.orchestrators.artifact_store import ArtifactStore


@pytest.fixture
def orch():
    o = ConversationalOrchestrator(
        registry=MagicMock(), llm=None, config={}, verbose=False,
    )
    o._trace = []
    o._pending_targets = []
    o._user_skills = set()
    o._pending_ask = None
    o._pending_rejection = None
    o._no_auto_fill = False
    o._last_store = None
    o._session_store = None
    return o


def _make_mock_llm(*actions):
    """构造 mock LLM，依次返回 actions。"""
    mock = MagicMock()
    mock.invoke.side_effect = [
        AIMessage(content=a) for a in actions
    ]
    return mock


# ============================================================
# 1. _is_new_topic_request
# ============================================================

@pytest.mark.parametrize("query", [
    "新话题", "重新开始", "清空", "重置", "从零开始",
    "换个分析", "新的分析",
    "new topic", "restart", "reset", "clear", "start over",
])
def test_is_new_topic_request_positive(query):
    assert ConversationalOrchestrator._is_new_topic_request(query) is True


@pytest.mark.parametrize("query", [
    "继续", "接着跑", "跑个 market", "分析一下 AAPL",
    "continue", "next step", "run analysis",
])
def test_is_new_topic_request_negative(query):
    assert ConversationalOrchestrator._is_new_topic_request(query) is False


# ============================================================
# 2. 第一次 run 创建 session_store
# ============================================================

def test_first_run_creates_session(orch):
    """第一次 run 后 _session_store 被设置。"""
    orch.llm = _make_mock_llm(
        '{"action": "done", "answer": "ok"}',
    )
    orch.run("跑点什么", "AAPL", "2026-08-19")
    assert orch._session_store is not None
    assert orch._session_store.ticker == "AAPL"
    assert orch._session_store.end_date == "2026-08-19"


# ============================================================
# 3. 第二次 run 复用 session_store
# ============================================================

def test_second_run_reuses_session(orch):
    """同 ticker + date 的第二次 run 复用同一个 store（store 非空时）。"""
    orch.llm = _make_mock_llm(
        '{"action": "done", "answer": "first"}',
        '{"action": "done", "answer": "second"}',
    )
    orch.run("跑 market", "AAPL", "2026-08-19")
    first_store = orch._session_store
    assert first_store is not None
    # 🆕 v2.3.6：模拟有产出，让 store 非空（空 store 不复用）
    first_store.merge({"market_report": "x"})
    assert len(first_store) > 0

    orch.run("继续", "AAPL", "2026-08-19")
    # 同一个 store 对象
    assert orch._session_store is first_store


def test_second_run_creates_new_session_if_empty(orch):
    """🆕 v2.3.6：空 store 不复用，第二次 run 新建。"""
    orch.llm = _make_mock_llm(
        '{"action": "done", "answer": "first"}',
        '{"action": "done", "answer": "second"}',
    )
    orch.run("跑 market", "AAPL", "2026-08-19")
    first_store = orch._session_store
    assert len(first_store) == 0   # 空 store

    orch.run("继续", "AAPL", "2026-08-19")
    # 空 store 不复用 → 新 store
    assert orch._session_store is not first_store


def test_reuse_merges_user_skills(orch):
    """复用时合并 user_skills，不清空。"""
    orch.llm = _make_mock_llm(
        '{"action": "done", "answer": "first"}',
        '{"action": "done", "answer": "second"}',
    )
    orch.run("跑 market", "AAPL", "2026-08-19")
    # 🆕 v2.3.6：让 store 非空才能复用
    orch._session_store.merge({"market_report": "x"})
    assert "market_analyst" in orch._user_skills

    orch.run("跑 news", "AAPL", "2026-08-19")
    # 两次的 skills 都在
    assert "market_analyst" in orch._user_skills
    assert "news_analyst" in orch._user_skills


def test_reuse_keeps_trace(orch):
    """复用时 trace 保留（视觉上连续）。"""
    orch.llm = _make_mock_llm(
        '{"action": "done", "answer": "first"}',
        '{"action": "done", "answer": "second"}',
    )
    orch.run("跑 market", "AAPL", "2026-08-19")
    # 🆕 v2.3.6：让 store 非空才能复用
    orch._session_store.merge({"market_report": "x"})
    first_trace_len = len(orch._trace)
    assert first_trace_len > 0

    orch.run("继续", "AAPL", "2026-08-19")
    # trace 累积（至少不比原来少）
    assert len(orch._trace) >= first_trace_len


# ============================================================
# 4. ticker / date 变化时新建
# ============================================================

def test_ticker_change_creates_new_session(orch):
    """ticker 变化 → 新建 store。"""
    orch.llm = _make_mock_llm(
        '{"action": "done", "answer": "aapl"}',
        '{"action": "done", "answer": "googl"}',
    )
    orch.run("跑 market", "AAPL", "2026-08-19")
    first_store = orch._session_store

    orch.run("跑 market", "GOOGL", "2026-08-19")
    assert orch._session_store is not first_store
    assert orch._session_store.ticker == "GOOGL"


def test_date_change_creates_new_session(orch):
    """date 变化 → 新建 store。"""
    orch.llm = _make_mock_llm(
        '{"action": "done", "answer": "d1"}',
        '{"action": "done", "answer": "d2"}',
    )
    orch.run("跑 market", "AAPL", "2026-08-19")
    first_store = orch._session_store

    orch.run("继续", "AAPL", "2026-08-20")
    assert orch._session_store is not first_store
    assert orch._session_store.end_date == "2026-08-20"


# ============================================================
# 5. 「新话题」清空 session
# ============================================================

def test_new_topic_clears_session(orch):
    """「新话题」→ 新建空 store。"""
    orch.llm = _make_mock_llm(
        '{"action": "done", "answer": "first"}',
        '{"action": "done", "answer": "fresh"}',
    )
    orch.run("跑 market", "AAPL", "2026-08-19")
    # 手动加 artifact 模拟真实产出
    orch._session_store.merge({"market_report": "x"})
    assert len(orch._session_store) > 0

    orch.run("新话题：重新开始", "AAPL", "2026-08-19")
    # 新 store（空）
    assert len(orch._session_store) == 0


# ============================================================
# 6. clear_session()
# ============================================================

def test_clear_session_returns_count(orch):
    """clear_session 返回清空的 artifact 数。"""
    store = ArtifactStore("AAPL", "2026-08-19")
    store.merge({"market_report": "x", "news_report": "y"})
    orch._session_store = store
    orch._trace = [TraceEvent(step=1, event="done")]

    count = orch.clear_session()
    assert count == 2
    assert orch._session_store is None
    assert len(orch._trace) == 0


def test_clear_session_idempotent(orch):
    """空 session 再 clear → 返回 0，不报错。"""
    count = orch.clear_session()
    assert count == 0


# ============================================================
# 7. render_trace 显示 session 状态
# ============================================================

def test_render_trace_shows_session(orch):
    """有 session_store 时 trace 显示会话状态。"""
    store = ArtifactStore("AAPL", "2026-08-19")
    store.merge({"market_report": "x"})
    orch._session_store = store
    orch._trace = [TraceEvent(step=1, event="done")]

    text = orch.render_trace()
    assert "会话状态" in text
    assert "1 个" in text
    assert ":clear" in text


def test_render_trace_no_session(orch):
    """无 session_store 时 trace 不显示会话状态。"""
    orch._trace = [TraceEvent(step=1, event="done")]
    text = orch.render_trace()
    assert "会话状态" not in text
