"""Offline tests: python -m pytest test_agent.py (no API key or microphone needed)."""
import json
import sys
import time
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest

import agent


def make_tools(tmp_path, answers=()):
    replies = iter(answers)
    approver = agent.Approver(tmp_path, ask=lambda _: next(replies))
    return agent.Tools(agent.Store(tmp_path / "t.db"), approver, tmp_path)


def use(name, args, id="t1"):
    return NS(type="tool_use", id=id, name=name, input=args)


def say(text):
    return NS(type="text", text=text)


class FakeClient:
    def __init__(self, *responses):
        self.responses, self.sent = list(responses), []
        self.messages = self

    def create(self, **kwargs):
        self.sent.append(kwargs)
        stop, content = self.responses.pop(0)
        return NS(stop_reason=stop, content=content)


posix = pytest.mark.skipif(agent.IS_WINDOWS, reason="uses bash")


@posix
def test_approved_command_runs_and_result_returns_to_model(tmp_path):
    client = FakeClient(("tool_use", [use("run_shell", {"command": "echo hi; exit 3"})]),
                        ("end_turn", [say("It failed.")]))
    a = agent.Agent(client, make_tools(tmp_path, ["y"]))
    assert a.handle("go") == "It failed."
    result = client.sent[1]["messages"][-1]["content"][0]
    assert result["tool_use_id"] == "t1" and result["is_error"]
    assert "exit code 3" in result["content"] and "hi" in result["content"]


@posix
@pytest.mark.parametrize("answer", ["", "n", "use staging instead"])
def test_anything_but_yes_does_not_run(tmp_path, answer):
    target = tmp_path / "made"
    out, failed = make_tools(tmp_path, [answer]).run("run_shell", {"command": f"touch {target}"})
    assert failed and not target.exists()
    if answer.startswith("use"):
        assert answer in out


@posix
def test_always_allow_matches_only_the_exact_command(tmp_path):
    tools = make_tools(tmp_path, ["a"])
    tools.run("run_shell", {"command": "echo one"})
    again = make_tools(tmp_path, [""])  # reloaded from disk
    assert not again.run("run_shell", {"command": "echo one"})[1]
    assert again.run("run_shell", {"command": "echo one; echo two"})[1]
    log = [json.loads(x)["decision"] for x in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert log == ["approved", "always-allowed", "declined"]


@posix
def test_timeout_kills_children(tmp_path):
    start = time.time()
    out, failed = agent.run_process(["bash", "-c", "sleep 30 & sleep 30"], timeout=1)
    assert failed and "stopped after 1" in out and time.time() - start < 5


def test_long_output_is_cut():
    out, _ = agent.run_process([sys.executable, "-c", "print('x' * 50000)"])
    assert len(out) < agent.MAX_OUTPUT + 200 and "characters cut" in out


def test_control_characters_are_shown():
    assert "\x1b" not in agent.visible("rm\x1b[2K") and "\r" not in agent.visible("a\rb")


def test_ansible_arguments(monkeypatch, tmp_path):
    args = ["web", "-m", "shell", "-a", "uptime; id"]
    monkeypatch.setattr(agent, "IS_WINDOWS", False)
    assert agent.ansible_argv("ansible", args) == ["ansible", *args]
    monkeypatch.setattr(agent, "IS_WINDOWS", True)
    assert agent.ansible_argv("ansible", args)[-1] == "ansible web -m shell -a 'uptime; id'"
    assert make_tools(tmp_path).run("run_ansible", {"program": "rm", "args": []})[1]


def test_ctrl_c_and_cut_off_replies_still_answer_every_call(tmp_path):
    a = agent.Agent(None, make_tools(tmp_path))

    def interrupt(*_):
        raise KeyboardInterrupt
    a.tools.run = interrupt
    calls = [use("x", {}, "1"), use("x", {}, "2")]
    for complete in (True, False):
        results = a.run_calls(calls, complete)
        assert [r["tool_use_id"] for r in results] == ["1", "2"]
        assert all(r["is_error"] for r in results)


def test_reminders_fire_once_and_repeats_move_on(tmp_path):
    store, now = agent.Store(tmp_path / "t.db"), datetime.now()
    past = agent.stamp(now - timedelta(days=2, minutes=1))
    store.add("reminder", "once", past)
    store.add("reminder", "daily", past, repeat="daily")
    assert {r["title"] for r in store.take_due(now)} == {"once", "daily"}
    assert store.take_due(now) == []
    left = store.list("reminder")
    assert len(left) == 1 and datetime.fromisoformat(left[0]["at"]) > now


def test_items_and_calendar_export(tmp_path):
    tools = make_tools(tmp_path)
    start = datetime.now() + timedelta(days=1)
    tools.run("add_event", {"title": "Review, " + "é" * 80, "start": start.isoformat(),
                            "remind_minutes_before": 10})
    tools.run("add_todo", {"title": "Patch servers"})
    assert len(tools.store.list("reminder")) == 1
    assert not tools.run("export_calendar", {})[1]
    data = (tmp_path / "calendar.ics").read_bytes()
    assert b"Review\\," in data and b"\r\r\n" not in data
    assert all(len(line) <= 75 for line in data.split(b"\r\n"))
    assert tools.run("add_reminder", {"title": "x", "at": "2001-01-01T00:00"})[1]
    assert tools.run("update_item", {"id": 999, "status": "done"})[1]


def test_write_file_needs_approval(tmp_path):
    path = tmp_path / "site.yml"
    tools = make_tools(tmp_path, ["", "y"])
    call = ("write_file", {"path": str(path), "content": "- hosts: all\n"})
    assert tools.run(*call)[1] and not path.exists()
    assert not tools.run(*call)[1] and path.read_text() == "- hosts: all\n"


# ---------------------------------------------------------------- saved tasks

def save(tools, steps, variables=None, name="demo"):
    out, failed = tools.run("save_task", {"name": name, "steps": steps, "variables": variables})
    assert not failed, out


@posix
def test_task_runs_with_values_and_defaults(tmp_path):
    tools = make_tools(tmp_path, ["y", "y"])
    save(tools, [{"action": "shell", "command": 'echo "{{host}}:{{port}}"'}],
         {"host": {}, "port": {"default": "22"}})
    out, failed = tools.run("run_task", {"name": "Demo", "variables": {"host": "web01"}})
    assert not failed and "web01:22" in out


@posix
def test_values_are_never_run_as_code(tmp_path):
    tools, target = make_tools(tmp_path, ["y", "y"]), tmp_path / "pwned"
    save(tools, [{"action": "shell", "command": 'echo "{{x}}"; echo {{x}}'}], {"x": {}})
    value = f'"; touch {target}; $(touch {target}) `touch {target}`'
    out, failed = tools.run("run_task", {"name": "demo", "variables": {"x": value}})
    assert not failed and value in out and not target.exists()


@pytest.mark.skipif(not agent.POWERSHELL, reason="needs PowerShell")
def test_powershell_task(tmp_path):
    tools = make_tools(tmp_path, ["y", "y"])
    save(tools, [{"action": "powershell",
                  "command": 'Write-Output "a {{x}} b"; $v = {{x}}; Write-Output $v.Length'}], {"x": {}})
    value = "it's \"q\" $(1+1); exit 9"
    out, failed = tools.run("run_task", {"name": "demo", "variables": {"x": value}})
    assert not failed and f"a {value} b" in out and str(len(value)) in out


@posix
def test_task_stops_at_a_failure_unless_told_to_continue(tmp_path):
    tools = make_tools(tmp_path, ["y"] * 4)
    steps = [{"action": "shell", "command": "exit 1"}, {"action": "shell", "command": "echo second"}]
    save(tools, steps)
    out, failed = tools.run("run_task", {"name": "demo"})
    assert failed and "did not run" in out and "second" not in out
    steps[0]["continue_on_error"] = True
    save(tools, steps)
    out, failed = tools.run("run_task", {"name": "demo"})
    assert failed and "second" in out


@pytest.mark.parametrize("given, message", [
    ({}, "Missing"), ({"env": "live"}, "must be one of"), ({"env": "dev", "z": "1"}, "no variable")])
def test_bad_values_are_refused_before_approval(tmp_path, given, message):
    tools = make_tools(tmp_path, ["y"])
    save(tools, [{"action": "open", "target": "{{env}}"}], {"env": {"choices": ["dev", "prod"]}})
    out, failed = tools.run("run_task", {"name": "demo", "variables": given})
    assert failed and message in out


def test_ansible_values():
    args = ["{{host}}", "-e", "v={{host}} {{ansible_user}}"]
    assert agent.T.fill_args(args, {"host": "web"}) == ["web", "-e", "v=web {{ansible_user}}"]
    with pytest.raises(agent.T.TaskError):
        agent.T.fill_args(args, {"host": "--become"})


def test_bad_tasks_are_refused(tmp_path):
    tools = make_tools(tmp_path)
    for steps in ([], [{"action": "nope"}], [{"action": "shell"}],
                  [{"action": "shell", "command": "echo {{typo}}"}],
                  [{"action": "ansible", "program": "rm", "args": []}]):
        assert tools.run("save_task", {"name": "x", "steps": steps})[1]
    with pytest.raises(agent.T.TaskError):
        tools.tasks.load("../../etc/passwd")


@posix
def test_agent_step_sees_earlier_output(tmp_path):
    tools = make_tools(tmp_path, ["y", "y"])
    save(tools, [{"action": "shell", "command": "echo disk 91%"},
                 {"action": "agent", "instruction": "Summarise for {{who}}"}], {"who": {}})
    tools.client = FakeClient(("end_turn", [say("Disk is nearly full.")]))
    out, failed = tools.run("run_task", {"name": "demo", "variables": {"who": "Ops"}})
    sent = tools.client.sent[0]
    assert not failed and "nearly full" in out
    assert "for Ops" in sent["messages"][0]["content"] and "91%" in sent["messages"][0]["content"]
    assert "run_task" not in [t["name"] for t in sent["tools"]]


@posix
def test_wizard_then_run_command(tmp_path, capfd):
    tools = make_tools(tmp_path, ["y", "y"])
    answers = iter(["Say Hello", "Greets", "who", "", "", "", "shell", 'echo "hi {{who}}"', ""])
    agent.slash_command(tools, "/new", ask=lambda _: next(answers))
    agent.slash_command(tools, "/run say-hello", ask=lambda _: "Asha Rao")
    assert "hi Asha Rao" in capfd.readouterr().out


def test_variables_in_a_prompt():
    asked, remembered = [], {}

    def ask_with(*answers):
        replies = iter(answers)
        return lambda q: (asked.append(q), next(replies))[1]
    text = "Restart {{service=nginx}} on {{host}}, then ping {{ host }}"
    assert agent.T.fill_prompt(text, remembered, ask_with("", "web01")) == \
        "Restart nginx on web01, then ping web01"
    assert len(asked) == 2
    assert agent.T.fill_prompt("Ping {{host}}", remembered, ask_with("")) == "Ping web01"
    assert agent.T.fill_prompt("Make a task for {{env}}", {}, ask_with("")) == "Make a task for {{env}}"
    assert agent.T.fill_prompt("No variables", {}, ask_with()) == "No variables"
