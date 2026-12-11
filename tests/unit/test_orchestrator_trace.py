# tests/unit/test_orchestrator_trace.py
"""Phase 5 Trace v1.1 单元测试。

覆盖：
  - _classify_call_reason：5 条路径
      pipeline_start / user_named / auto_fill（pending+user_skills 两条）
      / llm_selected / llm_master_misselect
  - _extract_user_skills：完整分析展开 / 别名匹配
  - _maybe_clear_pending：满足 / 不满足
  - render_trace：空 / summary / rejected / misselect

注意：
  - 测试只验证 trace 相关方法（纯函数），不触发真实 LLM/registry
  - 构造 ConversationalOrchestrator 时用 None 填充 registry/llm/config
    （trace 相关方法不读这三个字段）
  - v1.1 新增了 _user_skills / _can_start_pipeline / _extract_user_skills
    / _is_full_pipeline_request，所以 fixture 里要显式初始化 _user_skills
"""

import pytest

from valueagents.orchestrators.conversational import (
    ConversationalOrchestrator, TraceEvent,
)


# ============================================================
# Fixture
# ============================================================

@pytest.fixture
def orch():
    """轻量构造：trace 相关方法不需要真实 registry/llm。"""
    o = ConversationalOrchestrator(
        registry=None,
        llm=None,
        config={},
        verbose=False,
    )
    # 显式初始化 trace 相关状态，避免依赖 __init__ 的实现细节
    o._trace = []
    o._pending_targets = []
    o._user_skills = set()
    return o


# ============================================================
# 1. _classify_call_reason
# ============================================================

def test_classify_pipeline_start(orch):
    """Step 1 + produces 非空 → pipeline_start。"""
    orch._user_skills = orch._extract_user_skills("run full")
    assert orch._classify_call_reason(
        "market_analyst", "run full", step=1,
    ) == "pipeline_start"


def test_classify_pipeline_start_master_skill(orch):
    """Step 1 + master skill（produces 空）+ 用户明确要求 → user_named，而非 pipeline_start。

    用 skill 完整名，确保 _skill_named_in_query 能识别（别名表未含人名）。
    """
    query = "只跑 warren_buffett_analyst"
    orch._user_skills = orch._extract_user_skills(query)
    assert "warren_buffett_analyst" in orch._user_skills
    assert orch._classify_call_reason(
        "warren_buffett_analyst", query, step=1,
    ) == "user_named"


def test_classify_user_named_chinese(orch):
    """用户 query 里出现'研究' → research_team 被标记为 user_named。"""
    query = "先看 market 和 news，再出研究"
    orch._user_skills = orch._extract_user_skills(query)
    assert "research_team" in orch._user_skills
    assert orch._classify_call_reason(
        "research_team", query, step=3,
    ) == "user_named"


def test_classify_user_named_english(orch):
    """query 里出现 'research' → user_named。"""
    query = "run research after news"
    orch._user_skills = orch._extract_user_skills(query)
    assert "research_team" in orch._user_skills
    assert orch._classify_call_reason(
        "research_team", query, step=4,
    ) == "user_named"


def test_classify_full_pipeline(orch):
    """'完整的分析' 展开为所有 core skill + master_team。"""
    query = "帮我做完整的分析"
    orch._user_skills = orch._extract_user_skills(query)

    # 所有 core skill 都应命中
    for core in (
        "market_analyst", "social_analyst", "news_analyst",
        "fundamentals_analyst", "trader", "research_team",
        "risk_team", "portfolio_manager", "master_team",
    ):
        assert core in orch._user_skills, f"{core} 应被展开为 user_named"

    assert orch._classify_call_reason(
        "trader", query, step=7,
    ) == "user_named"


def test_classify_auto_fill_via_pending(orch):
    """旧路径：pending_targets 里有 research_team → auto_fill。"""
    orch._pending_targets = ["research_team"]
    # _user_skills 为空也无所谓，pending 路径优先
    assert orch._classify_call_reason(
        "social_analyst", "先看 market 和 news", step=4,
    ) == "auto_fill_for_research_team"


def test_classify_auto_fill_via_user_skills(orch):
    """新路径：user_skills 含 research_team，social_analyst 的 produces 填它的 requires。

    这是 mot.txt 场景 1 的实际路径——LLM 预判性补前置，从未触发 rejection。
    """
    query = "先看 market 和 news，再出 research"
    orch._user_skills = orch._extract_user_skills(query)
    assert "research_team" in orch._user_skills

    # social_analyst 的 produces 含 sentiment_report，
    # 是 research_team 的 requires 之一 → auto_fill
    assert orch._classify_call_reason(
        "social_analyst", query, step=3,
    ) == "auto_fill_for_research_team"

    # fundamentals_analyst 同理
    assert orch._classify_call_reason(
        "fundamentals_analyst", query, step=4,
    ) == "auto_fill_for_research_team"


def test_classify_master_misselected(orch):
    """master skill（produces 空）+ 用户没要求 → llm_master_misselect。

    模拟 mot.txt 场景 1 Step 3：LLM 误调 sentiment_analyst。
    """
    query = "先看 market 和 news"
    orch._user_skills = orch._extract_user_skills(query)
    assert "sentiment_analyst" not in orch._user_skills

    assert orch._classify_call_reason(
        "sentiment_analyst", query, step=3,
    ) == "llm_master_misselect"


def test_classify_llm_selected(orch):
    """不满足任何条件 → llm_selected。

    master_team 的 produces 非空（master_analyst_signals / master_summary），
    所以不会被标为 misselect。
    """
    query = "做点其他事"
    orch._user_skills = orch._extract_user_skills(query)

    assert orch._classify_call_reason(
        "master_team", query, step=2,
    ) == "llm_selected"


# ============================================================
# 2. _extract_user_skills（间接通过 _classify_call_reason 已测）
# ============================================================

def test_extract_user_skills_full_pipeline(orch):
    """完整分析请求展开为全集。"""
    skills = orch._extract_user_skills("run the full analysis")
    assert "trader" in skills
    assert "risk_team" in skills
    assert "portfolio_manager" in skills


def test_extract_user_skills_partial(orch):
    """部分提及只匹配对应的 skill。"""
    skills = orch._extract_user_skills("先看 market 和 news")
    assert "market_analyst" in skills
    assert "news_analyst" in skills
    assert "trader" not in skills
    assert "portfolio_manager" not in skills


def test_extract_user_skills_empty(orch):
    """无任何关键词 → 空集。"""
    skills = orch._extract_user_skills("做点其他事")
    assert skills == set()


# ============================================================
# 3. _maybe_clear_pending
# ============================================================

def test_maybe_clear_pending(orch):
    """补齐后 pending 被清除。"""
    orch._pending_targets = ["research_team"]

    class FakeStore:
        def has(self, k):
            return True  # 假装所有 requires 都满足

    orch._maybe_clear_pending("social_analyst", FakeStore())
    assert "research_team" not in orch._pending_targets


def test_maybe_clear_pending_not_satisfied(orch):
    """requires 未满足时 pending 保留。"""
    orch._pending_targets = ["research_team"]

    class FakeStore:
        def has(self, k):
            return False

    orch._maybe_clear_pending("social_analyst", FakeStore())
    assert "research_team" in orch._pending_targets


# ============================================================
# 4. render_trace
# ============================================================

def test_render_trace_empty(orch):
    """空 trace → (no trace)。"""
    assert orch.render_trace() == "(no trace)"


def test_render_trace_summary(orch):
    """有 user_named + auto_fill 时，summary 清晰。"""
    orch._trace = [
        TraceEvent(step=1, event="completed", skill="market_analyst",
                   produced=["market_report"], reason="pipeline_start"),
        TraceEvent(step=2, event="rejected", skill="research_team",
                   missing=["sentiment_report"]),
        TraceEvent(step=3, event="completed", skill="social_analyst",
                   produced=["sentiment_report"],
                   reason="auto_fill_for_research_team"),
        TraceEvent(step=4, event="done"),
    ]
    text = orch.render_trace()
    assert "用户/流水线要求" in text
    assert "自动补前置" in text
    assert "market_analyst" in text
    assert "social_analyst" in text
    assert "research_team" in text   # rejected 行里出现


def test_render_trace_rejected_line(orch):
    """rejected 事件渲染出 missing 列表。"""
    orch._trace = [
        TraceEvent(step=2, event="rejected", skill="research_team",
                   missing=["sentiment_report", "fundamentals_report"]),
    ]
    text = orch.render_trace()
    assert "⛔" in text
    assert "sentiment_report" in text
    assert "fundamentals_report" in text


def test_render_trace_misselected(orch):
    """llm_master_misselect 在渲染层有独立标记。"""
    orch._trace = [
        TraceEvent(step=3, event="completed", skill="sentiment_analyst",
                   produced=[], reason="llm_master_misselect"),
    ]
    text = orch.render_trace()
    assert "误选" in text
    assert "sentiment_analyst" in text


def test_render_trace_skips_llm_action(orch):
    """llm_action 事件在渲染时被跳过（输出应与纯 completed 完全一致）。"""
    completed = TraceEvent(
        step=1, event="completed", skill="market_analyst",
        produced=["market_report"], reason="pipeline_start",
    )

    # 含 llm_action + completed
    orch._trace = [
        TraceEvent(step=1, event="llm_action", skill="market_analyst"),
        completed,
    ]
    text_with_action = orch.render_trace()

    # 仅 completed
    orch._trace = [completed]
    text_without_action = orch.render_trace()

    # 两者应完全一致 → 证明 llm_action 被忽略
    assert text_with_action == text_without_action