# tests/unit/test_orchestrator_ask_first.py
"""Phase 5 v2.3：ask_first 状态机单元测试。

覆盖：
  - pending 状态查询（has_pending_ask / get_pending_ask_summary）
  - cancel_pending 清理
  - resolve_pending 兼容旧接口
  - set_no_auto_fill 严格模式
  - render_trace 显示 pending 段落
  - 集成：run() 触发 ask_first / 用户要求跳过 / 严格模式跳过
  - 集成：run(continue_pending=True) 恢复
"""

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, SystemMessage

from valueagents.orchestrators.conversational import (
    ConversationalOrchestrator,
    AskUserPending,
    TraceEvent,
)
from valueagents.orchestrators.artifact_store import ArtifactStore


# ============================================================
# Fixtures
# ============================================================

@pytest.fixture
def orch():
    """轻量构造：不依赖真实 registry / llm。"""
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


def _make_pending(target: str = "master_team") -> AskUserPending:
    """构造合法的 AskUserPending（messages 非空、adapter 非 None，避免 run() 崩）。"""
    return AskUserPending(
        store=ArtifactStore("AAPL", "2026-06-04"),
        messages=[SystemMessage(content="init")],
        adapter=MagicMock(),
        next_step=3,
        target_skill=target,
        missing=["market_report", "sentiment_report",
                 "news_report", "fundamentals_report"],
        artifacts_keys=[],
    )


# ============================================================
# 1. pending 状态查询
# ============================================================

def test_has_pending_ask_initially_false(orch):
    assert orch.has_pending_ask() is False


def test_has_pending_ask_when_set(orch):
    orch._pending_ask = _make_pending()
    assert orch.has_pending_ask() is True


def test_get_pending_ask_summary_empty(orch):
    assert orch.get_pending_ask_summary() == ""


def test_get_pending_ask_summary_contains_fields(orch):
    orch._pending_ask = _make_pending()
    summary = orch.get_pending_ask_summary()
    assert "master_team" in summary
    assert "market_report" in summary
    assert "fundamentals_report" in summary
    assert ":yes" in summary
    assert ":no" in summary


# ============================================================
# 2. cancel_pending
# ============================================================

def test_cancel_pending_no_pending(orch):
    msg = orch.cancel_pending()
    assert "没有待确认" in msg


def test_cancel_pending_clears_pending(orch):
    orch._pending_ask = _make_pending()
    msg = orch.cancel_pending()
    assert "已取消" in msg
    assert "master_team" in msg
    assert orch.has_pending_ask() is False


# ============================================================
# 3. resolve_pending（兼容旧接口）
# ============================================================

def test_resolve_pending_true_keeps_pending(orch):
    """旧接口 approved=True 不清 pending（由 run(continue_pending=True) 清）。"""
    orch._pending_ask = _make_pending()
    msg = orch.resolve_pending(True)
    assert "已批准" in msg
    assert orch.has_pending_ask() is True


def test_resolve_pending_false_clears(orch):
    orch._pending_ask = _make_pending()
    msg = orch.resolve_pending(False)
    assert "已取消" in msg
    assert orch.has_pending_ask() is False


def test_resolve_pending_no_pending(orch):
    assert "没有待确认" in orch.resolve_pending(True)


# ============================================================
# 4. set_no_auto_fill
# ============================================================

def test_set_no_auto_fill_on(orch):
    orch.set_no_auto_fill(True)
    assert orch._no_auto_fill is True
    assert orch._no_auto_fill_disabled_target("master_team") is True


def test_set_no_auto_fill_off(orch):
    orch.set_no_auto_fill(False)
    assert orch._no_auto_fill is False
    assert orch._no_auto_fill_disabled_target("master_team") is False


# ============================================================
# 5. render_trace 显示 pending
# ============================================================

def test_render_trace_with_pending(orch):
    orch._trace = [TraceEvent(step=1, event="done")]
    orch._pending_ask = _make_pending()
    text = orch.render_trace()
    assert "等待用户确认" in text
    assert "master_team" in text
    assert ":yes" in text
    assert ":no" in text


def test_render_trace_without_pending(orch):
    orch._trace = [TraceEvent(step=1, event="done")]
    text = orch.render_trace()
    assert "等待用户确认" not in text


# ============================================================
# 6. 集成：run() 触发 ask_first
# ============================================================

def test_run_triggers_ask_first():
    """LLM 调 master_team + 前置缺失 + 用户没明确要求 → 触发暂停。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(
        content='{"action": "call", "skill": "master_team", "args": {}}'
    )

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )
    result = orch.run("do something", "AAPL", "2026-06-04")
    assert result.startswith("__ASK_USER__:ask_first:")
    assert "master_team" in result

    assert orch.has_pending_ask() is True
    assert orch._pending_ask.target_skill == "master_team"
    assert "market_report" in orch._pending_ask.missing


def test_run_skips_ask_first_for_user_named():
    """用户明确说 master_team → 不触发 ask_first，走 rejection。"""
    mock_llm = MagicMock()
    mock_llm.invoke.side_effect = [
        AIMessage(content='{"action": "call", "skill": "master_team", "args": {}}'),
        AIMessage(content='{"action": "done", "answer": "gave up"}'),
    ]

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )
    # query 含 "master team"（下划线转空格后命中）
    result = orch.run("跑 master team", "AAPL", "2026-06-04")

    assert not result.startswith("__ASK_USER__")
    assert "master_team" in orch._user_skills


def test_run_skips_ask_first_in_strict_mode():
    """严格模式下 ask_first 不触发，走 rejection。"""
    mock_llm = MagicMock()
    mock_llm.invoke.side_effect = [
        AIMessage(content='{"action": "call", "skill": "master_team", "args": {}}'),
        AIMessage(content='{"action": "done", "answer": "strict-mode done"}'),
    ]

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )
    orch.set_no_auto_fill(True)
    result = orch.run("do something", "AAPL", "2026-06-04")

    assert not result.startswith("__ASK_USER__")
    assert orch.has_pending_ask() is False


# ============================================================
# 7. 集成：run(continue_pending=True) 恢复
# ============================================================

def test_run_continue_pending_no_pending():
    """无 pending 时 continue_pending=True 返回提示。"""
    orch = ConversationalOrchestrator(None, None, {})
    result = orch.run("", "AAPL", "2026-06-04", continue_pending=True)
    assert "no pending ask" in result


def test_run_continue_pending_resumes():
    """continue_pending=True 恢复 pending，把 target 加入 user_skills。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(
        content='{"action": "done", "answer": "resumed and finished"}'
    )

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )
    orch._pending_ask = _make_pending(target="master_team")

    result = orch.run("", "AAPL", "2026-06-04", continue_pending=True)

    assert "resumed and finished" in result
    assert "master_team" in orch._user_skills
    assert orch.has_pending_ask() is False
