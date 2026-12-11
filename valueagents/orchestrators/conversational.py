# valueagents/orchestrators/conversational.py
"""
ConversationalOrchestrator — 对话式 skill 调度的主循环。

核心流程：
  1. 渲染 system prompt（含 skills 列表 + artifacts 摘要）
  2. LLM 返回 JSON：{"action": "call"/"done", ...}
  3. 前置校验（requires）
  4. 调 skill → 更新 artifacts → 反馈给 LLM
  5. 重复直到 done / max_steps / 连续解析失败

5 种分支全部处理，任何异常都不会让 orchestrator 崩溃。
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional
from dataclasses import dataclass, field
from typing import Literal

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from .artifact_store import ArtifactStore
from .prompts import (
    render_system_prompt,
    render_feedback_message,
    render_rejection_message,
    render_error_message,
)
from .skill_adapter import SkillAdapter
from .skill_catalog import SkillCatalog
from valueagents.agents.utils.context_compressor import clear_global_state


@dataclass
class TraceEvent:
    """单个决策轨迹事件。"""
    step: int
    event: Literal["llm_action", "rejected", "completed", "done", "error", "parse_fail"]
    skill: Optional[str] = None
    produced: Optional[list[str]] = None
    missing: Optional[list[str]] = None
    reason: str = ""  # user_named / auto_fill_for_X / llm_selected / pipeline_start
    artifacts_before: int = 0
    artifacts_after: int = 0
    error_msg: str = ""


@dataclass
class AskUserPending:
    """ask_first 暂停状态。

    保存 run() 的所有必要状态，供 continue_pending=True 时恢复。
    """
    store: Any                # ArtifactStore
    messages: list            # 当前 LLM 对话历史
    adapter: Any              # SkillAdapter
    next_step: int            # 从哪一步继续
    target_skill: str         # 需要用户确认的 skill
    missing: list[str]        # 它缺的 requires
    artifacts_keys: list[str] # 当前 artifacts 的 keys（供 REPL 显示）
    kind: str = "ask_first"                       # "ask_first" | "rejection"
    pending_targets: list[str] = field(default_factory=list)  # rejection 多 target


class ConversationalOrchestrator:
    """LLM 驱动的 skill 调度器。

    Usage:
        orch = ConversationalOrchestrator(registry, llm, config)
        answer = orch.run("只跑 Buffett 看看", "GOOGL", "2026-06-20")
    """

    MAX_PARSE_FAILURES = 3   # 连续解析失败上限，超过则强制退出

    def __init__(
        self,
        registry: Any,
        llm: Any,
        config: dict,
        max_steps: int = 20,
        memory_bag: Optional[dict] = None,
        include_master_in_prompt: bool = True,
        verbose: bool = True,
    ):
        """
        Args:
            registry: 19 个 master skill 的 registry
            llm: 主 LLM 实例（带 callbacks）
            config: 配置 dict（min_debate_rounds 等）
            max_steps: 单次 run 最多步数（默认 20，跑完整流程约 8 步）
            memory_bag: {_bull_memory: ..., ...}，传给 SkillAdapter
            include_master_in_prompt: 是否在 prompt 里列 19 个 master skill
            verbose: 是否打印进度日志
        """
        self.registry = registry
        self.llm = llm
        self.config = config
        self.max_steps = max_steps
        self.memory_bag = memory_bag or {}
        self.include_master_in_prompt = include_master_in_prompt
        self.verbose = verbose
        self._trace: list[TraceEvent] = []
        self._pending_targets: list[str] = []
        self._user_skills: set[str] = set()
        # 🆕 v2.3
        self._pending_ask: Optional[AskUserPending] = None
        self._no_auto_fill: bool = False
        self._last_store: Optional[ArtifactStore] = None
        # 🆕 v2.3.1
        self._pending_rejection: Optional[AskUserPending] = None
        self._session_store: Optional[ArtifactStore] = None
        self._force_execute: Optional[str] = None
        self._is_first_run: bool = True

    # ============================================================
    # 主入口
    # ============================================================
    def run(self, user_query: str, ticker: str, end_date: str, continue_pending: bool = False) -> str:
        """执行一次对话式调度。

        Args:
            user_query: 用户自然语言请求（如"只跑 Buffett 看看"）
            ticker: 股票代码
            end_date: 分析日期 YYYY-MM-DD

        Returns:
            LLM 在 done 时的 answer，或错误信息
        """
        
        if continue_pending:
            # ── 恢复路径（支持 ask_first 和 rejection 两种）──
            if self._pending_ask is not None:
                pending = self._pending_ask
                self._pending_ask = None
                self._user_skills.add(pending.target_skill)
                self._force_execute = pending.target_skill
                kind_label = f"ask_first: {pending.target_skill}"
            elif self._pending_rejection is not None:
                pending = self._pending_rejection
                self._pending_rejection = None
                # 把 rejected targets 加入 user_skills（用户已批准）
                self._user_skills.update(pending.pending_targets)
                # 🆕 v2.3.1 修复：清空 _pending_targets，避免 done 时重新保存 pending_rejection
                self._pending_targets.clear()
                # 注入"用户已批准"的提示
                pending.messages.append(HumanMessage(content=(
                    f"User approved running: {', '.join(pending.pending_targets)}. "
                    f"Please continue: fill missing prerequisites first, "
                    f"then call the approved skill(s)."
                )))
                kind_label = f"rejection: {pending.pending_targets}"
            else:
                return "(no pending ask to continue; start a new run)"

            store = pending.store
            messages = pending.messages
            adapter = pending.adapter
            step_start = pending.next_step
            skills = SkillCatalog.all_skills(include_master=self.include_master_in_prompt)
            self._log(f"[Orchestrator] ▶️  resume from step {step_start} ({kind_label})")
        else:
            # ── 判断复用 vs 新建 ──
            same_context = (
                self._session_store is not None
                and self._session_store.ticker == ticker
                and self._session_store.end_date == end_date
            )
            is_new_topic = self._is_new_topic_request(user_query)
            has_artifacts = (
                self._session_store is not None
                and len(self._session_store) > 0
            )
            reuse = same_context and not is_new_topic and has_artifacts

            # 无论如何都清压缩器全局状态（跨 run 不累积）
            clear_global_state()

            if reuse:
                # 🆕 v2.3.3：复用 session store
                self._log(
                    f"[Orchestrator] ♻️  reusing session store "
                    f"({len(self._session_store)} artifacts)"
                )
                store = self._session_store
                self._is_first_run = False
                # 合并 user_skills（不清空历史）
                self._user_skills = (
                    self._user_skills
                    | self._extract_user_skills(user_query)
                )
                # 重新评估 pending_targets（已满足的移除）
                self._pending_targets = [
                    t for t in self._pending_targets
                    if not all(store.has(k) for k in SkillCatalog.requires(t))
                ]
                # 清空上一次遗留的 pending（用户开新 run = 放弃 pending）
                self._pending_ask = None
                self._pending_rejection = None
                # trace 保留（不清空），视觉上连续
            else:
                # 全新路径
                if same_context and is_new_topic:
                    self._log("[Orchestrator] 🆕 开始新会话（用户明确要求）")
                elif self._session_store is not None:
                    self._log("[Orchestrator] 🆕 会话上下文变化，新建")
                self._trace = []
                self._pending_targets = []
                self._user_skills = self._extract_user_skills(user_query)
                self._session_store = None
                self._is_first_run = True
                store = ArtifactStore(ticker, end_date)

            adapter = SkillAdapter(
                registry=self.registry,
                llm=self.llm,
                config=self.config,
                artifact_store=store,
                memory_bag=self.memory_bag,
            )
            skills = SkillCatalog.all_skills(include_master=self.include_master_in_prompt)
            messages = [
                SystemMessage(content=render_system_prompt(
                    skills=skills,
                    artifacts_summary=store.summary(),
                    ticker=ticker,
                    end_date=end_date,
                )),
                HumanMessage(content=user_query),
            ]
            step_start = 1

        consecutive_parse_failures = 0

        try:
            for step in range(step_start, self.max_steps + 1):
                self._log(f"\n[Orchestrator] Step {step}/{self.max_steps}  "
                        f"(artifacts: {len(store)} keys)")

                # 🆕 v2.3.2：force_execute 优先（恢复时跳过 LLM）
                if self._force_execute is not None:
                    forced_skill = self._force_execute
                    self._force_execute = None
                    ok, forced_missing = SkillCatalog.check_requires(forced_skill, store)

                    if ok:
                        # requires 满足 → 直接执行，跳过 LLM
                        self._log(f"[Orchestrator] ⚡ force_execute: {forced_skill}")
                        raw_content = (
                            f'{{"action": "call", "skill": "{forced_skill}", "args": {{}}}}'
                        )
                    else:
                        # requires 不满足 → 注入"用户已批准"提示，让 LLM 补前置
                        self._log(
                            f"[Orchestrator] ⚠️ force_execute: {forced_skill} "
                            f"requires unmet {forced_missing}, falling back to LLM"
                        )
                        messages.append(HumanMessage(content=(
                            f"User APPROVED running `{forced_skill}`, but its "
                            f"requires are still missing: {forced_missing}. "
                            f"Please fill the missing prerequisites first, "
                            f"then call `{forced_skill}`."
                        )))
                        messages[0] = SystemMessage(content=render_system_prompt(
                            skills=skills,
                            artifacts_summary=store.summary(),
                            ticker=ticker,
                            end_date=end_date,
                        ))
                        try:
                            response = self.llm.invoke(messages)
                        except Exception as e:
                            self._log(f"[Orchestrator] ❌ LLM invoke failed: {e}")
                            return (f"Orchestrator error: LLM invocation failed ({e}). "
                                    f"Artifacts collected: {store.keys()}")
                        raw_content = self._extract_content(response)
                        messages.append(AIMessage(content=raw_content))
                else:
                    # 正常路径：渲染 prompt → LLM → 解析
                    messages[0] = SystemMessage(content=render_system_prompt(
                        skills=skills,
                        artifacts_summary=store.summary(),
                        ticker=ticker,
                        end_date=end_date,
                    ))
                    try:
                        response = self.llm.invoke(messages)
                    except Exception as e:
                        self._log(f"[Orchestrator] ❌ LLM invoke failed: {e}")
                        return (f"Orchestrator error: LLM invocation failed ({e}). "
                                f"Artifacts collected: {store.keys()}")
                    raw_content = self._extract_content(response)
                    messages.append(AIMessage(content=raw_content))

                # ---------- 解析 JSON ----------
                action = self._parse_action(raw_content)
                if action is None:
                    self._trace.append(TraceEvent(step=step, event="parse_fail"))
                    consecutive_parse_failures += 1
                    self._log(f"[Orchestrator] ⚠️ parse failure #{consecutive_parse_failures}: "
                            f"{raw_content[:120]!r}")
                    messages.append(HumanMessage(content=(
                        "Your previous response was not valid JSON. "
                        "Reply ONLY with one of:\n"
                        '{"action": "call", "skill": "<name>", "args": {}}\n'
                        '{"action": "done", "answer": "<text>"}\n'
                        "No markdown, no explanations."
                    )))
                    if consecutive_parse_failures >= self.MAX_PARSE_FAILURES:
                        self._log(f"[Orchestrator] ⛔ {self.MAX_PARSE_FAILURES} parse failures; aborting")
                        return (f"Orchestrator stopped: {self.MAX_PARSE_FAILURES} "
                                f"consecutive invalid JSON responses. "
                                f"Artifacts: {store.keys()}")
                    continue
                consecutive_parse_failures = 0

                # 🆕 记录 LLM 决策
                if action["action"] == "call":
                    self._trace.append(TraceEvent(
                        step=step, event="llm_action",
                        skill=action.get("skill"),
                        artifacts_before=len(store),
                    ))

                # ---------- 分支 1: done ----------
                if action["action"] == "done":
                    self._trace.append(TraceEvent(
                        step=step, event="done",
                        artifacts_before=len(store),
                    ))
                    answer = action.get("answer", "") or "(empty answer)"
                    self._log(f"[Orchestrator] ✅ DONE (step {step})")

                    # 🆕 v2.3.2：检查 _user_skills 里未完成的 skill
                    # （LLM 可能直接 done，没尝试调用户要求的 skill）
                    for skill in self._user_skills:
                        if skill in self._pending_targets:
                            continue
                        produces = SkillCatalog.produces(skill)
                        if produces and not all(store.has(k) for k in produces):
                            self._pending_targets.append(skill)
                            self._log(
                                f"[Orchestrator] 🔍 done 时发现未完成: {skill} "
                                f"(需 {produces})"
                            )

                    # 🆕 v2.3.1（A）：保存 rejection 状态供 :yes 恢复
                    if self._pending_targets:
                        self._pending_rejection = AskUserPending(
                            store=store,
                            messages=list(messages),
                            adapter=adapter,
                            next_step=step + 1,
                            target_skill="",
                            missing=[],
                            artifacts_keys=store.keys(),
                            kind="rejection",
                            pending_targets=list(self._pending_targets),
                        )
                        self._log(
                            f"[Orchestrator] ⏸️  saved pending_rejection: "
                            f"{self._pending_targets}"
                        )
                    return answer

                # ---------- 分支 2-4: call ----------
                skill_name = action.get("skill")
                if not skill_name:
                    messages.append(HumanMessage(content=(
                        'Missing "skill" field in {"action": "call"}. '
                        'Please specify a skill name.'
                    )))
                    continue

                if not self._skill_exists(skill_name):
                    self._log(f"[Orchestrator] ⚠️ unknown skill: {skill_name}")
                    messages.append(HumanMessage(content=(
                        f'Unknown skill "{skill_name}". '
                        f'Available: {", ".join(SkillCatalog.all_skill_names()[:10])}...'
                    )))
                    continue

                # 🆕 v2.3.5：Idempotency 检查（代码层兜底）
                # 如果 skill 的 produces 已全部存在，跳过执行（除用户明确要求 rerun）
                produces = SkillCatalog.produces(skill_name)
                if (produces
                        and all(store.has(k) for k in produces)
                        and not self._is_rerun_request(user_query)):
                    self._log(
                        f"[Orchestrator] ⏭️  skipping {skill_name} "
                        f"(produces already present: {produces})"
                    )
                    messages.append(HumanMessage(content=(
                        f"Skill `{skill_name}` is already completed "
                        f"(all produces present: {produces}). "
                        f"Skipping to save time. "
                        f"If you want to re-run it, say 'rerun {skill_name}' "
                        f"or '重跑'."
                    )))
                    continue

                # 🆕 v2.3.1（B）：ask_first 判定提前到 requires 之前
                # 无论 requires 是否满足，重型 skill 都需用户确认
                if (skill_name not in self._user_skills
                        and not self._no_auto_fill_disabled_target(skill_name)
                        and SkillCatalog.auto_fill_policy(skill_name) == "ask_first"):
                    # 拿 requires 缺失列表（可能为空）
                    _, missing_for_display = SkillCatalog.check_requires(skill_name, store)
                    self._pending_ask = AskUserPending(
                        store=store,
                        messages=list(messages),
                        adapter=adapter,
                        next_step=step,   # 从本步重试（还没执行）
                        target_skill=skill_name,
                        missing=missing_for_display,
                        artifacts_keys=store.keys(),
                        kind="ask_first",
                    )
                    self._log(
                        f"[Orchestrator] ⏸️  pause for ask_first: {skill_name} "
                        f"(missing={missing_for_display or 'none'})"
                    )
                    return f"__ASK_USER__:ask_first:{skill_name}"

                # ---------- 分支 3: requires 缺失 ----------
                ok, missing = SkillCatalog.check_requires(skill_name, store)
                if not ok:
                    # 🆕 v2.3.1：ask_first 已提前，这里只保留 rejection
                    self._trace.append(TraceEvent(
                        step=step, event="rejected",
                        skill=skill_name, missing=missing,
                        artifacts_before=len(store),
                    ))
                    if skill_name not in self._pending_targets:
                        self._pending_targets.append(skill_name)
                    self._log(f"[Orchestrator] ⛔ {skill_name} rejected: missing {missing}")
                    messages.append(HumanMessage(content=render_rejection_message(
                        skill_name, missing, store.summary()
                    )))
                    continue

                # ---------- 调 skill ----------
                self._log(f"[Orchestrator] → calling {skill_name}")
                try:
                    outputs = adapter.invoke(skill_name, args=action.get("args", {}))
                except Exception as e:
                    self._log(f"[Orchestrator] ❌ {skill_name} raised: {type(e).__name__}: {e}")
                    messages.append(HumanMessage(content=render_error_message(
                        skill_name, f"{type(e).__name__}: {e}"
                    )))
                    continue

                # ---------- 分支 4: skill 空输出 ----------
                if not outputs:
                    self._log(f"[Orchestrator] ⚠️ {skill_name} returned empty outputs")
                    messages.append(HumanMessage(content=render_error_message(
                        skill_name, "returned empty outputs (may have failed silently)"
                    )))
                    continue

                # ---------- 分支 2: 成功 ----------
                written = store.merge(outputs)
                self._log(f"[Orchestrator] ✅ {skill_name} produced: {list(written.keys())}")

                # 🆕 分类调用原因
                reason = self._classify_call_reason(skill_name, user_query, step)
                self._trace.append(TraceEvent(
                    step=step, event="completed",
                    skill=skill_name, produced=list(written.keys()),
                    reason=reason,
                    artifacts_before=len(store) - len(written),
                    artifacts_after=len(store),
                ))

                # 🆕 如果这次调用满足某个 pending target 的前置，清除 pending
                self._maybe_clear_pending(skill_name, store)

                if not written:
                    # 🆕 v2.3.4：master skill 预期不写 artifact
                    if not SkillCatalog.produces(skill_name):
                        signal = outputs.get(f"{skill_name}_signal", "unknown")
                        messages.append(HumanMessage(content=(
                            f"Skill `{skill_name}` produced a signal ({signal}). "
                            f"Note: master skills do NOT write to artifacts — "
                            f"their output is the signal only. "
                            f"If you need to reference this signal later, "
                            f"run `master_team` which aggregates all master "
                            f"signals into `master_analyst_signals`. "
                            f"Otherwise, continue with the next step."
                        )))
                    else:
                        # core skill 但产物被过滤（异常）
                        messages.append(HumanMessage(content=(
                            f"Skill `{skill_name}` returned outputs, but none "
                            f"were stored. Consider whether this skill can "
                            f"help with the user's request."
                        )))
                    continue

                messages.append(HumanMessage(content=render_feedback_message(
                    skill_name, list(written.keys()), store.summary()
                )))

            # ---------- max_steps 兜底 ----------
            self._log(f"[Orchestrator] ⚠️ max_steps ({self.max_steps}) reached")
            return (
                f"Reached maximum steps ({self.max_steps}). "
                f"Artifacts collected: {store.keys()}. "
                f"Please refine your query or start a new session."
            )
        finally:   # 🆕 无论从哪个 return 退出，都保存 store
            self._last_store = store
            self._session_store = store

    def _no_auto_fill_disabled_target(self, skill_name: str) -> bool:
        """如果 :no-auto-fill 开启，所有 skill 都不走 ask_first（走 rejection）。"""
        return self._no_auto_fill
    
    # ============================================================
    # 内部辅助
    # ============================================================
    def _skill_exists(self, name: str) -> bool:
        try:
            SkillCatalog.kind(name)
            return True
        except KeyError:
            return False

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(msg)

    @staticmethod
    def _extract_content(response: Any) -> str:
        """兼容 str / list[dict{type:'text'}] / AIMessage。"""
        content = getattr(response, "content", response)
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(item.get("text", ""))
                elif isinstance(item, str):
                    parts.append(item)
            return "".join(parts)
        return str(content)

    @classmethod
    def _parse_action(cls, content: str) -> Optional[dict]:
        """解析 LLM 的 JSON action，失败返回 None。"""
        data = cls._try_parse_json(content)
        if not isinstance(data, dict):
            return None
        action = data.get("action")
        if action not in ("call", "done"):
            return None
        return data

    @staticmethod
    def _try_parse_json(text: str) -> Optional[dict]:
        """三级兜底 JSON 解析（与 SkillAdapter 的解析逻辑一致）。"""
        text = text.strip()

        # 1) 直接解析
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # 2) ```json ... ``` 包裹
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                pass

        # 3) 大括号平衡块
        start = text.find("{")
        if start == -1:
            return None
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        return None
        return None


    def _maybe_clear_pending(self, skill_name: str, store) -> None:
        """如果这次 skill 调用让某个 pending target 的 requires 全部满足，清除它。"""
        satisfied_targets = []
        for target in self._pending_targets:
            if all(store.has(k) for k in SkillCatalog.requires(target)):
                satisfied_targets.append(target)
        for t in satisfied_targets:
            self._pending_targets.remove(t)


    @staticmethod
    def _can_start_pipeline(skill_name: str) -> bool:
        """只有当 skill 能产出 artifact 时，step 1 才算 pipeline_start。

        master skill（produces 空）不能作为 pipeline 起点。
        """
        return bool(SkillCatalog.produces(skill_name))


    @staticmethod
    def _is_full_pipeline_request(query: str) -> bool:
        """判断是否「完整分析」类请求。

        命中则视为「用户要求所有 core skill + master_team」。
        """
        q = query.lower()
        keywords = [
            # 中文
            "完整的分析", "完整分析", "全面分析", "全部分析",
            "完整流程", "全流程", "所有分析", "全部分析",
            # 英文
            "full analysis", "run the full", "run full",
            "run everything", "run all", "full pipeline",
        ]
        return any(kw in q for kw in keywords)


    @staticmethod
    def _is_new_topic_request(query: str) -> bool:
        """判断用户是否明确要求「新话题」（清空 session）。

        v2.3.3：只有命中关键词时才清空，否则默认复用 session store。
        """
        q = query.lower()
        keywords = [
            # 中文
            "新话题", "重新开始", "清空", "重置", "从零开始",
            "换个分析", "换话题", "新的分析",
            # 英文
            "new topic", "restart", "reset", "clear", "start over",
        ]
        return any(kw in q for kw in keywords)


    @staticmethod
    def _is_rerun_request(query: str) -> bool:
        """判断用户是否明确要求「重跑 / 重新分析」。

        v2.3.5：Idempotency 检查时用。命中则忽略 skip 规则。
        """
        q = query.lower()
        keywords = [
            "rerun", "re-run", "refresh", "重新跑", "重跑",
            "重新分析", "重新生成", "重做",
        ]
        return any(kw in q for kw in keywords)


    def _classify_call_reason(
        self, skill_name: str, user_query: str, step: int,
    ) -> str:
        """推断这次 skill 调用的原因（v1.1）。

        Returns:
            "pipeline_start"        第一次调用且 skill 能产出 artifact
            "user_named"            用户在 query 里明确提到了这个 skill
            "auto_fill_for_<X>"     为了满足 pending 或 user_skills 里的 X
            "llm_master_misselect"  master skill（produces 空）+ 用户没要求
            "llm_selected"          LLM 自主选择
        """
        # 0. step 1 + 能产出 artifact + 首次 run → pipeline_start
        if step == 1 and self._can_start_pipeline(skill_name) and self._is_first_run:
            return "pipeline_start"

        produces = set(SkillCatalog.produces(skill_name))

        # 1. 用户明确提到的 skill
        if skill_name in self._user_skills:
            return "user_named"

        # 2. 在填某个 pending target 的 requires（先失败再补路径）
        if produces:
            for target in self._pending_targets:
                if produces & set(SkillCatalog.requires(target)):
                    return f"auto_fill_for_{target}"

        # 3. 在填某个 user_skills 里的 target 的 requires（预判性补前置路径）
        if produces:
            for target in self._user_skills:
                if target == skill_name:
                    continue   # 自己不是自己的前置
                if produces & set(SkillCatalog.requires(target)):
                    return f"auto_fill_for_{target}"

        # 4. master skill（produces 空）+ 用户没要求 → LLM 误选
        if not produces:
            return "llm_master_misselect"

        return "llm_selected"


    def _extract_user_skills(self, query: str) -> set[str]:
        """从 query 中提取用户明确提到的 skill 集合。

        - 完整分析请求 → 视为用户要求所有 core skill + master_team
        - 否则走别名匹配（复用 _skill_named_in_query）
        """
        if self._is_full_pipeline_request(query):
            return set(SkillCatalog.core_skill_names()) | {"master_team"}

        mentioned: set[str] = set()
        for name in SkillCatalog.all_skill_names():
            if self._skill_named_in_query(name, query):
                mentioned.add(name)
        return mentioned


    @staticmethod
    def _skill_named_in_query(skill_name: str, user_query: str) -> bool:
        """保守检查：用户 query 里是否明确提到了这个 skill。

        匹配策略：
        - 完整 skill_name（下划线转空格）出现在 query 里
        - 中英文关键词：skill 的功能名
        """
        q = user_query.lower().replace("_", " ")
        sn = skill_name.lower().replace("_", " ")
        if sn in q:
            return True

        # 常见别名
        aliases = {
            "market_analyst": ["market", "技术面", "技术分析"],
            "social_analyst": ["social", "情绪", "舆情"],
            "news_analyst": ["news", "新闻"],
            "fundamentals_analyst": ["fundamental", "基本面"],
            "trader": ["trader", "交易计划"],
            "research_team": ["research", "研究", "多空", "辩论"],
            "risk_team": ["risk", "风控", "风险"],
            "portfolio_manager": ["portfolio", "最终决策", "组合"],
            "master_team": ["master", "大师"],
        }
        return any(a in q for a in aliases.get(skill_name, []))


    # ============================================================
    # 🆕 v2.3：REPL 命令的 API
    # ============================================================
    def has_pending_ask(self) -> bool:
        """是否有待用户确认的 ask_first。"""
        return self._pending_ask is not None

    def get_pending_ask_summary(self) -> str:
        """返回待确认的 ask_first 摘要（供 REPL 显示）。"""
        if not self._pending_ask:
            return ""
        p = self._pending_ask
        artifacts_str = ", ".join(f"`{k}`" for k in p.artifacts_keys) or "(空)"

        if p.missing:
            # 缺前置场景
            missing_str = ", ".join(f"`{k}`" for k in p.missing)
            return (
                f"## ⏸️ 需要确认\n\n"
                f"Skill `{p.target_skill}` 缺前置：{missing_str}\n\n"
                f"**当前 artifacts**：{artifacts_str}\n\n"
                f"输入 `:yes` 批准继续（会先补前置），`:no` 取消。"
            )
        # requires 满足但 skill 是重型（B 修复后）
        reason = {
            "master_team":       "运行 19 位大师，约 5 分钟",
            "research_team":     "多轮 Bull↔Bear 辩论，约 3-5 分钟",
            "risk_team":         "5 轮 × 3 人风险辩论，约 3-5 分钟",
            "portfolio_manager": "综合所有前置做最终决策，约 1-2 分钟",
        }.get(p.target_skill, "耗时较长")
        return (
            f"## ⏸️ 需要确认\n\n"
            f"`{p.target_skill}` 是重型 skill（{reason}）。\n\n"
            f"**当前 artifacts**：{artifacts_str}\n\n"
            f"输入 `:yes` 继续，`:no` 取消。"
        )

    def cancel_pending(self) -> str:
        """取消 pending ask（只处理 :no）。"""
        if self._pending_ask is None:
            return "没有待确认的操作。"
        target = self._pending_ask.target_skill
        self._pending_ask = None
        self._log(f"[Orchestrator] ❌ user cancelled pending ask: {target}")
        return f"已取消 `{target}`。"

    # 🆕 v2.3.1：rejection 相关 API
    def has_pending_rejection(self) -> bool:
        """是否有被拒但未完成的 target。"""
        return self._pending_rejection is not None

    def has_any_pending(self) -> bool:
        """ask_first 或 rejection 任一待确认。"""
        return self._pending_ask is not None or self._pending_rejection is not None

    def get_rejection_summary(self) -> str:
        """rejection 摘要（供 REPL 显示）。"""
        if not self._pending_rejection:
            return ""
        p = self._pending_rejection
        targets_str = ", ".join(f"`{t}`" for t in p.pending_targets)
        artifacts_str = ", ".join(f"`{k}`" for k in p.artifacts_keys) or "(空)"
        return (
            f"## ⏸️ 需要确认\n\n"
            f"以下 skill 因缺前置被拒：{targets_str}\n\n"
            f"**当前 artifacts**：{artifacts_str}\n\n"
            f"输入 `:yes` 继续（会先补前置再运行），`:no` 放弃。"
        )

    def cancel_rejection(self) -> str:
        """取消 rejection 待办。"""
        if self._pending_rejection is None:
            return "没有待确认的 rejection。"
        targets = self._pending_rejection.pending_targets
        self._pending_rejection = None
        self._pending_targets.clear()
        self._log(f"[Orchestrator] ❌ user cancelled rejection: {targets}")
        return f"已取消：{', '.join(targets)}"

    def cancel_current(self) -> str:
        """取消当前的 pending（ask_first 或 rejection）。"""
        if self._pending_ask is not None:
            return self.cancel_pending()
        if self._pending_rejection is not None:
            return self.cancel_rejection()
        return "没有待确认的操作。"

    def clear_session(self) -> int:
        """清空 session store 和 trace（供 :clear 命令）。

        Returns:
            清空的 artifacts 数量
        """
        cleared = len(self._session_store) if self._session_store else 0
        self._session_store = None
        self._last_store = None
        self._trace = []
        self._pending_targets = []
        self._pending_ask = None
        self._pending_rejection = None
        self._user_skills = set()
        self._is_first_run = True
        self._log(f"[Orchestrator] 🗑️ cleared session ({cleared} artifacts)")
        return cleared
    
    # 保留 resolve_pending 作为别名（向后兼容），但只做 cancel 逻辑
    def resolve_pending(self, approved: bool) -> str:
        """兼容旧接口：approved=True 不做事（:yes 应直接调 run(continue_pending=True)）。"""
        if approved:
            if self._pending_ask is None:
                return "没有待确认的操作。"
            return f"已批准，请继续执行。"
        return self.cancel_pending()

    def undo(self) -> bool:
        if self._pending_ask is not None or self._pending_rejection is not None:
            return False
        if self._last_store is None:
            return False
        return self._last_store.undo()

    def set_no_auto_fill(self, enabled: bool) -> None:
        """开启/关闭严格模式（所有 skill 走 rejection，不自动补）。"""
        self._no_auto_fill = enabled
        self._log(f"[Orchestrator] :no_auto_fill = {enabled}")


    def render_trace(self) -> str:
        """把 trace 渲染为 Markdown（给 REPL 显示）。

        v1.1 修复：
            1. 用 `- ` 列表格式（避免 rich Markdown 把多行挤成一段）
            2. 跳过 llm_action 事件（completed/rejected 已覆盖）
            3. 新增 llm_master_misselect 标记
        """
        if not self._trace:
            return "(no trace)"

        lines = ["## 🧭 决策轨迹", ""]

        # 渲染主体：跳过 llm_action（与 completed/rejected 重复）
        for e in self._trace:
            if e.event == "llm_action":
                continue

            if e.event == "rejected":
                missing_str = ", ".join(f"`{k}`" for k in (e.missing or []))
                lines.append(
                    f"- **Step {e.step}** ⛔ `{e.skill}` 被拒（缺 {missing_str}）"
                )

            elif e.event == "completed":
                # 标记与原因
                if e.reason == "pipeline_start":
                    marker, label = "🚀", "起点"
                elif e.reason == "user_named":
                    marker, label = "✅", "用户要求"
                elif e.reason == "llm_selected":
                    marker, label = "🤖", "LLM 自选"
                elif e.reason == "llm_master_misselect":
                    marker, label = "⚠️", "LLM 误选（master 不产出 core artifact）"
                elif e.reason.startswith("auto_fill_for_"):
                    target = e.reason.replace("auto_fill_for_", "")
                    marker, label = "🔄", f"补前置→{target}"
                else:
                    marker, label = "❓", e.reason

                produced_str = (
                    ", ".join(f"`{k}`" for k in (e.produced or []))
                    or "(空)"
                )
                lines.append(
                    f"- **Step {e.step}** {marker} `{e.skill}` → "
                    f"[{produced_str}] （{label}）"
                )

            elif e.event == "done":
                lines.append(f"- **Step {e.step}** 🏁 完成")

            elif e.event == "parse_fail":
                lines.append(f"- **Step {e.step}** ⚠️ JSON 解析失败")

            elif e.event == "error":
                lines.append(f"- **Step {e.step}** ❌ 错误：{e.error_msg}")

        # ── 汇总 ──
        completed = [e for e in self._trace if e.event == "completed"]

        def _unique_skills(predicate):
            """保持首次出现顺序去重。"""
            return list(dict.fromkeys(
                e.skill for e in completed if predicate(e)
            ))

        user_req = _unique_skills(
            lambda e: e.reason in ("pipeline_start", "user_named")
        )
        auto_filled = _unique_skills(
            lambda e: e.reason.startswith("auto_fill_for_")
        )
        llm_selected = _unique_skills(
            lambda e: e.reason == "llm_selected"
        )
        misselected = _unique_skills(
            lambda e: e.reason == "llm_master_misselect"
        )

        lines.append("")
        lines.append("### 📊 汇总")
        lines.append("")

        if user_req:
            lines.append(
                f"- ✅ **用户/流水线要求**："
                f"{', '.join(f'`{s}`' for s in user_req)}"
            )
        if auto_filled:
            lines.append(
                f"- 🔄 **自动补前置**："
                f"{', '.join(f'`{s}`' for s in auto_filled)}"
            )
        if llm_selected:
            lines.append(
                f"- 🤖 **LLM 主动选择**："
                f"{', '.join(f'`{s}`' for s in llm_selected)}"
            )
        if misselected:
            lines.append(
                f"- ⚠️ **LLM 误选（无效调用）**："
                f"{', '.join(f'`{s}`' for s in misselected)}"
            )

        if not (user_req or auto_filled or llm_selected or misselected):
            lines.append("- (无 completed 事件)")

        # 🆕 v2.3：pending ask_first 状态
        if self._pending_ask is not None:
            lines.append("")
            lines.append("### ⏸️ 等待用户确认")
            lines.append("")
            lines.append(f"- **目标**：`{self._pending_ask.target_skill}`")
            if self._pending_ask.missing:
                lines.append(
                    f"- **缺前置**："
                    f"{', '.join(f'`{k}`' for k in self._pending_ask.missing)}"
                )
            lines.append("- 输入 `:yes` 批准，`:no` 取消")

        # 🆕 v2.3.1：pending rejection 状态
        if self._pending_rejection is not None:
            lines.append("")
            lines.append("### ⏸️ 等待用户确认（rejection）")
            lines.append("")
            targets_str = ", ".join(
                f"`{t}`" for t in self._pending_rejection.pending_targets
            )
            lines.append(f"- **被拒 skill**：{targets_str}")
            lines.append("- 输入 `:yes` 继续，`:no` 取消")

        # 🆕 v2.3.3：session 状态
        if self._session_store is not None and len(self._session_store) > 0:
            lines.append("")
            lines.append("### 💾 会话状态")
            lines.append("")
            lines.append(
                f"- **已保存 artifacts**：{len(self._session_store)} 个"
            )
            lines.append(
                "- 说「继续」可接着上次，`:clear` 清空，"
                "说「新话题」重新开始"
            )

        return "\n".join(lines)