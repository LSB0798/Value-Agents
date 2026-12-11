# tests/unit/test_artifact_store_exclude.py
"""Phase 5 v2.3.4：ArtifactStore 后缀排除规则测试。"""

import pytest

from valueagents.orchestrators.artifact_store import ArtifactStore, _is_excluded


# ============================================================
# 1. _is_excluded 单元测试
# ============================================================

@pytest.mark.parametrize("key", [
    # master skill 产物（后缀匹配）
    "sentiment_analyst_signal",
    "sentiment_analyst_confidence",
    "sentiment_analyst_reasoning",
    "warren_buffett_analyst_signal",
    "warren_buffett_analyst_confidence",
    "warren_buffett_analyst_reasoning",
    # 精确匹配
    "messages",
    "_config",
    "_bull_memory",
    "used_skills",
    "sender",
])
def test_is_excluded_positive(key):
    assert _is_excluded(key) is True


@pytest.mark.parametrize("key", [
    # core skill 的 produces
    "market_report",
    "sentiment_report",
    "news_report",
    "fundamentals_report",
    "trader_investment_plan",
    "investment_plan",
    "final_trade_decision",
    "investment_debate_state",
    "risk_debate_state",
    "master_analyst_signals",
    "master_summary",
    "market_evidence",
    "sentiment_evidence",
])
def test_is_excluded_negative(key):
    assert _is_excluded(key) is False


# ============================================================
# 2. merge 过滤 master 产物
# ============================================================

def test_merge_filters_master_signal_fields():
    """master skill 的 3 个字段被过滤。"""
    store = ArtifactStore("AAPL", "2026-09-10")
    outputs = {
        "sentiment_analyst_signal": "bearish",
        "sentiment_analyst_confidence": 68.0,
        "sentiment_analyst_reasoning": "x" * 500,
        "messages": ["ai"],
    }
    written = store.merge(outputs)
    assert written == {}
    assert len(store) == 0


def test_merge_keeps_core_fields_alongside_master():
    """core 字段保留，master 字段过滤。"""
    store = ArtifactStore("AAPL", "2026-09-10")
    outputs = {
        "market_report": "valid",
        "sentiment_analyst_signal": "bearish",
        "sentiment_analyst_confidence": 68.0,
        "messages": ["ai"],
    }
    written = store.merge(outputs)
    assert written == {"market_report": "valid"}
    assert store.has("market_report")
    assert not store.has("sentiment_analyst_signal")


def test_merge_keeps_master_analyst_signals():
    """master_team 的聚合产物正常保留。"""
    store = ArtifactStore("AAPL", "2026-09-10")
    outputs = {
        "master_analyst_signals": {
            "warren_buffett_analyst": {
                "AAPL": {"signal": "bearish", "confidence": 25.0, "reasoning": "x"}
            }
        },
        "master_summary": "1 bullish, 1 bearish",
    }
    written = store.merge(outputs)
    assert "master_analyst_signals" in written
    assert "master_summary" in written


# ============================================================
# 3. summary 不受 master 产物污染
# ============================================================

def test_summary_no_master_signal_pollution():
    """summary 里不出现 master 的散字段。"""
    store = ArtifactStore("AAPL", "2026-09-10")
    store.merge({
        "market_report": "x" * 100,
        "sentiment_analyst_signal": "bearish",
        "sentiment_analyst_confidence": 68.0,
    })
    summary = store.summary()
    assert "market_report" in summary
    assert "sentiment_analyst_signal" not in summary
    assert "sentiment_analyst_confidence" not in summary
