"""Debate policy — debate stop conditions."""

from typing import Any, Optional


class DebatePolicy:

    # ============================================================
    # 硬判据：轮数上限
    # ============================================================
    @staticmethod
    def should_stop_risk(risk_state, max_rounds):
        """原有逻辑：count >= 3 * max_rounds → 停。"""
        count = risk_state.get("count", 0)
        if count >= 3 * max_rounds:
            return True, "max_rounds_reached"
        return False, ""

    # ============================================================
    # 🆕 v2.3.4：软判据：论点空间穷尽
    # ============================================================
    @staticmethod
    def check_new_points(
        risk_state: dict,
        llm: Any,
        look_back_chars: int = 8000,
    ) -> bool:
        """检查最近一轮是否还有新论点。

        Args:
            risk_state: 当前 risk_debate_state
            llm: LLM 实例
            look_back_chars: 回看多少字符（默认最近一轮）

        Returns:
            True  — 还有新论点（继续辩论）
            False — 已穷尽（可早停）
        """
        history = risk_state.get("history", "")
        if len(history) < 200:
            return True   # 太短，无法判断，保守继续

        recent = history[-look_back_chars:]

        prompt = f"""Analyze whether the risk debate has reached a natural conclusion.

<recent_debate>
{recent}
</recent_debate>

Task: Determine if the three analysts (Aggressive / Conservative / Neutral) 
are STILL introducing NEW arguments, or if they're just rehashing the same points.

Rules for "NEW":
- At least one analyst brings a genuinely new DATA POINT, ANGLE, or FRAMEWORK
- Responding to opponent's latest point with data not previously used counts as new
- Paraphrasing/rephrasing the same argument does NOT count as new

Output ONLY one word: NEW or EXHAUSTED

- NEW      = continue debate
- EXHAUSTED = stop debate"""

        try:
            response = llm.invoke(prompt)
            content = getattr(response, "content", str(response)).strip().upper()
            # 防御性解析：优先 EXHAUSTED（防止 "NEW" 误匹配 "EXHAUSTED"）
            if "EXHAUSTED" in content:
                return False
            if "NEW" in content:
                return True
            # 解析失败：保守继续
            return True
        except Exception:
            # LLM 异常：保守继续
            return True