# tests/unit/test_orchestrator_rejection_resume.py
"""Phase 5 v2.3.1：rejection 后 :yes 恢复 + B 修复的测试。"""

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from valueagents.orchestrators.conversational import (
    ConversationalOrchestrator, AskUserPending,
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
    return o


# ============================================================
# 1. has_pending_rejection / has_any_pending
# ============================================================

def test_has_pending_rejection_initially_false(orch):
    assert orch.has_pending_rejection() is False


def test_has_pending_rejection_when_set(orch):
    orch._pending_rejection = AskUserPending(
        store=None, messages=[], adapter=None, next_step=1,
        target_skill="", missing=[], artifacts_keys=[],
        kind="rejection", pending_targets=["research_team"],
    )
    assert orch.has_pending_rejection() is True


def test_has_any_pending_both_false(orch):
    assert orch.has_any_pending() is False


def test_has_any_pending_ask(orch):
    orch._pending_ask = AskUserPending(
        store=None, messages=[], adapter=None, next_step=1,
        target_skill="master_team", missing=[], artifacts_keys=[],
    )
    assert orch.has_any_pending() is True


def test_has_any_pending_rejection(orch):
    orch._pending_rejection = AskUserPending(
        store=None, messages=[], adapter=None, next_step=1,
        target_skill="", missing=[], artifacts_keys=[],
        kind="rejection", pending_targets=["research_team"],
    )
    assert orch.has_any_pending() is True


# ============================================================
# 2. get_rejection_summary
# ============================================================

def test_get_rejection_summary_empty(orch):
    assert orch.get_rejection_summary() == ""


def test_get_rejection_summary_contains_targets(orch):
    orch._pending_rejection = AskUserPending(
        store=None, messages=[], adapter=None, next_step=1,
        target_skill="", missing=[],
        artifacts_keys=["market_report"],
        kind="rejection", pending_targets=["research_team", "trader"],
    )
    summary = orch.get_rejection_summary()
    assert "research_team" in summary
    assert "trader" in summary
    assert "market_report" in summary
    assert ":yes" in summary
    assert ":no" in summary


# ============================================================
# 3. cancel_rejection / cancel_current
# ============================================================

def test_cancel_rejection_clears(orch):
    orch._pending_rejection = AskUserPending(
        store=None, messages=[], adapter=None, next_step=1,
        target_skill="", missing=[], artifacts_keys=[],
        kind="rejection", pending_targets=["research_team"],
    )
    orch._pending_targets = ["research_team"]
    msg = orch.cancel_rejection()
    assert "已取消" in msg
    assert "research_team" in msg
    assert orch.has_pending_rejection() is False
    assert orch._pending_targets == []


def test_cancel_current_handles_both(orch):
    # 无 pending
    assert "没有待确认" in orch.cancel_current()

    # 有 ask_first
    orch._pending_ask = AskUserPending(
        store=None, messages=[], adapter=None, next_step=1,
        target_skill="master_team", missing=[], artifacts_keys=[],
    )
    assert "已取消" in orch.cancel_current()
    assert orch.has_pending_ask() is False


# ============================================================
# 4. run() 保存 _pending_rejection
# ============================================================

def test_run_saves_pending_rejection_on_done():
    """LLM 调 research_team（缺前置）→ done → 保存 _pending_rejection。"""
    mock_llm = MagicMock()
    mock_llm.invoke.side_effect = [
        AIMessage(content='{"action": "call", "skill": "research_team", "args": {}}'),
        AIMessage(content='{"action": "done", "answer": "need more data"}'),
    ]

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )
    answer = orch.run("do research", "AAPL", "2026-06-04")

    assert "need more data" in answer
    assert orch.has_pending_rejection() is True
    assert "research_team" in orch._pending_rejection.pending_targets


# ============================================================
# 5. run(continue_pending=True) 从 rejection 恢复
# ============================================================

def test_run_continue_pending_from_rejection_incomplete_store():
    """v2.3.3 + v2.3.2 B：恢复后 store 仍不完整 → LLM done 时重新 pending。

    场景：
      1. 用户 :yes 恢复 rejection（_pending_targets 已清空）
      2. LLM 直接 done（没有实际补前置）
      3. v2.3.2 done 检查：research_team 的 produces 仍缺失
         → 重新加入 _pending_targets → 保存新的 _pending_rejection

    这是保护行为：确保用户批准的任务不会被 LLM "静默跳过"。
    """
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(
        content='{"action": "done", "answer": "resumed"}'
    )

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )
    store = ArtifactStore("AAPL", "2026-06-04")
    store.merge({"market_report": "x"})   # 只有部分 artifacts
    orch._pending_rejection = AskUserPending(
        store=store,
        messages=[HumanMessage(content="init")],
        adapter=MagicMock(),
        next_step=2,
        target_skill="", missing=[],
        artifacts_keys=store.keys(),
        kind="rejection", pending_targets=["research_team"],
    )
    orch._pending_targets = ["research_team"]

    result = orch.run("", "AAPL", "2026-06-04", continue_pending=True)

    assert "resumed" in result
    assert "research_team" in orch._user_skills
    # 🆕 v2.3.2 B 修复：done 时检测到 research_team 未完成 → 重新 pending
    assert orch.has_pending_rejection() is True
    assert "research_team" in orch._pending_rejection.pending_targets


def test_run_continue_pending_from_rejection_complete_store():
    """v2.3.3 + v2.3.2 B：恢复后 store 已完整 → 不再重新 pending。

    场景：
      1. 用户 :yes 恢复 rejection
      2. store 里已有 research_team 的 produces（investment_debate_state / investment_plan）
      3. LLM done
      4. done 检查：research_team 的 produces 全在 → 不加 pending
      5. 不保存新的 _pending_rejection
    """
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(
        content='{"action": "done", "answer": "all done"}'
    )

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )
    store = ArtifactStore("AAPL", "2026-06-04")
    # 补齐 research_team 的 requires
    for k in ["market_report", "sentiment_report",
              "news_report", "fundamentals_report"]:
        store.merge({k: "x"})
    # 也补上 produces
    store.merge({
        "investment_debate_state": "x",
        "investment_plan": "x",
    })
    orch._pending_rejection = AskUserPending(
        store=store,
        messages=[HumanMessage(content="init")],
        adapter=MagicMock(),
        next_step=2,
        target_skill="", missing=[],
        artifacts_keys=store.keys(),
        kind="rejection", pending_targets=["research_team"],
    )
    orch._pending_targets = ["research_team"]

    result = orch.run("", "AAPL", "2026-06-04", continue_pending=True)

    assert "all done" in result
    assert orch.has_pending_rejection() is False


# ============================================================
# 6. B 修复：requires 满足的重型 skill 也触发 ask_first
# ============================================================

def test_ask_first_triggers_when_requires_satisfied():
    """4 analyst 跑完后，master_team requires 满足但仍触发 ask_first。"""
    mock_llm = MagicMock()
    mock_llm.invoke.side_effect = [
        AIMessage(content='{"action": "call", "skill": "market_analyst", "args": {}}'),
        AIMessage(content='{"action": "call", "skill": "social_analyst", "args": {}}'),
        AIMessage(content='{"action": "call", "skill": "news_analyst", "args": {}}'),
        AIMessage(content='{"action": "call", "skill": "fundamentals_analyst", "args": {}}'),
        AIMessage(content='{"action": "call", "skill": "master_team", "args": {}}'),
    ]

    orch = ConversationalOrchestrator(
        registry=MagicMock(), llm=mock_llm, config={}, verbose=False,
    )

    # mock adapter 返回假 artifacts
    fake_adapter = MagicMock()
    fake_adapter.invoke.return_value = {
        "market_report": "x",
        "sentiment_report": "y",
        "news_report": "z",
        "fundamentals_report": "w",
    }
    import valueagents.orchestrators.conversational as conv_mod
    original = conv_mod.SkillAdapter
    conv_mod.SkillAdapter = lambda *a, **kw: fake_adapter
    try:
        result = orch.run("do full", "AAPL", "2026-06-04")
    finally:
        conv_mod.SkillAdapter = original

    # master_team 是 ask_first，即使 requires 满足也要暂停
    assert result == "__ASK_USER__:ask_first:master_team"
    assert orch._pending_ask.missing == []   # requires 已满足
    assert orch._pending_ask.target_skill == "master_team"
