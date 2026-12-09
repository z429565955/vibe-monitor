from __future__ import annotations

import json
import unittest
from pathlib import Path

from vibe_monitor.integrations import normalize_hook
from vibe_monitor.model import Confidence, EventType, MonitorState
from vibe_monitor.state import StateEngine


class DispatcherTests(unittest.TestCase):
    def test_alias_and_unknown_event(self) -> None:
        events = normalize_hook(
            "claude-code",
            {"hook_event_name": "SomethingNew", "session_id": "s1"},
        )
        self.assertEqual([], events)

    def test_unknown_provider_is_visible(self) -> None:
        with self.assertRaises(ValueError):
            normalize_hook("typo", {})

    def test_retired_providers_and_aliases_are_rejected(self) -> None:
        for provider in ("cascade", "devin-cloud", "devin_cloud",
                         "acp", "agent-client-protocol", "agent_client_protocol"):
            with self.subTest(provider=provider), self.assertRaisesRegex(
                ValueError, "unsupported provider"
            ):
                normalize_hook(provider, {"hook_event_name": "Stop"})

    def test_missing_identifiers_do_not_crash(self) -> None:
        event = normalize_hook("codex", {"hook_event_name": "UserPromptSubmit"})[0]
        self.assertTrue(event.session_id)
        self.assertTrue(event.metadata["session_id_inferred"])


class CodexTests(unittest.TestCase):
    def test_native_question_attention_and_answer_lifecycle(self) -> None:
        engine = StateEngine()
        base = {
            "session_id": "question-session", "turn_id": "question-turn",
            "tool_name": "request_user_input", "tool_use_id": "question-call",
            "tool_input": {"questions": [{"question": "private-question"}]},
        }
        attention = normalize_hook("codex", dict(base, hook_event_name="PreToolUse"))[0]
        self.assertEqual(EventType.USER_ACTION_REQUIRED, attention.event_type)
        self.assertEqual("question-call", attention.request_id)
        self.assertNotIn("private-question", repr(attention))
        engine.apply(attention)
        self.assertEqual(MonitorState.NEEDS_ACTION, engine.aggregate_state())
        answered = normalize_hook("codex", dict(base, hook_event_name="PostToolUse",
            tool_response='{"answers":{"q":{"answers":["private-answer"]}}}'))[0]
        self.assertNotIn("private-answer", repr(answered))
        engine.apply(answered)
        self.assertEqual(MonitorState.WORKING, engine.aggregate_state())

    def test_async_question_acknowledgement_is_attention_not_an_answer(self) -> None:
        for response in ({"accepted": True}, '{"accepted":true}'):
            with self.subTest(response=response):
                event = normalize_hook("codex", {
                    "hook_event_name": "PostToolUse", "session_id": "async-session",
                    "tool_name": "request_user_input_async", "tool_use_id": "async-call",
                    "tool_input": {"questions": [{"title": "private-title"}]},
                    "tool_response": response,
                })[0]
                self.assertEqual(EventType.USER_ACTION_REQUIRED, event.event_type)
                self.assertEqual("async-call", event.request_id)
                self.assertNotIn("private-title", repr(event))
        for response in ({"accepted": False}, "not available", None):
            event = normalize_hook("codex", {
                "hook_event_name": "PostToolUse", "session_id": "async-session",
                "tool_name": "request_user_input_async", "tool_response": response,
            })[0]
            self.assertEqual(EventType.RUN_STARTED, event.event_type)

    def test_cancelled_native_question_clears_attention(self) -> None:
        for event_name in ("Interrupt", "SessionEnd"):
            with self.subTest(event=event_name):
                engine = StateEngine()
                for payload in (
                    {"hook_event_name": "PreToolUse", "session_id": "session",
                     "tool_name": "request_user_input"},
                    {"hook_event_name": event_name, "session_id": "session"},
                ):
                    engine.apply(normalize_hook("codex", payload)[0])
                self.assertEqual(MonitorState.IDLE, engine.aggregate_state())

    def test_stable_hook_lifecycle(self) -> None:
        started = normalize_hook(
            "codex",
            {"hook_event_name": "UserPromptSubmit", "session_id": "c1", "turn_id": "t1"},
        )[0]
        self.assertEqual(EventType.RUN_STARTED, started.event_type)

        action = normalize_hook(
            "codex",
            {
                "hook_event_name": "PermissionRequest",
                "session_id": "c1",
                "turn_id": "t1",
                "tool_name": "Bash",
                "tool_input": {"command": "npm test", "description": "Run tests"},
            },
        )[0]
        self.assertEqual(EventType.USER_ACTION_REQUIRED, action.event_type)
        self.assertIsNotNone(action.request_id)

        completed = normalize_hook(
            "codex",
            {
                "hook_event_name": "Stop",
                "session_id": "c1",
                "turn_id": "t1",
                "last_assistant_message": "Done",
            },
        )[0]
        self.assertEqual(EventType.RUN_COMPLETED, completed.event_type)

    def test_nonzero_tool_result_is_not_run_failure(self) -> None:
        event = normalize_hook(
            "codex",
            {
                "hook_event_name": "PostToolUse",
                "session_id": "c1",
                "tool_response": {"exit_code": 1, "error": "tests failed"},
            },
        )[0]
        self.assertEqual(EventType.RUN_STARTED, event.event_type)

    def test_completion_keeps_full_summary_while_attention_remains_bounded(self) -> None:
        summary = "完整结论" * 126
        completed = normalize_hook(
            "codex",
            {
                "hook_event_name": "Stop",
                "session_id": "c1",
                "last_assistant_message": summary,
            },
        )[0]
        attention = normalize_hook(
            "codex",
            {
                "hook_event_name": "PermissionRequest",
                "session_id": "c1",
                "title": "a" * 600,
            },
        )[0]

        self.assertEqual(summary, completed.summary)
        self.assertEqual(500, len(attention.summary or ""))
        self.assertTrue((attention.summary or "").endswith("…"))

    def test_post_tool_event_can_clear_same_turn_action_state(self) -> None:
        engine = StateEngine()
        for payload in (
            {"hook_event_name": "UserPromptSubmit", "session_id": "c1", "turn_id": "t1"},
            {
                "hook_event_name": "PermissionRequest",
                "session_id": "c1",
                "turn_id": "t1",
                "tool_name": "Bash",
                "tool_input": {"command": "npm test"},
            },
            {
                "hook_event_name": "PostToolUse",
                "session_id": "c1",
                "turn_id": "t1",
                "tool_use_id": "tool-1",
                "tool_name": "Bash",
                "tool_response": {"exit_code": 0},
            },
        ):
            for event in normalize_hook("codex", payload):
                engine.apply(event)
        self.assertEqual(MonitorState.WORKING, engine.aggregate_state())

    def test_app_server_failed_turn_is_run_failure(self) -> None:
        event = normalize_hook(
            "codex",
            {
                "method": "turn/completed",
                "threadId": "c1",
                "params": {
                    "turn": {
                        "id": "t1",
                        "status": "failed",
                        "error": {"message": "connection failed"},
                    }
                },
            },
        )[0]
        self.assertEqual(EventType.RUN_FAILED, event.event_type)
        self.assertEqual("connection failed", event.summary)


class ClaudeTests(unittest.TestCase):
    def test_interactive_tools_require_action_without_retaining_contents(self) -> None:
        for tool_name, expected_summary in (
            ("AskUserQuestion", "Claude needs your answer"),
            ("ExitPlanMode", "Claude needs plan approval"),
        ):
            with self.subTest(tool_name=tool_name):
                event = normalize_hook(
                    "claude",
                    {
                        "hook_event_name": "PreToolUse",
                        "session_id": "a1",
                        "tool_use_id": f"tool-{tool_name}",
                        "tool_name": tool_name,
                        "tool_input": {
                            "questions": [{"question": "private question"}],
                            "plan": "private plan",
                        },
                    },
                )[0]

                self.assertEqual(EventType.USER_ACTION_REQUIRED, event.event_type)
                self.assertEqual(expected_summary, event.summary)
                self.assertEqual(f"tool-{tool_name}", event.request_id)
                self.assertTrue(event.metadata["interactive_tool"])
                self.assertNotIn("tool_input", event.metadata)

        ordinary = normalize_hook(
            "claude",
            {
                "hook_event_name": "PreToolUse",
                "session_id": "a1",
                "tool_name": "Bash",
            },
        )[0]
        self.assertEqual(EventType.RUN_STARTED, ordinary.event_type)

    def test_permission_stop_and_stop_failure(self) -> None:
        permission = normalize_hook(
            "claude",
            {
                "hook_event_name": "PermissionRequest",
                "session_id": "a1",
                "tool_name": "Bash",
                "tool_input": {"command": "git push"},
            },
        )[0]
        self.assertEqual(EventType.USER_ACTION_REQUIRED, permission.event_type)

        completed = normalize_hook(
            "claude",
            {"hook_event_name": "Stop", "session_id": "a1",
             "background_tasks": [], "session_crons": []},
        )[0]
        self.assertEqual(EventType.RUN_COMPLETED, completed.event_type)

        failed = normalize_hook(
            "claude",
            {
                "hook_event_name": "StopFailure",
                "session_id": "a1",
                "error": "rate_limit",
                "error_details": "429 Too Many Requests",
            },
        )[0]
        self.assertEqual(EventType.RUN_FAILED, failed.event_type)
        self.assertEqual("429 Too Many Requests", failed.summary)

    def test_tool_failure_remains_working(self) -> None:
        event = normalize_hook(
            "claude",
            {
                "hook_event_name": "PostToolUseFailure",
                "session_id": "a1",
                "error": "command failed",
            },
        )[0]
        self.assertEqual(EventType.RUN_STARTED, event.event_type)

    def test_background_completion_is_marked_ambiguous(self) -> None:
        event = normalize_hook(
            "claude",
            {
                "hook_event_name": "Notification",
                "session_id": "a1",
                "notification_type": "agent_completed",
                "message": "Background agent finished",
            },
        )[0]
        self.assertEqual(EventType.RUN_COMPLETED, event.event_type)
        self.assertEqual(Confidence.MEDIUM, event.confidence)
        self.assertTrue(event.metadata["ambiguous_background_completion"])

    def test_background_agent_needs_input_is_a_stable_action_signal(self) -> None:
        payload = {
            "hook_event_name": "Notification",
            "session_id": "a1",
            "notification_type": "agent_needs_input",
            "title": "Background agent needs input",
            "message": "Choose an implementation",
        }
        first = normalize_hook("claude", payload)[0]
        repeated = normalize_hook("claude", payload)[0]

        self.assertEqual(EventType.USER_ACTION_REQUIRED, first.event_type)
        self.assertEqual("Choose an implementation", first.summary)
        self.assertTrue(first.metadata["background_agent_attention"])
        self.assertEqual(first.request_id, repeated.request_id)

        engine = StateEngine()
        self.assertTrue(engine.apply(first).accepted)
        self.assertFalse(engine.apply(repeated).accepted)

    def test_elicitation_result_resumes_work(self) -> None:
        engine = StateEngine()
        requested = normalize_hook(
            "claude",
            {
                "hook_event_name": "Elicitation",
                "session_id": "a1",
                "elicitation_id": "elicit-1",
                "mcp_server_name": "build-server",
                "message": "Choose a target",
                "occurred_at": "2026-07-18T01:00:00+00:00",
            },
        )[0]
        resumed = normalize_hook(
            "claude",
            {
                "hook_event_name": "ElicitationResult",
                "session_id": "a1",
                "elicitation_id": "elicit-1",
                "mcp_server_name": "build-server",
                "action": "accept",
                "content": {"target": "ubuntu"},
                "occurred_at": "2026-07-18T01:01:00+00:00",
            },
        )[0]

        self.assertEqual("elicit-1", requested.request_id)
        self.assertEqual(EventType.USER_ACTION_REQUIRED, requested.event_type)
        self.assertEqual(EventType.RUN_STARTED, resumed.event_type)
        self.assertEqual("accept", resumed.metadata["elicitation_action"])
        engine.apply(requested)
        self.assertEqual(MonitorState.NEEDS_ACTION, engine.aggregate_state())
        engine.apply(resumed)
        self.assertEqual(MonitorState.WORKING, engine.aggregate_state())

    def test_claude_example_registers_only_nonduplicate_notification(self) -> None:
        source = (
            Path(__file__).resolve().parents[1]
            / "examples"
            / "hooks"
            / "claude-settings.json"
        )
        settings = json.loads(source.read_text(encoding="utf-8"))
        hooks = settings["hooks"]

        self.assertIn("ElicitationResult", hooks)
        self.assertEqual(
            "AskUserQuestion|ExitPlanMode",
            hooks["PreToolUse"][0]["matcher"],
        )
        self.assertEqual(5, hooks["PreToolUse"][0]["hooks"][0]["timeout"])
        self.assertEqual(
            ["agent_needs_input"],
            [group.get("matcher") for group in hooks["Notification"]],
        )


class CursorTests(unittest.TestCase):
    def test_prompt_tools_and_response_use_cursor_conversation_identity(self) -> None:
        started = normalize_hook(
            "cursor-ide",
            {
                "hook_event_name": "beforeSubmitPrompt",
                "conversation_id": "cursor-conversation",
                "generation_id": "cursor-generation",
                "workspace_roots": ["/home/user/private/project"],
                "prompt": "private prompt that must not be retained",
            },
        )[0]
        working = normalize_hook(
            "cursor",
            {
                "hook_event_name": "postToolUseFailure",
                "conversation_id": "cursor-conversation",
                "generation_id": "cursor-generation",
                "cwd": "/home/user/private/project",
                "tool_name": "Shell",
                "tool_input": {"command": "private command"},
                "error_message": "private output",
            },
        )[0]
        summary = "完整的 Cursor 最终结论" * 80
        completed = normalize_hook(
            "cursor",
            {
                "hook_event_name": "afterAgentResponse",
                "conversation_id": "cursor-conversation",
                "generation_id": "cursor-generation",
                "workspace_roots": ["/home/user/private/project"],
                "text": summary,
            },
        )[0]

        self.assertEqual(EventType.RUN_STARTED, started.event_type)
        self.assertEqual("cursor-conversation", started.session_id)
        self.assertEqual("cursor-generation", started.turn_id)
        self.assertEqual("/home/user/private/project", started.project)
        self.assertNotIn("private prompt", repr(started))
        self.assertEqual(EventType.RUN_STARTED, working.event_type)
        self.assertTrue(working.metadata["recoverable_tool_event"])
        self.assertNotIn("private command", repr(working))
        self.assertNotIn("private output", repr(working))
        self.assertEqual(EventType.RUN_COMPLETED, completed.event_type)
        self.assertEqual(summary, completed.summary)

    def test_stop_preserves_final_response_and_maps_structured_failures(self) -> None:
        self.assertEqual(
            [],
            normalize_hook(
                "cursor",
                {
                    "hook_event_name": "stop",
                    "conversation_id": "cursor-conversation",
                    "status": "completed",
                },
            ),
        )
        failed = normalize_hook(
            "cursor",
            {
                "hook_event_name": "stop",
                "conversation_id": "cursor-conversation",
                "status": "error",
            },
        )[0]
        aborted = normalize_hook(
            "cursor",
            {
                "hook_event_name": "stop",
                "conversation_id": "cursor-conversation",
                "status": "aborted",
            },
        )[0]

        self.assertEqual(EventType.RUN_FAILED, failed.event_type)
        self.assertEqual(EventType.SESSION_IDLE, aborted.event_type)

    def test_session_error_is_red_but_normal_close_is_idle(self) -> None:
        failed = normalize_hook(
            "cursor",
            {
                "hook_event_name": "sessionEnd",
                "session_id": "cursor-session",
                "reason": "error",
                "error_message": "backend unavailable",
            },
        )[0]
        closed = normalize_hook(
            "cursor",
            {
                "hook_event_name": "sessionEnd",
                "session_id": "cursor-session",
                "reason": "window_close",
            },
        )[0]

        self.assertEqual(EventType.RUN_FAILED, failed.event_type)
        self.assertEqual("backend unavailable", failed.summary)
        self.assertEqual(EventType.SESSION_IDLE, closed.event_type)


class HermesTests(unittest.TestCase):
    def test_empty_doctor_probe_does_not_create_a_session(self) -> None:
        self.assertEqual(
            [],
            normalize_hook(
                "hermes",
                {
                    "hook_event_name": "post_approval_response",
                    "cwd": "/home/user/project",
                    "extra": {},
                },
            ),
        )

    def test_turn_and_approval_lifecycle_share_observer_turn_identity(self) -> None:
        engine = StateEngine()
        payloads = (
            {
                "hook_event_name": "pre_llm_call",
                "session_id": "hermes-session",
                "cwd": "/home/user/project",
                "extra": {
                    "turn_id": "hermes-turn-1",
                    "user_message": "private prompt",
                },
            },
            {
                "hook_event_name": "pre_approval_request",
                "session_id": "",
                "cwd": "/home/user/project",
                "extra": {
                    "session_key": "gateway:unrelated-key",
                    "turn_id": "hermes-turn-1",
                    "tool_call_id": "tool-1",
                    "command": "private command",
                },
            },
            {
                "hook_event_name": "post_approval_response",
                "session_id": "",
                "cwd": "/home/user/project",
                "extra": {
                    "session_key": "gateway:unrelated-key",
                    "turn_id": "hermes-turn-1",
                    "tool_call_id": "tool-1",
                    "choice": "once",
                },
            },
            {
                "hook_event_name": "post_llm_call",
                "session_id": "hermes-session",
                "cwd": "/home/user/project",
                "extra": {
                    "turn_id": "hermes-turn-1",
                    "assistant_response": "private response",
                },
            },
        )

        events = [normalize_hook("hermes", payload)[0] for payload in payloads]
        self.assertEqual(
            [
                EventType.RUN_STARTED,
                EventType.USER_ACTION_REQUIRED,
                EventType.RUN_STARTED,
                EventType.RUN_COMPLETED,
            ],
            [event.event_type for event in events],
        )
        self.assertEqual({"hermes-turn-1"}, {event.session_id for event in events})
        self.assertNotIn("private prompt", repr(events))
        self.assertNotIn("private command", repr(events))
        self.assertEqual("private response", events[-1].summary)
        self.assertNotIn("private response", repr(events[:-1]))
        self.assertNotIn("private response", repr(events[-1].metadata))

        expected_states = (
            MonitorState.WORKING,
            MonitorState.NEEDS_ACTION,
            MonitorState.WORKING,
            MonitorState.IDLE,
        )
        for event, expected in zip(events, expected_states):
            engine.apply(event)
            self.assertEqual(expected, engine.aggregate_state())

    def test_incomplete_session_end_is_failure_but_completed_end_is_duplicate(self) -> None:
        incomplete = normalize_hook(
            "hermes",
            {
                "hook_event_name": "on_session_end",
                "session_id": "hermes-session",
                "extra": {
                    "turn_id": "hermes-turn-2",
                    "completed": False,
                    "interrupted": False,
                },
            },
        )[0]
        completed = normalize_hook(
            "hermes",
            {
                "hook_event_name": "on_session_end",
                "session_id": "hermes-session",
                "extra": {"turn_id": "hermes-turn-3", "completed": True},
            },
        )

        self.assertEqual(EventType.RUN_FAILED, incomplete.event_type)
        self.assertEqual([], completed)

    def test_completion_retains_full_final_text_without_prompt_or_history(self) -> None:
        summary = "本轮结果：全部检查通过。\n" * 100
        event = normalize_hook("hermes", {
            "hook_event_name": "post_llm_call",
            "session_id": "session",
            "cwd": "/tmp/project",
            "extra": {
                "turn_id": "turn",
                "assistant_response": summary,
                "user_message": "private-prompt",
                "conversation_history": [{"content": "private-history"}],
                "command": "private-command",
            },
        })[0]
        self.assertEqual(summary.strip(), event.summary)
        self.assertEqual("turn", event.session_id)
        self.assertEqual("/tmp/project", event.project)
        serialized = json.dumps(event.to_dict())
        for private in ("private-prompt", "private-history", "private-command"):
            self.assertNotIn(private, serialized)

    def test_absent_or_invalid_final_text_warns_without_guessing_a_summary(self) -> None:
        for value in (None, "", " \n ", {"content": "private-body"}, ["private-body"], 42):
            with self.subTest(value=value), self.assertLogs(
                "vibe_monitor.integrations.hermes", level="WARNING"
            ) as logs:
                event = normalize_hook("hermes", {
                    "hook_event_name": "post_llm_call", "session_id": "session",
                    "extra": {
                        "assistant_response": value,
                        "conversation_history": [{"content": "private-history"}],
                    },
                })[0]
                self.assertEqual("Hermes turn completed", event.summary)
                self.assertNotIn("private", repr(logs.output))
                self.assertNotIn("private", repr(event))


if __name__ == "__main__":
    unittest.main()
