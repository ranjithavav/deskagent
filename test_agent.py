"""Offline tests: python -m pytest test_agent.py"""
import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import agent
from agent import T
from when import parse_when

posix = pytest.mark.skipif(agent.IS_WINDOWS, reason="uses bash")
NOW = datetime(2026, 12, 27, 15, 0)  # a Sunday


def make(tmp_path, *answers):
    replies = iter(answers)
    return agent.DeskAgent(tmp_path, tmp_path / "tasks", ask=lambda _: next(replies))


def save(a, steps, name="demo", **extra):
    a.tasks.save(T.validate({"name": name, "steps": steps, **extra}))


def shell(command, **extra):
    return {"action": "shell", "command": command, **extra}


@posix
@pytest.mark.parametrize("line", [
    "restart nginx on web01", "Restart Nginx on Web 01.", "  RESTART nginx, on web-01!",
    "demo service=nginx host=web01", "/run demo host=web01 service=nginx"])
def test_phrases_and_names(tmp_path, capfd, line):
    a = make(tmp_path, "y")
    save(a, [shell('echo "<{{service}}|{{host}}|{{port}}>"')],
         phrases=["restart {{service}} on {{host}}"],
         variables={"service": {"choices": ["nginx"]}, "host": {"choices": ["web01", "web02"]}, "port": "22"})
    assert a.handle(line) == ("demo finished.", True)
    assert "<nginx|web01|22>" in capfd.readouterr().out


def test_unknown_input_runs_nothing(tmp_path):
    a = make(tmp_path)  # any question would fail the test
    save(a, [shell("exit 1")], phrases=["restart {{s}} on {{h}}"],
         variables={"s": {"choices": ["nginx"]}, "h": {}})
    for line in ("restart mysql on web01", "please restart nginx on web01", "restart nginx", "hello"):
        message, ok = a.handle(line)
        assert not ok and "No task matches" in message


def test_most_specific_phrase_wins():
    def t(name, phrase):
        return T.validate({"name": name, "phrases": [phrase], "variables": {"x": {}},
                           "steps": [shell("true")]})
    found = [t("a", "show {{x}}"), t("b", "show disk {{x}}")]
    assert T.match(found, "show disk C")[0]["name"] == "b"
    assert T.match(found, "show C:\\Temp")[1] == {"x": "C:\\Temp"}


@posix
def test_missing_values_are_asked_for(tmp_path, capfd):
    a = make(tmp_path, "web 9", "y")
    save(a, [shell('echo "[{{host}}]"')], phrases=["check it"], variables={"host": {}})
    assert a.handle("check it")[1]
    assert "[web 9]" in capfd.readouterr().out


@posix
def test_values_are_never_run_as_code(tmp_path, capfd):
    a, target = make(tmp_path, "y"), tmp_path / "pwned"
    save(a, [shell('echo "{{x}}"; echo {{x}}')], phrases=["say {{x}}"], variables={"x": {}})
    value = f"$(touch {target}) `touch {target}`; touch {target}"
    assert a.handle(f"say {value}")[1]
    assert value in capfd.readouterr().out and not target.exists()


@pytest.mark.skipif(not agent.POWERSHELL, reason="needs PowerShell")
def test_powershell_values(tmp_path, capfd):
    a = make(tmp_path, "y")
    save(a, [{"action": "powershell", "command": 'Write-Output "a {{x}} b"; $v = {{x}}; Write-Output $v.Length'}],
         phrases=["say {{x}}"], variables={"x": {}})
    value = "it's $(1+1); exit 9"
    assert a.handle(f"say {value}")[1]
    out = capfd.readouterr().out
    assert f"a {value} b" in out and str(len(value)) in out


@posix
@pytest.mark.parametrize("answer, runs", [("", False), ("n", False), ("y", True), ("a", True)])
def test_approval(tmp_path, answer, runs):
    a, target = make(tmp_path, answer), tmp_path / "made"
    save(a, [shell(f"touch {target}")])
    assert a.handle("demo")[1] is runs and target.exists() is runs


@posix
def test_always_covers_only_the_same_values(tmp_path):
    a = make(tmp_path, "a")
    save(a, [shell("true")], phrases=["go {{x}}"], variables={"x": {}})
    assert a.handle("go 1")[1]
    b = make(tmp_path, "")
    assert b.handle("go 1")[1] and not b.handle("go 2")[1]
    log = [json.loads(x)["decision"] for x in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert log == ["approved", "always-allowed", "declined"]


@posix
def test_confirm_false_does_not_ask(tmp_path):
    a = make(tmp_path)
    save(a, [shell("true")], confirm=False)
    assert a.handle("demo")[1]


@posix
def test_stops_at_failure_unless_told_to_continue(tmp_path, capfd):
    a = make(tmp_path, "y", "y")
    save(a, [shell("exit 3"), shell("echo sec''ond")])
    assert a.handle("demo") == ("demo failed at step 1.", False)
    assert "\nsecond" not in capfd.readouterr().out
    save(a, [shell("exit 3", continue_on_error=True), shell("echo sec''ond")])
    assert not a.handle("demo")[1]
    assert "\nsecond" in capfd.readouterr().out


@posix
def test_timeout_kills_children():
    start = time.time()
    assert not agent.run_process(["bash", "-c", "sleep 31.7 & sleep 31.7"], timeout=1)
    assert time.time() - start < 5
    import psutil
    assert not [p for p in psutil.process_iter(["cmdline"]) if "31.7" in (p.info["cmdline"] or [])]


def test_ansible_arguments(monkeypatch):
    args = ["{{host}}", "-e", "v={{host}} {{ansible_user}}"]
    assert T.fill_args(args, {"host": "web"}) == ["web", "-e", "v=web {{ansible_user}}"]
    with pytest.raises(T.TaskError):
        T.fill_args(args, {"host": "--become"})
    monkeypatch.setattr(agent, "IS_WINDOWS", True)
    assert agent.ansible_argv("ansible", ["-a", "a; b"])[-1] == "ansible -a 'a; b'"


@pytest.mark.parametrize("bad", [
    {"steps": []}, {"steps": [{"action": "nope"}]}, {"steps": [{"action": "shell"}]},
    {"steps": [shell("echo {{typo}}")]}, {"steps": [shell("x")], "phrases": ["go {{typo}}"]},
    {"steps": [shell("x")], "phrases": ["{{x}}"], "variables": {"x": {}}},
    {"steps": [{"action": "ansible", "program": "rm", "args": []}]},
    {"steps": [shell("x")], "confirm": "no"}])
def test_bad_tasks_are_refused(bad):
    with pytest.raises(T.TaskError):
        T.validate({"name": "x", **bad})


def test_a_broken_file_does_not_block_the_others(tmp_path):
    a = make(tmp_path)
    save(a, [shell("true")])
    (a.tasks.folder / "broken.yml").write_text("steps: [")
    found, errors = a.tasks.all()
    assert len(found) == 1 and "broken.yml" in errors[0]


@posix
def test_wizard(tmp_path, capfd):
    a = make(tmp_path, "Say Hello", "Greets", "greet {{who}}", "", "", "", "", "shell",
             'echo "hi {{who}}"', "", "y", "y")
    assert a.handle("new task")[1]
    assert a.handle("greet Asha Rao")[1]
    assert "hi Asha Rao" in capfd.readouterr().out


def test_prompt_variables():
    remembered = {}
    text = "Restart {{service=nginx}} on {{host}}"
    answers = iter(["", "web01"])
    assert T.fill_prompt(text, remembered, lambda _: next(answers)) == "Restart nginx on web01"
    assert T.fill_prompt("Ping {{host}}", remembered, lambda _: "") == "Ping web01"


@pytest.mark.parametrize("text, expected, repeat", [
    ("in 10 minutes", "2026-12-27 15:10", "none"), ("in an hour", "2026-12-27 16:00", "none"),
    ("at 5 pm", "2026-12-27 17:00", "none"), ("at 9:30", "2026-12-28 09:30", "none"),
    ("tomorrow at 9 a.m.", "2026-12-28 09:00", "none"), ("at 12 am tomorrow", "2026-12-28 00:00", "none"),
    ("on monday at 10 am", "2026-12-28 10:00", "none"), ("sunday at 2 pm", "2027-01-03 14:00", "none"),
    ("2027-01-15 at 14:00", "2027-01-15 14:00", "none"), ("every day at 9 am", "2026-12-28 09:00", "daily"),
    ("every friday at 4 pm", "2027-01-01 16:00", "weekly")])
def test_times(text, expected, repeat):
    assert parse_when(text, NOW) == (datetime.fromisoformat(expected), repeat)


@pytest.mark.parametrize("text", ["at 5", "at 25:00", "today at 2 pm", "2027-02-30 at 9 am", "soon", "at 13 pm"])
def test_unclear_times_are_refused(text):
    with pytest.raises(ValueError):
        parse_when(text, NOW)


def test_reminders_todos_events(tmp_path):
    a = make(tmp_path)
    assert a.handle("Remind me to look at 3 servers tomorrow at 5 pm.")[1]
    assert a.store.list("reminder")[0]["title"] == "look at 3 servers"
    assert "am or pm" in a.handle("remind me to call Ravi at 5")[0]
    assert a.handle("add event Change review, prod tomorrow at 3 pm for 30 minutes")[1]
    event = a.store.list("event")[0]
    assert datetime.fromisoformat(event["ends"]) - datetime.fromisoformat(event["at"]) == timedelta(minutes=30)
    assert a.handle("add a to-do patch servers")[1]
    assert "patch servers" in a.handle("list todos")[0]
    assert len(a.handle("list")[0].splitlines()) == 3
    assert a.handle("done 3")[1] and not a.handle("done 99")[1]
    assert a.handle("export calendar")[1]
    data = (tmp_path / "calendar.ics").read_bytes()
    assert b"Change review\\, prod" in data and b"\r\r\n" not in data


def test_reminders_fire_once_and_repeats_move_on(tmp_path):
    store, now = agent.Store(tmp_path / "t.db"), datetime.now()
    past = agent.stamp(now - timedelta(days=2, minutes=1))
    store.add("reminder", "once", past)
    store.add("reminder", "daily", past, repeat="daily")
    assert {r["title"] for r in store.take_due(now)} == {"once", "daily"}
    assert store.take_due(now) == [] and len(store.list("reminder")) == 1


def test_control_characters_are_shown():
    assert "\x1b" not in agent.visible("rm\x1b[2K") and "\r" not in agent.visible("a\rb")


def test_example_tasks_are_valid():
    found, errors = T.TaskStore(Path(agent.__file__).parent / "my-tasks").all()
    assert not errors and len(found) >= 6
    assert T.match(found, "Check playbook site on staging.")[0]["name"] == "check-playbook"
    assert T.match(found, "ping web01 with ansible")[1] == {"host": "web01"}
