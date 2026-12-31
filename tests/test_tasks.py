"""Planner tests — deterministic decomposition, no model, no network."""

import asyncio

import pytest

from backend.tasks import (
    ACKS,
    Plan,
    Step,
    TaskRunner,
    extract_query,
    is_cancel,
    plan_task,
)


# ---------------------------------------------------------------------------
# The headline case
# ---------------------------------------------------------------------------


def test_the_request_from_the_brief():
    """\"can you search the web and see what's the best current ai\" -> one web step."""
    plan = plan_task("can you search the web and see what's the best current ai")
    assert plan is not None
    assert len(plan.steps) == 1
    assert plan.steps[0].kind == "web_search"
    assert plan.steps[0].params["query"] == "best current ai"


@pytest.mark.parametrize(
    "spoken, expected",
    [
        ("search the web for best ai and machine learning", "best ai and machine learning"),
        ("look up the weather online and tell me what to wear", "weather"),
        ("google the best ai models right now", "best ai models right now"),
        ("search online for python tutorials", "python tutorials"),
        ("search the web for online courses", "online courses"),
        ("check the internet for flights to new orleans", "flights to new orleans"),
    ],
)
def test_query_extraction(spoken, expected):
    assert extract_query(spoken) == expected


# ---------------------------------------------------------------------------
# Chaining
# ---------------------------------------------------------------------------


def test_action_then_search_is_two_steps():
    plan = plan_task("open firefox and then search the web for ai news")
    assert [s.kind for s in plan.steps] == ["action", "web_search"]
    assert plan.steps[0].params["command"].action == "open_app"
    assert plan.steps[1].params["query"] == "ai news"


def test_search_then_action():
    plan = plan_task("search the web for python tutorials then take a screenshot")
    assert [s.kind for s in plan.steps] == ["web_search", "action"]
    assert plan.steps[1].params["command"].action == "screenshot"


def test_two_instant_actions_chain_without_the_web():
    plan = plan_task("take a screenshot and open firefox")
    assert [s.kind for s in plan.steps] == ["action", "action"]


def test_and_inside_a_query_is_not_read_as_a_step():
    """"best ai and machine learning" is one search, not two commands."""
    plan = plan_task("search the web for best ai and machine learning")
    assert len(plan.steps) == 1
    assert plan.steps[0].params["query"] == "best ai and machine learning"


# ---------------------------------------------------------------------------
# Things that must NOT become tasks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "click",
        "what time is it",
        "move mouse to center",
        "tell me a joke",
        "explain recursion",
        "",
        "   ",
    ],
)
def test_single_commands_and_chat_are_not_tasks(text):
    assert plan_task(text) is None


# ---------------------------------------------------------------------------
# Cancellation words
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("word", ["stop", "Stop!", "cancel", "never mind", "abort"])
def test_cancel_words_are_recognised(word):
    assert is_cancel(word) is True


@pytest.mark.parametrize("word", ["stopwatch", "click", "cancellation policy"])
def test_non_cancel_words(word):
    assert is_cancel(word) is False


# ---------------------------------------------------------------------------
# Runner: ack -> steps -> report
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, title, snippet):
        self.title, self.snippet, self.url = title, snippet, "https://example.com/" + title

    def as_dict(self):
        return {"title": self.title, "url": self.url, "snippet": self.snippet}


def _run(coro):
    return asyncio.run(coro)


def test_runner_acks_then_reports(monkeypatch):
    from backend import tasks as taskmod

    monkeypatch.setattr(taskmod.webmod, "search", lambda q, limit=6: [_FakeResult("AI Weekly", "GPT-5 is the newest model.")])
    monkeypatch.setattr(
        taskmod.webmod, "answer",
        lambda q, results, ollama=None: {"text": "The best current AI is GPT-5.", "grounded": True, "source": "ollama"},
    )

    events = []

    async def emit(ev):
        events.append(ev)

    runner = TaskRunner(ollama=None, emit=emit, honorific="sir")
    plan = Plan(text="t", steps=[Step("web_search", "Search the web", {"query": "best ai", "question": "best ai"})])
    result = _run(runner.run(plan))

    phases = [e["phase"] for e in events]
    assert phases == ["ack", "step", "done"]
    assert events[0]["text"] in ACKS                 # "On it, sir."
    assert "sir" in events[0]["text"]
    assert "best ai" in events[1]["text"]            # narration names the query
    assert "GPT-5" in events[2]["text"]              # report carries the finding
    assert result["ok"] is True


def test_runner_reports_when_the_web_is_unreachable(monkeypatch):
    from backend import tasks as taskmod

    monkeypatch.setattr(taskmod.webmod, "search", lambda q, limit=6: [])

    events = []

    async def emit(ev):
        events.append(ev)

    runner = TaskRunner(ollama=None, emit=emit)
    plan = Plan(text="t", steps=[Step("web_search", "Search the web", {"query": "anything", "question": "anything"})])
    _run(runner.run(plan))

    assert events[-1]["phase"] == "done"
    assert "couldn't reach the web" in events[-1]["text"]


def test_runner_stops_when_cancelled(monkeypatch):
    from backend import tasks as taskmod

    calls = []
    monkeypatch.setattr(taskmod.webmod, "search", lambda q, limit=6: calls.append(q) or [])

    events = []
    runner = None

    async def emit(ev):
        events.append(ev)
        if ev["phase"] == "step":
            runner.cancel()  # user says "stop" during the first step

    runner = TaskRunner(ollama=None, emit=emit)
    plan = Plan(
        text="t",
        steps=[
            Step("web_search", "Search", {"query": "first", "question": "first"}),
            Step("web_search", "Search", {"query": "second", "question": "second"}),
        ],
    )
    result = _run(runner.run(plan))

    assert result["cancelled"] is True
    assert events[-1]["phase"] == "cancelled"
    assert calls == ["first"], "the second step must not run after cancel"


def test_cancel_is_a_noop_when_nothing_is_running():
    assert TaskRunner().cancel() is False


def test_runner_sends_actions_for_action_steps():
    events, actions = [], []

    async def emit(ev):
        events.append(ev)

    async def emit_action(payload):
        actions.append(payload)

    runner = TaskRunner(ollama=None, emit=emit, emit_action=emit_action)
    cmd = taskmod_parse = __import__("actions.parser", fromlist=["parse"]).parse("open firefox")
    plan = Plan(text="t", steps=[Step("action", "open firefox", {"command": cmd})])
    _run(runner.run(plan))

    assert actions and actions[0]["action"] == "open_app"
    assert [e["phase"] for e in events] == ["ack", "step", "done"]


def test_task_ids_are_unique_and_monotonic():
    runner = TaskRunner()
    ids = [runner.next_task_id() for _ in range(3)]
    assert ids == ["t1", "t2", "t3"]


def test_run_accepts_a_pre_reserved_task_id():
    events = []

    async def emit(ev):
        events.append(ev)

    runner = TaskRunner(emit=emit)
    tid = runner.next_task_id()
    plan = Plan(text="t", steps=[Step("action", "click", {"command": __import__("actions.parser", fromlist=["parse"]).parse("click")})])
    _run(runner.run(plan, task_id=tid))
    assert {e["task_id"] for e in events} == {tid}
