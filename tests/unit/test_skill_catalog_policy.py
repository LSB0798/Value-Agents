# tests/unit/test_skill_catalog_policy.py
"""Phase 5 v2.2：SkillCatalog.auto_fill_policy 单元测试。

覆盖：
  - Tier 1/2/3 各自的 core skill 策略
  - master skill 默认 auto_notify
  - 未知 skill 抛 KeyError
  - _AUTO_FILL_POLICY 覆盖所有 core skill（防漏写）
  - all_skills() 返回的 dict 含 auto_fill_policy 字段
"""

import pytest

from valueagents.orchestrators.skill_catalog import (
    SkillCatalog,
    _AUTO_FILL_POLICY,
    _CORE_SKILLS,
    _KNOWN_MASTER_SKILLS,
)


# ============================================================
# 1. Tier 1: auto_notify（analyst 类）
# ============================================================

@pytest.mark.parametrize("skill", [
    "market_analyst",
    "social_analyst",
    "news_analyst",
    "fundamentals_analyst",
])
def test_analyst_is_auto_notify(skill):
    """4 个 analyst 都是 auto_notify。"""
    assert SkillCatalog.auto_fill_policy(skill) == "auto_notify"


# ============================================================
# 2. Tier 2: auto_warn（trader / research_manager）
# ============================================================

@pytest.mark.parametrize("skill", [
    "trader",
    "research_manager",
])
def test_decision_leaf_is_auto_warn(skill):
    """trader / research_manager 是 auto_warn（产出决策但非最终）。"""
    assert SkillCatalog.auto_fill_policy(skill) == "auto_warn"


# ============================================================
# 3. Tier 3: ask_first（3 meta + portfolio_manager）
# ============================================================

@pytest.mark.parametrize("skill", [
    "master_team",
    "research_team",
    "risk_team",
    "portfolio_manager",
])
def test_heavy_skill_is_ask_first(skill):
    """meta skill + portfolio_manager 必须用户确认。"""
    assert SkillCatalog.auto_fill_policy(skill) == "ask_first"


# ============================================================
# 4. master skill 默认 auto_notify
# ============================================================

def test_master_skill_defaults_to_auto_notify():
    """所有 19 个 master skill 都是 auto_notify。"""
    for name in _KNOWN_MASTER_SKILLS:
        assert SkillCatalog.auto_fill_policy(name) == "auto_notify", \
            f"{name} 应该是 auto_notify"


def test_master_skill_sample():
    """抽样验证 3 个 master skill。"""
    assert SkillCatalog.auto_fill_policy("warren_buffett_analyst") == "auto_notify"
    assert SkillCatalog.auto_fill_policy("nassim_taleb_analyst") == "auto_notify"
    assert SkillCatalog.auto_fill_policy("technical_analyst") == "auto_notify"


# ============================================================
# 5. 未知 skill 抛 KeyError
# ============================================================

def test_unknown_skill_raises():
    """未知 skill 应该抛 KeyError。"""
    with pytest.raises(KeyError, match="Unknown skill"):
        SkillCatalog.auto_fill_policy("nonexistent_skill_xyz")


# ============================================================
# 6. _AUTO_FILL_POLICY 覆盖所有 core skill（防漏写）
# ============================================================

def test_policy_covers_all_core_skills():
    """每个 core skill 都必须有 policy，避免未来新增 core skill 忘写。"""
    core_names = set(_CORE_SKILLS.keys())
    policy_names = set(_AUTO_FILL_POLICY.keys())

    missing = core_names - policy_names
    assert not missing, (
        f"以下 core skill 没有 auto_fill_policy，请补到 _AUTO_FILL_POLICY: "
        f"{sorted(missing)}"
    )


def test_policy_has_no_extra_keys():
    """_AUTO_FILL_POLICY 不能包含不存在的 core skill（防止拼写错）。"""
    core_names = set(_CORE_SKILLS.keys())
    policy_names = set(_AUTO_FILL_POLICY.keys())

    extra = policy_names - core_names
    assert not extra, (
        f"_AUTO_FILL_POLICY 包含非 core skill 的 key，可能是拼写错: "
        f"{sorted(extra)}"
    )


# ============================================================
# 7. all_skills() 返回含 auto_fill_policy
# ============================================================

def test_all_skills_includes_policy():
    """all_skills() 的每个 dict 都有 auto_fill_policy 字段。"""
    skills = SkillCatalog.all_skills(include_master=True)
    # 动态计算：core skill 数 + master skill 数，避免未来新增时再数错
    expected = len(_CORE_SKILLS) + len(_KNOWN_MASTER_SKILLS)
    assert len(skills) == expected

    for s in skills:
        assert "auto_fill_policy" in s, f"{s['name']} 缺 auto_fill_policy"
        assert s["auto_fill_policy"] in (
            "auto_notify", "auto_warn", "ask_first",
        ), f"{s['name']} 的 policy 值非法：{s['auto_fill_policy']}"


def test_all_skills_core_policies_correct():
    """验证 all_skills() 里 4 个 analyst 的 policy 是 auto_notify。"""
    skills = SkillCatalog.all_skills(include_master=False)
    by_name = {s["name"]: s for s in skills}

    assert by_name["market_analyst"]["auto_fill_policy"] == "auto_notify"
    assert by_name["trader"]["auto_fill_policy"] == "auto_warn"
    assert by_name["portfolio_manager"]["auto_fill_policy"] == "ask_first"
