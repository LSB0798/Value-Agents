# tests/unit/test_risk_team_early_stop.py
"""Phase 5 v2.3.4：risk_team 早停测试。"""

import pytest
from unittest.mock import MagicMock, patch
from langchain_core.messages import AIMessage

from valueagents.agents.skills.policies.debate import DebatePolicy


# ============================================================
# 1. check_new_points 单元测试
# ============================================================

def test_check_new_points_returns_new():
    """LLM 返回 NEW → 继续辩论。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(content="NEW")

    risk_state = {"history": "A" * 500}
    assert DebatePolicy.check_new_points(risk_state, mock_llm) is True


def test_check_new_points_returns_exhausted():
    """LLM 返回 EXHAUSTED → 早停。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(content="EXHAUSTED")

    risk_state = {"history": "A" * 500}
    assert DebatePolicy.check_new_points(risk_state, mock_llm) is False


def test_check_new_points_short_history():
    """history 太短 → 保守返回 True，不调 LLM。"""
    mock_llm = MagicMock()
    risk_state = {"history": "short"}

    assert DebatePolicy.check_new_points(risk_state, mock_llm) is True
    mock_llm.invoke.assert_not_called()


def test_check_new_points_unparseable():
    """LLM 返回无法解析 → 保守返回 True。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(content="I cannot decide")

    risk_state = {"history": "A" * 500}
    assert DebatePolicy.check_new_points(risk_state, mock_llm) is True


def test_check_new_points_llm_error():
    """LLM 调用异常 → 保守返回 True。"""
    mock_llm = MagicMock()
    mock_llm.invoke.side_effect = RuntimeError("LLM down")

    risk_state = {"history": "A" * 500}
    assert DebatePolicy.check_new_points(risk_state, mock_llm) is True


def test_check_new_points_case_insensitive():
    """输出大小写兼容。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(content="exhausted")

    risk_state = {"history": "A" * 500}
    assert DebatePolicy.check_new_points(risk_state, mock_llm) is False


def test_check_new_points_exhausted_priority():
    """输出包含两者时优先 EXHAUSTED。"""
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = AIMessage(content="EXHAUSTED (not NEW)")

    risk_state = {"history": "A" * 500}
    assert DebatePolicy.check_new_points(risk_state, mock_llm) is False


# ============================================================
# 2. should_stop_risk 原有逻辑不受影响
# ============================================================

def test_should_stop_risk_max_rounds():
    risk_state = {"count": 15}
    should_stop, reason = DebatePolicy.should_stop_risk(risk_state, max_rounds=5)
    assert should_stop is True
    assert reason == "max_rounds_reached"


def test_should_stop_risk_not_yet():
    risk_state = {"count": 9}
    should_stop, reason = DebatePolicy.should_stop_risk(risk_state, max_rounds=5)
    assert should_stop is False
    assert reason == ""


# ============================================================
# 3. risk_team_skill 集成测试
# ============================================================

def test_risk_team_early_stop_on_exhausted():
    """从 R2 开始检查，连续 2 轮 EXHAUSTED → R3 结束就停。

    轮次逻辑（round_idx 从 0 开始）：
      R1 (round_idx=0)：不检查（开场必定有新论点）
      R2 (round_idx=1)：检查 → False → streak=1，继续
      R3 (round_idx=2)：检查 → False → streak=2 → 停

    总轮数 = 3，count = 3 × 3 人 = 9。
    """
    from valueagents.agents.skills.core.risk_team_skill.skill import execute
    from valueagents.agents.skills.contract import SkillContext

    # mock ctx
    ctx = MagicMock(spec=SkillContext)
    ctx.ticker = "AAPL"
    ctx.end_date = "2026-09-10"
    ctx.api_key = None
    ctx.artifacts = {
        "company_of_interest": "AAPL",
        "market_report": "x",
        "sentiment_report": "x",
        "news_report": "x",
        "fundamentals_report": "x",
        "trader_investment_plan": "x",
    }
    ctx.config = {"max_risk_discuss_rounds": 5}
    ctx.llm = MagicMock()

    # mock 3 个 debator
    def make_debator_result(role):
        def fn(state):
            rs = dict(state["risk_debate_state"])
            rs["history"] = rs.get("history", "") + f"\n{role}: dummy argument"
            rs[f"{role}_history"] = rs.get(f"{role}_history", "") + f"\n{role}: dummy"
            rs["count"] = rs.get("count", 0) + 1
            return {"risk_debate_state": rs}
        return fn

    with patch(
        "valueagents.agents.risk_mgmt.aggressive_debator.create_aggressive_debator",
        return_value=make_debator_result("aggressive"),
    ), patch(
        "valueagents.agents.risk_mgmt.conservative_debator.create_conservative_debator",
        return_value=make_debator_result("conservative"),
    ), patch(
        "valueagents.agents.risk_mgmt.neutral_debator.create_neutral_debator",
        return_value=make_debator_result("neutral"),
    ), patch.object(
        DebatePolicy, "check_new_points", return_value=False,
    ):
        result = execute(ctx)

    rs = result.outputs["risk_debate_state"]
    assert rs["stop_reason"] == "argument_space_exhausted"
    assert rs["count"] == 9   # 🆕 3 轮 × 3 人


def test_risk_team_continues_when_new_points():
    """有新论点时继续到 max_rounds。"""
    from valueagents.agents.skills.core.risk_team_skill.skill import execute
    from valueagents.agents.skills.contract import SkillContext

    ctx = MagicMock(spec=SkillContext)
    ctx.ticker = "AAPL"
    ctx.end_date = "2026-09-10"
    ctx.api_key = None
    ctx.artifacts = {
        "company_of_interest": "AAPL",
        "market_report": "x",
        "sentiment_report": "x",
        "news_report": "x",
        "fundamentals_report": "x",
        "trader_investment_plan": "x",
    }
    ctx.config = {"max_risk_discuss_rounds": 2}   # 只跑 2 轮
    ctx.llm = MagicMock()

    def make_debator_result(role):
        def fn(state):
            rs = dict(state["risk_debate_state"])
            rs["count"] = rs.get("count", 0) + 1
            return {"risk_debate_state": rs}
        return fn

    with patch(
        "valueagents.agents.risk_mgmt.aggressive_debator.create_aggressive_debator",
        return_value=make_debator_result("aggressive"),
    ), patch(
        "valueagents.agents.risk_mgmt.conservative_debator.create_conservative_debator",
        return_value=make_debator_result("conservative"),
    ), patch(
        "valueagents.agents.risk_mgmt.neutral_debator.create_neutral_debator",
        return_value=make_debator_result("neutral"),
    ), patch.object(
        DebatePolicy, "check_new_points", return_value=True,   # 一直有新论点
    ):
        result = execute(ctx)

    rs = result.outputs["risk_debate_state"]
    assert rs["stop_reason"] == "max_rounds_reached"
    assert rs["count"] == 6   # 2 轮 × 3 人


def test_risk_team_soft_criterion_wins_over_hard():
    """v2.3.5：R5 同时满足「软判据（streak>=2）」和「硬判据（count>=max）」时，软判据优先。

    模拟：
      R1 (idx=0)：跳过检查
      R2 (idx=1)：has_new=True → streak=0
      R3 (idx=2)：has_new=True → streak=0
      R4 (idx=3)：has_new=False → streak=1，硬判据 count=12 < 15 → 继续
      R5 (idx=4)：has_new=False → streak=2 → 软判据 break（硬判据被跳过）
    """
    from valueagents.agents.skills.core.risk_team_skill.skill import execute
    from valueagents.agents.skills.contract import SkillContext

    ctx = MagicMock(spec=SkillContext)
    ctx.ticker = "AAPL"
    ctx.end_date = "2026-09-10"
    ctx.api_key = None
    ctx.artifacts = {
        "company_of_interest": "AAPL",
        "market_report": "x",
        "sentiment_report": "x",
        "news_report": "x",
        "fundamentals_report": "x",
        "trader_investment_plan": "x",
    }
    ctx.config = {"max_risk_discuss_rounds": 5}
    ctx.llm = MagicMock()

    def make_debator_result(role):
        def fn(state):
            rs = dict(state["risk_debate_state"])
            rs["count"] = rs.get("count", 0) + 1
            return {"risk_debate_state": rs}
        return fn

    # 模拟 check_new_points 返回值序列（对应 R2, R3, R4, R5）
    responses = [True, True, False, False]
    def fake_check(*args, **kwargs):
        return responses.pop(0) if responses else False

    with patch(
        "valueagents.agents.risk_mgmt.aggressive_debator.create_aggressive_debator",
        return_value=make_debator_result("aggressive"),
    ), patch(
        "valueagents.agents.risk_mgmt.conservative_debator.create_conservative_debator",
        return_value=make_debator_result("conservative"),
    ), patch(
        "valueagents.agents.risk_mgmt.neutral_debator.create_neutral_debator",
        return_value=make_debator_result("neutral"),
    ), patch.object(
        DebatePolicy, "check_new_points", side_effect=fake_check,
    ):
        result = execute(ctx)

    rs = result.outputs["risk_debate_state"]
    # 修后：R5 软判据先触发 → argument_space_exhausted
    # 修前：R5 硬判据先触发 → max_rounds_reached
    assert rs["stop_reason"] == "argument_space_exhausted"
    assert rs["count"] == 15   # 5 轮 × 3 人（仍然跑满 5 轮，只是 reason 不同）
    assert rs["no_new_points_streak"] == 2