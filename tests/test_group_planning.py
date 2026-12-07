from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from investment_agent.agent.constants import EventType
from investment_agent.agent.config import EngineConfig
from investment_agent.agent.core.loop.base_loop import BaseLoopEngine
from investment_agent.agent.group.group_runner import GroupEngine
from investment_agent.agent.group.capabilities import (
    ExecutionRequirements,
    build_member_capability_profile,
    inspect_capability_payload,
    validate_execution_requirements,
)
from investment_agent.agent.group.member_engine import build_member_engine
from investment_agent.agent.config import AgentRunConfig
from investment_agent.agent.group.host_engine import (
    CAPABILITY_INSPECT_TOOL_NAME,
    HostRouter,
    build_tools_schema,
)
from investment_agent.agent.group.planning import (
    compact_research_text,
    normalize_group_plan,
    parse_group_plan_text,
    plan_step_states,
    ready_step_ids,
)
from investment_agent.agent.llm.types import LLMResponse, StopReason, ToolCall
from investment_agent.agent.llm.provider import ToolChoiceUnsupportedError
from investment_agent.app import db
from investment_agent.app.storage import SqliteStorage


MEMBERS = [
    {"id": "research", "name": "研究员"},
    {"id": "audit", "name": "复核员"},
]


class GroupPlanValidationTests(unittest.TestCase):
    def _plan(self, steps: list[dict]) -> dict:
        return {"overview": "完成研究并复核", "steps": steps}

    def test_valid_plan_normalizes_owner_names(self) -> None:
        plan = normalize_group_plan(self._plan([
            {
                "id": "research",
                "title": "研究",
                "assignee": "研究员",
                "instruction": "整理关键事实",
                "depends_on": [],
                "expected_output": "研究简报",
                "acceptance": "关键事实带来源",
            },
            {
                "id": "audit",
                "title": "复核",
                "assignee": "复核员",
                "instruction": "核对事实",
                "depends_on": ["research"],
                "expected_output": "复核意见",
                "acceptance": "逐项核对",
            },
        ]), MEMBERS)

        self.assertEqual(plan.steps[0].assignee_agent_id, "research")
        self.assertEqual(plan.steps[1].depends_on, ("research",))

    def test_unknown_owner_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "不是本群成员"):
            normalize_group_plan(self._plan([
                {
                    "id": "one",
                    "title": "任务",
                    "assignee_agent_id": "missing",
                    "instruction": "执行",
                    "depends_on": [],
                    "expected_output": "结果",
                    "acceptance": "检查",
                }
            ]), MEMBERS)

    def test_cycle_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "循环依赖"):
            normalize_group_plan(self._plan([
                {
                    "id": "a",
                    "title": "A",
                    "assignee_agent_id": "research",
                    "instruction": "A",
                    "depends_on": ["b"],
                    "expected_output": "A",
                    "acceptance": "A",
                },
                {
                    "id": "b",
                    "title": "B",
                    "assignee_agent_id": "audit",
                    "instruction": "B",
                    "depends_on": ["a"],
                    "expected_output": "B",
                    "acceptance": "B",
                },
            ]), MEMBERS)

    def test_failed_dependency_blocks_only_downstream(self) -> None:
        steps = [
            {"id": "a", "depends_on": []},
            {"id": "b", "depends_on": []},
            {"id": "c", "depends_on": ["a"]},
        ]
        tasks = {
            "a": {"status": "error"},
            "b": {"status": "done"},
            "c": {"status": "waiting"},
        }

        states = plan_step_states(steps, tasks)

        self.assertEqual(states["a"], "error")
        self.assertEqual(states["b"], "done")
        self.assertEqual(states["c"], "blocked")
        self.assertEqual(ready_step_ids(steps, states), [])

    def test_coordinator_tools_use_controlled_actions(self) -> None:
        names = {tool["name"] for tool in build_tools_schema(MEMBERS)}
        self.assertEqual(names, {"assign_task", "ask_bot", "finish_discussion"})

    def test_plan_json_can_be_parsed_from_fenced_text(self) -> None:
        text = "计划如下：\n```json\n" + json.dumps({
            "overview": "测试",
            "steps": [
                {
                    "id": "one",
                    "title": "步骤",
                    "assignee_agent_id": "research",
                    "instruction": "执行",
                    "depends_on": [],
                    "expected_output": "结果",
                    "acceptance": "检查",
                }
            ],
        }, ensure_ascii=False) + "\n```"

        plan = parse_group_plan_text(text, MEMBERS)

        self.assertEqual(plan.overview, "测试")
        self.assertEqual(plan.steps[0].id, "one")

    def test_plan_json_can_be_parsed_from_leading_prose(self) -> None:
        payload = {
            "overview": "嵌入对象",
            "steps": [{
                "id": "one",
                "title": "步骤",
                "assignee_agent_id": "research",
                "instruction": "执行",
                "depends_on": [],
                "expected_output": "结果",
                "acceptance": "检查",
            }],
        }

        plan = parse_group_plan_text(
            "计划如下：\n" + json.dumps(payload, ensure_ascii=False),
            MEMBERS,
        )

        self.assertEqual(plan.overview, "嵌入对象")
        self.assertEqual(plan.steps[0].id, "one")

    def test_invalid_embedded_plan_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            parse_group_plan_text(
                '计划如下：\n{"overview":"无效","steps":[]}',
                MEMBERS,
            )

    def test_compact_research_is_deterministic(self) -> None:
        text = "A" * 100 + "B" * 100
        compact = compact_research_text(text, 80)
        self.assertLessEqual(len(compact), 80)
        self.assertIn("按预算截断", compact)


class _FakeProvider:
    def __init__(self, response: LLMResponse):
        self.response = response
        self.calls: list[dict] = []

    def convert_messages(self, messages):
        return messages

    async def chat(self, **_kwargs) -> LLMResponse:
        self.calls.append(dict(_kwargs))
        return self.response


class _SequenceProvider:
    def __init__(self, responses: list[LLMResponse]):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def convert_messages(self, messages):
        return messages

    async def chat(self, **_kwargs) -> LLMResponse:
        self.calls.append(dict(_kwargs))
        return self.responses.pop(0)


class TextDeltaStepTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_delta_carries_model_step(self) -> None:
        engine = BaseLoopEngine(
            "step-events",
            EngineConfig(),
            provider=_FakeProvider(LLMResponse(content="正文")),
        )

        events = [event async for event in engine._call_llm([], 3)]

        text_event = next(
            event for event in events if event["type"] == EventType.TEXT_DELTA
        )
        self.assertEqual(text_event["step"], 3)
        self.assertEqual(text_event["content"], "正文")

    async def test_truncation_marker_carries_model_step(self) -> None:
        engine = BaseLoopEngine(
            "truncation-events",
            EngineConfig(),
            provider=_FakeProvider(LLMResponse(content="")),
        )

        events = [
            event
            async for event in engine._process_response(
                [], LLMResponse(content="未完成", stop_reason=StopReason.LENGTH), 4
            )
        ]

        marker = next(
            event
            for event in events
            if event["type"] == EventType.TEXT_DELTA
        )
        self.assertEqual(marker["step"], 4)
        self.assertIn("输出被截断", marker["content"])


class CapabilityPlanningTests(unittest.TestCase):
    @staticmethod
    def _member(
        member_id: str,
        *,
        tools: list[str] | None = None,
        subagents: list[dict] | None = None,
        skills: list[str] | None = None,
        token_budget: int = 100000,
        compression: bool = True,
    ) -> dict:
        config = SimpleNamespace(
            agent_id=member_id,
            agent_name=member_id,
            tools=tools or [],
            mounted_subagents=subagents or [],
            skills=skills or [],
            token_budget=token_budget,
            max_steps=10,
            max_single_turn_output_tokens=1000,
            runtime_context_compression_enabled=compression,
            context_trim_token_threshold=5000 if compression else 0,
            max_subagent_depth=2,
            max_parallel_subagents=2,
            system_prompt="DO NOT EXPOSE THIS PROMPT",
        )
        return {
            "id": member_id,
            "name": member_id.upper(),
            "description": "generic member",
            "config": config,
        }

    def test_profile_is_derived_without_exposing_prompt(self) -> None:
        member = self._member(
            "alpha",
            tools=["reader"],
            subagents=[{
                "name": "worker",
                "description": "generic worker",
                "capabilities": ["domain.transform"],
            }],
            skills=["helper"],
            token_budget=12345,
            compression=False,
        )

        profile = build_member_capability_profile(
            member, tool_descriptions={"reader": "read text"}
        )
        payload = inspect_capability_payload([member], "alpha")

        self.assertIn("tool:reader", profile.capability_ids)
        self.assertIn("subagent:worker", profile.capability_ids)
        self.assertIn("domain.transform", profile.capability_ids)
        self.assertIn("skill:helper", profile.capability_ids)
        self.assertEqual(profile.token_budget, 12345)
        self.assertNotIn("DO NOT EXPOSE", json.dumps(payload))

    def test_plan_rejects_missing_capability(self) -> None:
        members = [self._member("alpha", tools=["reader"])]
        with self.assertRaisesRegex(ValueError, "capability_mismatch"):
            normalize_group_plan({
                "overview": "generic plan",
                "steps": [{
                    "id": "one",
                    "title": "one",
                    "assignee_agent_id": "alpha",
                    "instruction": "do work",
                    "depends_on": [],
                    "expected_output": "result",
                    "acceptance": "checked",
                    "requirements": {
                        "capabilities": ["tool:writer"],
                    },
                    "produces": [],
                }],
            }, members)

    def test_plan_accepts_artifact_from_upstream_step(self) -> None:
        members = [
            self._member("writer", tools=["writer"]),
            self._member("reader", tools=["reader"]),
        ]
        plan = normalize_group_plan({
            "overview": "generic plan",
            "steps": [
                {
                    "id": "produce",
                    "title": "produce",
                    "assignee_agent_id": "writer",
                    "instruction": "produce",
                    "depends_on": [],
                    "expected_output": "artifact",
                    "acceptance": "created",
                    "requirements": {"capabilities": ["tool:writer"]},
                    "produces": ["artifact:document"],
                },
                {
                    "id": "consume",
                    "title": "consume",
                    "assignee_agent_id": "reader",
                    "instruction": "consume",
                    "depends_on": ["produce"],
                    "expected_output": "result",
                    "acceptance": "checked",
                    "requirements": {
                        "capabilities": ["tool:reader"],
                        "input_artifacts": ["artifact:document"],
                    },
                    "produces": [],
                },
            ],
        }, members)

        self.assertEqual(plan.steps[1].depends_on, ("produce",))

    def test_runtime_requirements_block_budget_and_context_mismatch(self) -> None:
        member = self._member("alpha", token_budget=100, compression=False)
        errors = validate_execution_requirements(
            member,
            ExecutionRequirements(
                min_token_budget=200,
                large_context=True,
            ),
        )
        self.assertEqual(
            {item["code"] for item in errors},
            {"budget_policy_mismatch", "context_policy_mismatch"},
        )


class GroupMemberTextAggregationTests(unittest.IsolatedAsyncioTestCase):
    async def test_member_text_uses_paragraph_steps_and_excludes_nested_agents(
        self,
    ) -> None:
        engine = GroupEngine(
            task_id="member-text",
            session_id="member-text-session",
            group={"name": "测试群"},
            host_provider=None,
            members=[],
            storage=None,
        )
        member = {
            "id": "research",
            "name": "研究员",
            "config": SimpleNamespace(token_budget=0),
        }
        handoff = {
            "source_question": "测试问题",
            "instruction": "执行测试",
        }

        class _FakeMemberEngine:
            tokens = None

            def bind_interrupt_event(self, _event) -> None:
                pass

            async def run(self, _messages):
                yield {
                    "type": EventType.TEXT_DELTA,
                    "step": 1,
                    "content": "第一段",
                }
                yield {
                    "type": EventType.TEXT_DELTA,
                    "step": 1,
                    "content": "\n继续",
                }
                yield {
                    "type": EventType.TEXT_DELTA,
                    "step": 2,
                    "content": "子 Agent 正文\n```text\nscope: ignored",
                    "depth": 1,
                    "delegate_id": "subagent_one",
                }
                yield {
                    "type": EventType.TEXT_DELTA,
                    "step": 3,
                    "content": "\n## 子 Agent 标题",
                    "depth": 2,
                    "delegate_id": "subagent_two",
                }
                yield {
                    "type": EventType.TEXT_DELTA,
                    "step": 4,
                    "content": "## 成员第二节",
                }

        text_parts: list[str] = []
        with patch(
            "investment_agent.agent.group.group_runner.build_member_engine",
            return_value=_FakeMemberEngine(),
        ):
            events = [
                event
                async for event in engine._run_member_turn(
                    member,
                    handoff,
                    delegate_id="member_test",
                    round_no=1,
                    text_parts=text_parts,
                )
            ]

        text = "".join(text_parts).strip()
        self.assertEqual(text, "第一段\n继续\n\n## 成员第二节")
        self.assertNotIn("子 Agent", text)
        self.assertTrue(
            any(event["type"] == EventType.MEMBER_TURN_END for event in events)
        )


class HostRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_assign_and_ask_are_parsed(self) -> None:
        response = LLMResponse(
            content="",
            tool_calls=[
                ToolCall(
                    id="1",
                    name="assign_task",
                    input={
                        "member": "research",
                        "score": 0.9,
                        "title": "整理事实",
                        "instruction": "整理关键事实",
                    },
                ),
                ToolCall(
                    id="2",
                    name="ask_bot",
                    input={
                        "member": "audit",
                        "task_id": "task-1",
                        "question": "请核对来源",
                    },
                ),
            ],
        )
        router = HostRouter(_FakeProvider(response), MEMBERS)

        result = await router.plan([{"role": "user", "content": "分析公司"}])

        self.assertEqual([item["action"] for item in result.handoffs], ["assign", "ask"])
        self.assertEqual(result.handoffs[1]["include_task_ids"], ["task-1"])

    async def test_route_rejects_invalid_capability_requirements(self) -> None:
        member = CapabilityPlanningTests._member("research", tools=["reader"])
        response = LLMResponse(
            content="",
            tool_calls=[ToolCall(
                id="assign",
                name="assign_task",
                input={
                    "member": "research",
                    "score": 0.9,
                    "title": "task",
                    "instruction": "use writer",
                    "requirements": {"capabilities": ["tool:writer"]},
                },
            )],
        )
        router = HostRouter(_FakeProvider(response), [member])

        result = await router.plan([{"role": "user", "content": "test"}])

        self.assertEqual(result.handoffs, [])
        self.assertEqual(result.dropped[0]["error_code"], "capability_mismatch")

    async def test_host_can_inspect_then_submit_plan(self) -> None:
        provider = _SequenceProvider([
            LLMResponse(
                content="",
                tool_calls=[ToolCall(
                    id="inspect",
                    name=CAPABILITY_INSPECT_TOOL_NAME,
                    input={"member": "research"},
                )],
            ),
            LLMResponse(
                content="",
                tool_calls=[ToolCall(
                    id="plan",
                    name="propose_group_plan",
                    input={
                        "overview": "generic",
                        "steps": [{
                            "id": "one",
                            "title": "one",
                            "assignee_agent_id": "research",
                            "instruction": "work",
                            "depends_on": [],
                            "expected_output": "result",
                            "acceptance": "checked",
                            "requirements": {},
                            "produces": [],
                        }],
                    },
                )],
            ),
        ])
        router = HostRouter(provider, MEMBERS)

        result = await router.propose_group_plan([
            {"role": "user", "content": "test"}
        ])

        self.assertIsNotNone(result.plan)
        self.assertEqual(len(result.responses), 2)

    async def test_invalid_json_fallback_returns_result_instead_of_raising(
        self,
    ) -> None:
        provider = _SequenceProvider([
            LLMResponse(content="没有提交计划"),
            LLMResponse(
                content='计划如下：\n{"overview":"无效","steps":[]}'
            ),
        ])
        router = HostRouter(provider, MEMBERS)

        result = await router.propose_group_plan([
            {"role": "user", "content": "test"}
        ])

        self.assertIsNone(result.plan)
        self.assertEqual(result.error_code, "json_fallback_invalid")

    async def test_structured_plan_is_validated(self) -> None:
        response = LLMResponse(
            content="",
            tool_calls=[
                ToolCall(
                    id="plan",
                    name="propose_group_plan",
                    input={
                        "overview": "研究并复核",
                        "steps": [
                            {
                                "id": "research",
                                "title": "研究",
                                "assignee_agent_id": "research",
                                "instruction": "整理事实",
                                "depends_on": [],
                                "expected_output": "简报",
                                "acceptance": "有来源",
                            }
                        ],
                    },
                )
            ],
        )
        router = HostRouter(_FakeProvider(response), MEMBERS)

        result = await router.propose_group_plan([
            {"role": "user", "content": "分析公司"}
        ])

        self.assertIsNotNone(result.plan)
        self.assertEqual(result.plan.steps[0].assignee_agent_id, "research")

    async def test_unsupported_tool_choice_falls_back_to_json(self) -> None:
        class Provider:
            def __init__(self):
                self.calls = []

            async def chat(self, **kwargs):
                self.calls.append(dict(kwargs))
                if kwargs.get("tool_choice") == "required":
                    raise ToolChoiceUnsupportedError("unsupported tool_choice")
                return LLMResponse(content=json.dumps({
                    "overview": "兼容计划",
                    "steps": [
                        {
                            "id": "research",
                            "title": "研究",
                            "assignee_agent_id": "research",
                            "instruction": "整理事实",
                            "depends_on": [],
                            "expected_output": "简报",
                            "acceptance": "有来源",
                        }
                    ],
                }, ensure_ascii=False))

        provider = Provider()
        router = HostRouter(provider, MEMBERS)
        result = await router.propose_group_plan([
            {"role": "user", "content": "分析公司"}
        ])

        self.assertIsNotNone(result.plan)
        self.assertEqual(provider.calls[1]["tool_choice"], "none")
        self.assertEqual(result.diagnostics[0]["error_code"], "provider_tool_choice_unsupported")


class GroupPlanStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db_path = db.DB_PATH
        db.DB_PATH = Path(self._tmp.name) / "agent.db"
        await db.init_db()

    async def asyncTearDown(self) -> None:
        db.DB_PATH = self._old_db_path
        self._tmp.cleanup()

    async def test_plan_tasks_and_progress_round_trip(self) -> None:
        storage = SqliteStorage()
        plan = normalize_group_plan({
            "overview": "研究并复核",
            "steps": [
                {
                    "id": "research",
                    "title": "研究",
                    "assignee_agent_id": "research",
                    "instruction": "整理事实",
                    "depends_on": [],
                    "expected_output": "简报",
                    "acceptance": "有来源",
                },
                {
                    "id": "audit",
                    "title": "复核",
                    "assignee_agent_id": "audit",
                    "instruction": "核对",
                    "depends_on": ["research"],
                    "expected_output": "意见",
                    "acceptance": "完成核对",
                },
            ],
        }, MEMBERS)
        saved = await storage.save_group_plan(
            "session-1", "run-1", plan, "data/plans/session-1.md"
        )
        claimed = await storage.claim_group_plan_for_execution(saved["id"])
        self.assertEqual(claimed["status"], "running")

        tasks = await storage.create_group_plan_tasks(
            plan_id=saved["id"],
            session_id="session-1",
            run_task_id="run-1",
            plan=plan.to_dict(),
        )
        self.assertEqual(len(tasks), 2)
        await storage.update_group_task_status(
            tasks[0]["id"], "error", error="数据不足", finished=True
        )

        view = await storage.get_group_plan_view("session-1")
        self.assertIsNotNone(view)
        self.assertEqual(view["steps"][0]["status"], "error")
        self.assertEqual(view["steps"][1]["status"], "blocked")

    async def test_approved_plan_executes_in_dependency_order(self) -> None:
        storage = SqliteStorage()
        plan = normalize_group_plan({
            "overview": "研究并复核",
            "steps": [
                {
                    "id": "research",
                    "title": "研究",
                    "assignee_agent_id": "research",
                    "instruction": "整理事实",
                    "depends_on": [],
                    "expected_output": "简报",
                    "acceptance": "有来源",
                },
                {
                    "id": "audit",
                    "title": "复核",
                    "assignee_agent_id": "audit",
                    "instruction": "核对事实",
                    "depends_on": ["research"],
                    "expected_output": "意见",
                    "acceptance": "完成核对",
                },
            ],
        }, MEMBERS)
        saved = await storage.save_group_plan(
            "session-order", "planning-run", plan, "data/plans/session-order.md"
        )
        await storage.claim_group_plan_for_execution(saved["id"])
        engine = GroupEngine(
            task_id="execution-run",
            session_id="session-order",
            group={"name": "测试群", "summarize": 0, "max_rounds": 3},
            host_provider=_FakeProvider(LLMResponse(content="")),
            members=MEMBERS,
            storage=storage,
            approved_plan_id=saved["id"],
        )

        async def fake_member_turn(
            _self, member, handoff, *, delegate_id, round_no, text_parts,
        ):
            text = f"{member['id']} result"
            text_parts.append(text)
            yield {"type": EventType.TEXT_DELTA, "content": text}
            yield {
                "type": EventType.MEMBER_TURN_END,
                "speaker": member["id"],
                "delegate_id": delegate_id,
                "depth": 1,
                "round": round_no,
            }

        with patch.object(GroupEngine, "_run_member_turn", fake_member_turn):
            events = [event async for event in engine.run([])]

        self.assertTrue(any(event["type"] == EventType.DONE for event in events))
        tasks = await storage.list_group_plan_tasks(saved["id"])
        self.assertEqual([task["status"] for task in tasks], ["done", "done"])
        final = await storage.get_group_plan(saved["id"])
        self.assertEqual(final["status"], "completed")

    async def test_planning_mode_researches_then_emits_plan_ready(self) -> None:
        storage = SqliteStorage()
        provider = _SequenceProvider([
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="research",
                        name="assign_task",
                        input={
                            "member": "research",
                            "score": 0.9,
                            "title": "只读调研",
                            "instruction": "检查可用的数据和缺口",
                        },
                    )
                ],
            ),
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="plan",
                        name="propose_group_plan",
                        input={
                            "overview": "完成研究并复核",
                            "steps": [
                                {
                                    "id": "research",
                                    "title": "研究",
                                    "assignee_agent_id": "research",
                                    "instruction": "整理事实",
                                    "depends_on": [],
                                    "expected_output": "简报",
                                    "acceptance": "有来源",
                                }
                            ],
                        },
                    )
                ],
            ),
        ])
        engine = GroupEngine(
            task_id="planning-run",
            session_id="session-planning",
            group={"name": "测试群", "summarize": 0, "max_rounds": 3},
            host_provider=provider,
            members=MEMBERS,
            storage=storage,
            collaboration_mode="plan",
        )
        planning_flags: list[bool] = []

        async def fake_member_turn(
            _self, member, handoff, *, delegate_id, round_no, text_parts,
        ):
            planning_flags.append(bool(handoff.get("planning_mode")))
            text = "只读调研结果"
            text_parts.append(text)
            yield {"type": EventType.TEXT_DELTA, "content": text}
            yield {
                "type": EventType.MEMBER_TURN_END,
                "speaker": member["id"],
                "delegate_id": delegate_id,
                "depth": 1,
                "round": round_no,
            }

        with (
            patch.object(GroupEngine, "_run_member_turn", fake_member_turn),
            patch(
                "investment_agent.agent.group.group_runner.plan_file_path",
                return_value=Path(self._tmp.name) / "session-planning.md",
            ),
            patch(
                "investment_agent.agent.group.group_runner.plan_relpath",
                return_value="data/plans/session-planning.md",
            ),
        ):
            events = [event async for event in engine.run([
                {"role": "user", "content": "请分析公司并制定计划"}
            ])]

        self.assertEqual(planning_flags, [True])
        plan_events = [event for event in events if event["type"] == EventType.PLAN_READY]
        self.assertEqual(len(plan_events), 1)
        latest = await storage.get_latest_group_plan("session-planning")
        self.assertEqual(latest["status"], "pending_approval")
        self.assertEqual(provider.calls[1]["tool_choice"], "required")

    async def test_plan_generation_uses_json_fallback(self) -> None:
        storage = SqliteStorage()
        provider = _SequenceProvider([
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="research",
                        name="assign_task",
                        input={
                            "member": "research",
                            "score": 0.9,
                            "title": "只读调研",
                            "instruction": "检查数据和缺口",
                        },
                    )
                ],
            ),
            LLMResponse(content="这是一个没有工具调用的计划文本"),
            LLMResponse(content=json.dumps({
                "overview": "完成研究并复核",
                "steps": [
                    {
                        "id": "research",
                        "title": "研究",
                        "assignee_agent_id": "research",
                        "instruction": "整理事实",
                        "depends_on": [],
                        "expected_output": "简报",
                        "acceptance": "有来源",
                    }
                ],
            }, ensure_ascii=False)),
        ])
        engine = GroupEngine(
            task_id="planning-fallback",
            session_id="session-fallback",
            group={"name": "测试群", "summarize": 0, "max_rounds": 3},
            host_provider=provider,
            members=MEMBERS,
            storage=storage,
            collaboration_mode="plan",
        )

        async def fake_member_turn(
            _self, member, handoff, *, delegate_id, round_no, text_parts,
        ):
            text_parts.append("调研简报")
            yield {"type": EventType.TEXT_DELTA, "content": "调研简报"}
            yield {
                "type": EventType.MEMBER_TURN_END,
                "speaker": member["id"],
                "delegate_id": delegate_id,
                "depth": 1,
                "round": round_no,
            }

        with (
            patch.object(GroupEngine, "_run_member_turn", fake_member_turn),
            patch(
                "investment_agent.agent.group.group_runner.plan_file_path",
                return_value=Path(self._tmp.name) / "session-fallback.md",
            ),
            patch(
                "investment_agent.agent.group.group_runner.plan_relpath",
                return_value="data/plans/session-fallback.md",
            ),
        ):
            events = [event async for event in engine.run([
                {"role": "user", "content": "制定分析计划"}
            ])]

        self.assertTrue(any(event["type"] == EventType.PLAN_READY for event in events))
        coordinator_events = [
            event for event in events
            if event["type"] == EventType.COORDINATOR_LLM
        ]
        self.assertEqual([event["mode"] for event in coordinator_events], ["tool", "json"])
        self.assertEqual(provider.calls[1]["tool_choice"], "required")
        self.assertEqual(provider.calls[2]["tool_choice"], "none")
        draft = await storage.get_latest_group_plan_draft("session-fallback")
        self.assertEqual(draft["status"], "completed")

    async def test_plan_generation_failure_persists_retryable_draft(self) -> None:
        storage = SqliteStorage()
        provider = _SequenceProvider([
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="research",
                        name="assign_task",
                        input={
                            "member": "research",
                            "score": 0.9,
                            "title": "只读调研",
                            "instruction": "检查数据和缺口",
                        },
                    )
                ],
            ),
            LLMResponse(content="普通文本"),
            LLMResponse(content="仍然不是 JSON"),
        ])
        engine = GroupEngine(
            task_id="planning-failed-draft",
            session_id="session-failed-draft",
            group={"name": "测试群", "summarize": 0, "max_rounds": 3},
            host_provider=provider,
            members=MEMBERS,
            storage=storage,
            collaboration_mode="plan",
        )

        async def fake_member_turn(
            _self, member, handoff, *, delegate_id, round_no, text_parts,
        ):
            text_parts.append("调研简报")
            yield {"type": EventType.TEXT_DELTA, "content": "调研简报"}
            yield {
                "type": EventType.MEMBER_TURN_END,
                "speaker": member["id"],
                "delegate_id": delegate_id,
                "depth": 1,
                "round": round_no,
            }

        with patch.object(GroupEngine, "_run_member_turn", fake_member_turn):
            events = [event async for event in engine.run([
                {"role": "user", "content": "制定分析计划"}
            ])]

        errors = [
            event for event in events
            if event["type"] == EventType.ERROR
            and event.get("code") == "plan_generation_failed"
        ]
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0]["retryable"])
        draft = await storage.get_latest_group_plan_draft("session-failed-draft")
        self.assertEqual(draft["status"], "retry_pending")
        self.assertEqual(draft["error_code"], "json_fallback_invalid")
        view = await storage.get_group_plan_view("session-failed-draft")
        self.assertIsNone(view["plan"])
        self.assertEqual(view["draft"]["id"], draft["id"])

    async def test_draft_compilation_skips_member_research(self) -> None:
        storage = SqliteStorage()
        draft = await storage.create_group_plan_draft(
            session_id="session-retry",
            source_task_id="old-run",
            source_user_message_id="user-1",
            research_outputs=[
                {"member": "research", "name": "研究员", "text": "已调研"}
            ],
        )
        await storage.update_group_plan_draft(draft["id"], "retry_pending")
        claimed = await storage.claim_group_plan_draft_for_compile(draft["id"])
        self.assertEqual(claimed["status"], "compiling")
        provider = _FakeProvider(LLMResponse(
            content="",
            tool_calls=[
                ToolCall(
                    id="plan",
                    name="propose_group_plan",
                    input={
                        "overview": "重试计划",
                        "steps": [
                            {
                                "id": "research",
                                "title": "研究",
                                "assignee_agent_id": "research",
                                "instruction": "整理事实",
                                "depends_on": [],
                                "expected_output": "简报",
                                "acceptance": "有来源",
                            }
                        ],
                    },
                )
            ],
        ))
        engine = GroupEngine(
            task_id="retry-run",
            session_id="session-retry",
            group={"name": "测试群", "summarize": 0, "max_rounds": 3},
            host_provider=provider,
            members=MEMBERS,
            storage=storage,
            collaboration_mode="plan",
            plan_draft_id=draft["id"],
        )
        with (
            patch.object(
                GroupEngine,
                "_run_member_turn",
                side_effect=AssertionError("member research must not run"),
            ),
            patch(
                "investment_agent.agent.group.group_runner.plan_file_path",
                return_value=Path(self._tmp.name) / "session-retry.md",
            ),
            patch(
                "investment_agent.agent.group.group_runner.plan_relpath",
                return_value="data/plans/session-retry.md",
            ),
        ):
            events = [event async for event in engine.run([])]

        self.assertTrue(any(event["type"] == EventType.PLAN_READY for event in events))
        completed = await storage.get_group_plan_draft(draft["id"])
        self.assertEqual(completed["status"], "completed")

    async def test_readonly_member_engine_blocks_mutating_tools(self) -> None:
        config = AgentRunConfig(
            provider=_FakeProvider(LLMResponse(content="")),
            agent_id="research",
            tools=["read_file", "write_file", "run_command", "run_python_script"],
        )
        engine = build_member_engine(
            config,
            "readonly-member",
            SqliteStorage(),
            collaboration_mode="readonly",
        )

        tool_names = {tool["name"] for tool in engine.tools}
        self.assertIn("read_file", tool_names)
        self.assertNotIn("write_file", tool_names)
        self.assertNotIn("run_command", tool_names)
        self.assertNotIn("run_python_script", tool_names)
        self.assertNotIn("propose_plan", tool_names)

    async def test_legacy_failed_plan_research_can_be_recovered(self) -> None:
        storage = SqliteStorage()
        async with db.get_db() as conn:
            await conn.execute(
                "INSERT INTO messages "
                "(id, session_id, task_id, role, content, speaker, speaker_name, created_at) "
                "VALUES (?, ?, ?, 'user', ?, NULL, NULL, ?)",
                ("legacy-user", "legacy-session", "legacy-task", "分析公司", "2026-01-01"),
            )
            await conn.execute(
                "INSERT INTO messages "
                "(id, session_id, task_id, role, content, speaker, speaker_name, created_at) "
                "VALUES (?, ?, ?, 'assistant', ?, ?, ?, ?)",
                (
                    "legacy-member", "legacy-session", "legacy-task",
                    "已核实事实与数据缺口", "research", "研究员", "2026-01-02",
                ),
            )
            await conn.execute(
                "INSERT INTO trace_log "
                "(id, session_id, task_id, agent_name, step, event_type, detail, created_at) "
                "VALUES (?, ?, ?, ?, NULL, 'error', ?, ?)",
                (
                    "legacy-error", "legacy-session", "legacy-task", "测试群",
                    json.dumps({"message": "群计划生成失败：主持人没有调用 propose_group_plan"},
                               ensure_ascii=False),
                    "2026-01-03",
                ),
            )
            await conn.commit()

        recovered = await storage.find_legacy_group_plan_research("legacy-session")

        self.assertIsNotNone(recovered)
        self.assertEqual(recovered["source_user_message_id"], "legacy-user")
        self.assertEqual(recovered["research_outputs"][0]["member"], "research")

    async def test_failed_plan_branch_does_not_stop_independent_task(self) -> None:
        storage = SqliteStorage()
        plan = normalize_group_plan({
            "overview": "并行分支",
            "steps": [
                {
                    "id": "a",
                    "title": "失败任务",
                    "assignee_agent_id": "research",
                    "instruction": "失败",
                    "depends_on": [],
                    "expected_output": "结果",
                    "acceptance": "检查",
                },
                {
                    "id": "b",
                    "title": "独立任务",
                    "assignee_agent_id": "audit",
                    "instruction": "成功",
                    "depends_on": [],
                    "expected_output": "结果",
                    "acceptance": "检查",
                },
                {
                    "id": "c",
                    "title": "下游任务",
                    "assignee_agent_id": "research",
                    "instruction": "依赖失败任务",
                    "depends_on": ["a"],
                    "expected_output": "结果",
                    "acceptance": "检查",
                },
            ],
        }, MEMBERS)
        saved = await storage.save_group_plan(
            "session-failed", "planning-run", plan, "data/plans/session-failed.md"
        )
        await storage.claim_group_plan_for_execution(saved["id"])
        engine = GroupEngine(
            task_id="execution-run",
            session_id="session-failed",
            group={"name": "测试群", "summarize": 0, "max_rounds": 3},
            host_provider=_FakeProvider(LLMResponse(content="")),
            members=MEMBERS,
            storage=storage,
            approved_plan_id=saved["id"],
        )

        async def fake_member_turn(
            _self, member, handoff, *, delegate_id, round_no, text_parts,
        ):
            if handoff.get("plan_step_id") == "a":
                yield {
                    "type": EventType.ERROR,
                    "message": "数据不足",
                    "speaker": member["id"],
                    "delegate_id": delegate_id,
                    "depth": 1,
                    "round": round_no,
                }
            else:
                text = "独立分支完成"
                text_parts.append(text)
                yield {"type": EventType.TEXT_DELTA, "content": text}
            yield {
                "type": EventType.MEMBER_TURN_END,
                "speaker": member["id"],
                "delegate_id": delegate_id,
                "depth": 1,
                "round": round_no,
                "error": handoff.get("plan_step_id") == "a",
            }

        with patch.object(GroupEngine, "_run_member_turn", fake_member_turn):
            [event async for event in engine.run([])]

        tasks = await storage.list_group_plan_tasks(saved["id"])
        states = {task["step_id"]: task["status"] for task in tasks}
        self.assertEqual(states["a"], "error")
        self.assertEqual(states["b"], "done")
        self.assertEqual(states["c"], "blocked")
        final = await storage.get_group_plan(saved["id"])
        self.assertEqual(final["status"], "failed")


class GroupHostReactLoopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db_path = db.DB_PATH
        db.DB_PATH = Path(self._tmp.name) / "agent.db"
        await db.init_db()

    async def asyncTearDown(self) -> None:
        db.DB_PATH = self._old_db_path
        self._tmp.cleanup()

    async def test_react_discussion_inspects_assigns_parallel_and_finishes(self) -> None:
        provider = _SequenceProvider([
            LLMResponse(
                content="",
                tool_calls=[ToolCall(
                    id="inspect-1",
                    name="inspect_member_capabilities",
                    input={"member": "research"},
                )],
            ),
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="assign-1",
                        name="assign_task",
                        input={
                            "member": "research",
                            "score": 0.9,
                            "title": "研究",
                            "instruction": "整理事实",
                        },
                    ),
                    ToolCall(
                        id="assign-2",
                        name="assign_task",
                        input={
                            "member": "audit",
                            "score": 0.8,
                            "title": "复核",
                            "instruction": "核对事实",
                        },
                    ),
                ],
            ),
            LLMResponse(
                content="",
                tool_calls=[ToolCall(
                    id="finish-1",
                    name="finish_discussion",
                    input={"reply": "综合结论"},
                )],
            ),
        ])
        storage = SqliteStorage()
        engine = GroupEngine(
            task_id="react-discussion",
            session_id="session-react-discussion",
            group={
                "name": "测试群",
                "host_loop_mode": "react",
                "host_max_steps": 4,
                "summarize": 1,
                "max_rounds": 2,
                "max_members_per_round": 2,
            },
            host_provider=provider,
            members=MEMBERS,
            storage=storage,
        )

        async def fake_member_turn(
            _self, member, handoff, *, delegate_id, round_no, text_parts,
        ):
            text = f"{member['id']} result"
            text_parts.append(text)
            yield {"type": EventType.TEXT_DELTA, "content": text}
            yield {
                "type": EventType.MEMBER_TURN_END,
                "speaker": member["id"],
                "delegate_id": delegate_id,
                "depth": 1,
                "round": round_no,
            }

        with patch.object(GroupEngine, "_run_member_turn", fake_member_turn):
            events = [event async for event in engine.run([
                {"role": "user", "content": "分析并复核"}
            ])]

        self.assertEqual(len(provider.calls), 3)
        self.assertEqual(provider.calls[0]["tools"][0]["name"], "inspect_member_capabilities")
        routes = [event for event in events if event["type"] == EventType.ROUTE]
        self.assertEqual(len(routes), 1)
        self.assertEqual({m["id"] for m in routes[0]["members"]}, {"research", "audit"})
        self.assertIn(
            "tool_result",
            json.dumps(provider.calls[1]["messages"], ensure_ascii=False),
        )
        self.assertIn(
            "result",
            json.dumps(provider.calls[2]["messages"], ensure_ascii=False),
        )
        host_messages = [
            event for event in events if event["type"] == EventType.HOST_MESSAGE
        ]
        self.assertEqual([event["content"] for event in host_messages], ["综合结论"])
        self.assertEqual(sum(event["type"] == EventType.DONE for event in events), 1)
        tasks = await storage.list_run_group_tasks("react-discussion")
        self.assertEqual(len(tasks), 2)
        self.assertEqual({task["status"] for task in tasks}, {"done"})

    async def test_simple_host_loop_remains_the_default(self) -> None:
        provider = _FakeProvider(LLMResponse(
            content="",
            tool_calls=[ToolCall(
                id="finish-simple",
                name="finish_discussion",
                input={"reply": "直接答复"},
            )],
        ))
        engine = GroupEngine(
            task_id="simple-discussion",
            session_id="session-simple-discussion",
            group={"name": "测试群", "summarize": 1, "max_rounds": 1},
            host_provider=provider,
            members=MEMBERS,
            storage=SqliteStorage(),
        )

        events = [event async for event in engine.run([
            {"role": "user", "content": "你好"}
        ])]

        self.assertEqual(engine.host_loop_mode, "simple")
        self.assertFalse(any(
            event["type"] == EventType.COORDINATOR_LLM for event in events
        ))
        self.assertEqual(
            [event["content"] for event in events if event["type"] == EventType.HOST_MESSAGE],
            ["直接答复"],
        )

    async def test_react_planning_uses_readonly_waves_then_submits_plan(self) -> None:
        provider = _SequenceProvider([
            LLMResponse(
                content="",
                tool_calls=[ToolCall(
                    id="research-1",
                    name="assign_task",
                    input={
                        "member": "research",
                        "score": 0.9,
                        "title": "调研",
                        "instruction": "检查资料和缺口",
                    },
                )],
            ),
            LLMResponse(
                content="",
                tool_calls=[ToolCall(
                    id="plan-1",
                    name="propose_group_plan",
                    input={
                        "overview": "完成研究",
                        "steps": [{
                            "id": "research",
                            "title": "研究",
                            "assignee_agent_id": "research",
                            "instruction": "整理事实",
                            "depends_on": [],
                            "expected_output": "简报",
                            "acceptance": "带来源",
                            "requirements": {},
                            "produces": [],
                        }],
                    },
                )],
            ),
        ])
        storage = SqliteStorage()
        engine = GroupEngine(
            task_id="react-planning",
            session_id="session-react-planning",
            group={
                "name": "测试群",
                "host_loop_mode": "react",
                "host_max_steps": 3,
                "max_rounds": 2,
            },
            host_provider=provider,
            members=MEMBERS,
            storage=storage,
            collaboration_mode="plan",
        )
        planning_flags: list[bool] = []

        async def fake_member_turn(
            _self, member, handoff, *, delegate_id, round_no, text_parts,
        ):
            planning_flags.append(bool(handoff.get("planning_mode")))
            text = "只读调研简报"
            text_parts.append(text)
            yield {"type": EventType.TEXT_DELTA, "content": text}
            yield {
                "type": EventType.MEMBER_TURN_END,
                "speaker": member["id"],
                "delegate_id": delegate_id,
                "depth": 1,
                "round": round_no,
            }

        with (
            patch.object(GroupEngine, "_run_member_turn", fake_member_turn),
            patch(
                "investment_agent.agent.group.group_runner.plan_file_path",
                return_value=Path(self._tmp.name) / "react-plan.md",
            ),
            patch(
                "investment_agent.agent.group.group_runner.plan_relpath",
                return_value="data/plans/react-plan.md",
            ),
        ):
            events = [event async for event in engine.run([
                {"role": "user", "content": "调研并制定计划"}
            ])]

        self.assertEqual(planning_flags, [True])
        plan_events = [
            event for event in events if event["type"] == EventType.PLAN_READY
        ]
        self.assertEqual(len(plan_events), 1)
        self.assertEqual(sum(event["type"] == EventType.DONE for event in events), 1)
        self.assertIn(
            "只读调研简报",
            json.dumps(provider.calls[1]["messages"], ensure_ascii=False),
        )
        latest = await storage.get_latest_group_plan("session-react-planning")
        self.assertEqual(latest["status"], "pending_approval")


if __name__ == "__main__":
    unittest.main()
