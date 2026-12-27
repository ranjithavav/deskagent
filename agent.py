#!/usr/bin/env python3
"""DeskAgent: runs your predefined tasks from typed or spoken phrases.

No AI model, account or API key: an instruction either matches a phrase you defined
or nothing runs.

    python agent.py                        interactive (type, or press Enter to talk)
    python agent.py --speak                also read results and reminders aloud
    python agent.py restart nginx on web01 run one instruction and exit
"""
import argparse
import difflib
import json
import os
import platform
import queue
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import tasks as T
from when import parse_when

IS_WINDOWS = platform.system() == "Windows"
HOME = Path(os.environ.get("DESKAGENT_HOME", Path.home() / ".deskagent"))
TASKS = Path(os.environ.get("DESKAGENT_TASKS", Path(__file__).resolve().parent / "my-tasks"))
WHISPER_MODEL = os.environ.get("DESKAGENT_WHISPER", "small")
LANGUAGE = os.environ.get("DESKAGENT_LANGUAGE") or None  # e.g. "en"; None = detect
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")


# ---------------------------------------------------------------- storage

class Store:
    """Reminders, to-dos and calendar events in one SQLite file."""

    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS items (
            id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
            at TEXT, ends TEXT, repeat TEXT NOT NULL DEFAULT 'none',
            status TEXT NOT NULL DEFAULT 'open')""")
        self.db.commit()

    def add(self, kind, title, at=None, ends=None, repeat="none"):
        with self.lock, self.db:
            return self.db.execute(
                "INSERT INTO items (kind, title, at, ends, repeat) VALUES (?,?,?,?,?)",
                (kind, title, at, ends, repeat)).lastrowid

    def list(self, kind=None, status="open"):
        sql, args = "SELECT * FROM items WHERE status = ?", [status]
        if kind:
            sql, args = sql + " AND kind = ?", args + [kind]
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY at IS NULL, at, id", args)
            return [dict(r) for r in rows]

    def set_status(self, item_id, status):
        with self.lock, self.db:
            return self.db.execute("UPDATE items SET status = ? WHERE id = ?",
                                   (status, item_id)).rowcount > 0

    def take_due(self, now):
        """Return due reminders, marking them done or moving repeats forward."""
        due = [r for r in self.list("reminder") if datetime.fromisoformat(r["at"]) <= now]
        for r in due:
            step = {"daily": timedelta(days=1), "weekly": timedelta(weeks=1)}.get(r["repeat"])
            with self.lock, self.db:
                if step:
                    at = datetime.fromisoformat(r["at"])
                    while at <= now:
                        at += step
                    self.db.execute("UPDATE items SET at = ? WHERE id = ?",
                                    (stamp(at), r["id"]))
                else:
                    self.db.execute("UPDATE items SET status = 'done' WHERE id = ?", (r["id"],))
        return due


def stamp(dt):
    return dt.isoformat(timespec="seconds")


def to_ics(events):
    def esc(s):
        return (s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
                 .replace("\r", "").replace("\n", "\\n"))

    def fold(line):  # RFC 5545: at most 75 bytes per line
        out, cur = [], ""
        for ch in line:
            if len((cur + ch).encode()) > 74:
                out.append(cur)
                cur = " "
            cur += ch
        return "\r\n".join(out + [cur])

    fmt = "%Y%m%dT%H%M%S"
    now = datetime.now(timezone.utc).strftime(fmt) + "Z"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//DeskAgent//EN"]
    for e in events:
        lines += ["BEGIN:VEVENT", f"UID:deskagent-{e['id']}@local", f"DTSTAMP:{now}",
                  f"DTSTART:{datetime.fromisoformat(e['at']).strftime(fmt)}",
                  f"DTEND:{datetime.fromisoformat(e['ends']).strftime(fmt)}",
                  f"SUMMARY:{esc(e['title'])}", "END:VEVENT"]
    return "\r\n".join(fold(x) for x in lines + ["END:VCALENDAR"]) + "\r\n"


# --------------------------------------------------------------- approval

def visible(text):
    """Escape control characters so output codes can't disguise a command."""
    return "".join(c if c == "\n" or c.isprintable() else repr(c)[1:-1] for c in text)


class Approver:
    """Asks before a task runs. Approval is always typed, never spoken."""

    def __init__(self, home, ask=input):
        self.ask = ask
        self.allow_path = home / "always_allow.json"
        self.log_path = home / "audit.jsonl"
        self.allowed = set()
        if self.allow_path.exists():
            self.allowed = set(json.loads(self.allow_path.read_text(encoding="utf-8")))

    def check(self, tool, detail):
        """Return True if the user approves."""
        key = f"{tool}\n{detail}"
        if key in self.allowed:
            print(f"\n[{tool}] {visible(detail)}   (always allowed)")
            self.log(tool, detail, "always-allowed")
            return True
        print(f"\n--- {tool} wants to run ---\n{visible(detail)}\n---")
        try:
            answer = self.ask("[y] yes  [a] always for exactly this  [Enter] no: ").strip()
        except EOFError:
            answer = ""
        choice = answer.lower()
        if choice in ("a", "always"):
            self.allowed.add(key)
            self.allow_path.write_text(json.dumps(sorted(self.allowed), indent=2), encoding="utf-8")
            choice = "y"
        approved = choice in ("y", "yes")
        self.log(tool, detail, "approved" if approved else "declined")
        return approved

    def log(self, tool, detail, decision):
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"time": stamp(datetime.now()), "tool": tool,
                                "detail": detail, "decision": decision}) + "\n")


# -------------------------------------------------------------- execution

def kill_tree(proc):
    import psutil
    try:
        parent = psutil.Process(proc.pid)
        family = parent.children(recursive=True) + [parent]
    except psutil.NoSuchProcess:
        return
    for p in family:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass


def run_process(argv, cwd=None, timeout=None, env=None):
    """Run with live output. Returns True on success. timeout=None waits until it ends."""
    sys.stdout.flush()
    proc = subprocess.Popen(argv, cwd=os.path.expanduser(cwd) if cwd else None,
                            env={**os.environ, **(env or {})})
    try:
        code = proc.wait(timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        proc.wait()
        print(f"[stopped after {timeout} seconds]")
        return False
    except KeyboardInterrupt:
        kill_tree(proc)
        proc.wait()
        raise
    if code:
        print(f"[exit code {code}]")
    return code == 0


def powershell_argv(command):
    return [POWERSHELL, "-NoLogo", "-NoProfile", "-Command", command]


def ansible_argv(program, args):
    if IS_WINDOWS:  # Ansible has no native Windows control node, so go through WSL
        return ["wsl", "-e", "bash", "-lc", shlex.join([program, *args])]
    return [program, *args]


def open_target(target):
    if IS_WINDOWS:
        os.startfile(target)
    else:
        opener = "open" if platform.system() == "Darwin" else "xdg-open"
        subprocess.Popen([opener, target], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ------------------------------------------------------------------ agent

HELP = """Say or type one of your task phrases, or:
  tasks                                  list your tasks and their phrases
  new task                               create a task step by step
  show task NAME                         show a task
  NAME var=value ...                     run a task by name
  remind me to X at 5 pm                 also: in 10 minutes, tomorrow at 9 am,
                                         every day at 9 am, every monday at 10 am
  add event X tomorrow at 3 pm for 30 minutes
  add todo X
  list [reminders | todos | events]
  done 3 / delete 3                      finish or remove an item by number
  export calendar                        write an .ics file
  help, quit
Use {{name}} or {{name=default}} in an instruction to be asked for a value."""


class DeskAgent:
    def __init__(self, home, task_folder, ask=input):
        self.home, self.ask = home, ask
        self.store = Store(home / "deskagent.db")
        self.approver = Approver(home, ask)
        self.tasks = T.TaskStore(task_folder)
        self.remembered = {}
        self.builtins = [(re.compile(p, re.I | re.S), f) for p, f in [
            (r"help|\?", lambda: HELP),
            (r"(?:list |show )?tasks", self.list_tasks),
            (r"(?:new|create|add)(?: a)? task", self.new_task),
            (r"show task (.+)", lambda name: T.to_yaml(self.tasks.load(name))),
            (r"remind me (?:to |about )?(.+)", self.add_reminder),
            (r"(?:add|new|create)(?: an?)? event (.+)", self.add_event),
            (r"(?:add|new|create)(?: a)? to-? ?do:? (.+)", self.add_todo),
            (r"(?:list|show)(?: my)?(?: (reminder|to-? ?do|event)s?| everything| items)?", self.list_items),
            (r"(?:done|complete|finish) (?:item |number )?#?(\d+)", lambda n: self.set_status(n, "done")),
            (r"(?:delete|remove) (?:item |number )?#?(\d+)", lambda n: self.set_status(n, "deleted")),
            (r"export(?: my)? calendar", self.export_calendar),
        ]]

    def handle(self, line):
        """Run one instruction. Returns (message, ok)."""
        try:
            line = T.fill_prompt(line.strip().lstrip("/"), self.remembered, self.ask)
            found = self.match_task(line)
            if found:
                return self.run_task(*found)
            plain = line.rstrip(" .!?") or line
            for pattern, action in self.builtins:
                m = pattern.fullmatch(plain)
                if m:
                    result = action(*m.groups())
                    return result if isinstance(result, tuple) else (result, True)
            return self.no_match(plain), False
        except (T.TaskError, ValueError) as e:
            return str(e), False
        except OSError as e:
            return f"{type(e).__name__}: {e}", False

    # ---- tasks

    def match_task(self, line):
        """Find the task by name (with var=value words) or by phrase."""
        all_tasks, _ = self.tasks.all()
        try:  # double the backslashes so Windows paths survive
            words = shlex.split(line.replace("\\", "\\\\"))
        except ValueError:
            words = line.split()
        if words and words[0].lower() == "run":
            words = words[1:]
        pairs = [w for w in words if re.match(r"[A-Za-z_]\w*=", w)]
        name = T.slug(" ".join(w for w in words if w not in pairs))
        for task in all_tasks:
            if task["name"] == name:
                return task, dict(p.split("=", 1) for p in pairs)
        return T.match(all_tasks, line)

    def no_match(self, line):
        phrases = {p.lower(): p for t in self.tasks.all()[0] for p in t["phrases"] or [t["name"]]}
        close = difflib.get_close_matches(line.lower(), phrases, n=3, cutoff=0.45)
        if close:
            return "No task matches that. Similar phrases:\n" + "\n".join(f"  {phrases[c]}" for c in close)
        return "No task matches that. Type 'tasks' to see them, or 'help'."

    def run_task(self, task, given):
        """Show the whole plan with real values, ask once, then run the steps in order."""
        given = dict(given)
        for var in T.missing(task, given):
            spec = task["variables"][var]
            hint = " - " + spec["description"] if spec.get("description") else ""
            if spec.get("choices"):
                hint += f" [{'/'.join(spec['choices'])}]"
            given[var] = self.ask(f"  {var}{hint}: ").strip()
            if not given[var]:
                return f"Cancelled: {var} has no value.", False
        values = T.resolve(task, given)
        env = {f"VAR_{k}": v for k, v in values.items()}

        plan, shown = [], [f"Task {task['name']}"]
        shown += [f"  {k} = {json.dumps(v, ensure_ascii=False)}" for k, v in values.items()]
        for i, step in enumerate(task["steps"], 1):
            action, cwd = step["action"], T.fill(step.get("cwd", ""), values) or None
            if action in ("powershell", "shell"):
                if action == "powershell" and not POWERSHELL:
                    raise T.TaskError(f"Step {i} needs PowerShell, which is not installed here.")
                if action == "shell" and IS_WINDOWS:
                    raise T.TaskError(f"Step {i} is a bash step. Use powershell on Windows.")
                detail = T.fill_script(step["command"], action, values)
                argv = powershell_argv(detail) if action == "powershell" else ["bash", "-c", detail]
                run = lambda a=argv, c=cwd, t=step.get("timeout"): run_process(a, c, t, env)
            elif action == "ansible":
                args = T.fill_args(step["args"], values)
                detail, argv = shlex.join([step["program"], *args]), ansible_argv(step["program"], args)
                run = lambda a=argv, c=cwd, t=step.get("timeout"): run_process(a, c, t)
            elif action == "open":
                detail = T.fill(step["target"], values)
                run = lambda d=detail: open_target(d)
            elif action == "reminder":
                title, at = T.fill(step["title"], values), T.fill(step["when"], values)
                parse_when(at)  # fail now rather than halfway through
                detail = f"{title} ({at})"
                run = lambda t=title, a=at: print(self.save_reminder(t, a))
            else:
                detail = T.fill(step["title"], values)
                run = lambda d=detail: print(self.add_todo(d))
            plan.append((i, step, run))
            shown.append(f"{i}. [{action}] {detail}" + (f"  (in {cwd})" if cwd else ""))

        text = "\n".join(shown)
        if task["confirm"]:
            if not self.approver.check("Task", text):
                return "Cancelled.", False
        else:
            print(f"\n{visible(text)}")
            self.approver.log("Task", text, "no confirmation needed")

        failures = []
        for i, step, run in plan:
            print(f"\n[{i}/{len(plan)}] {step['action']}")
            try:
                ok = run() is not False
            except KeyboardInterrupt:
                print()
                return f"{task['name']} stopped at step {i}.", False
            except (OSError, ValueError) as e:
                print(f"{type(e).__name__}: {e}")
                ok = False
            if not ok:
                failures.append(str(i))
                if not step.get("continue_on_error"):
                    break
        if failures:
            return f"{task['name']} failed at step {', '.join(failures)}.", False
        return f"{task['name']} finished.", True

    def list_tasks(self):
        found, errors = self.tasks.all()
        lines = []
        for t in found:
            lines.append(f"{t['name']}" + (f" - {t['description']}" if t["description"] else ""))
            lines += [f"    {p}" for p in t["phrases"]]
        lines += [f"PROBLEM: {e}" for e in errors]
        return "\n".join(lines + [f"Files: {self.tasks.folder}"])

    def new_task(self):
        task = T.validate(T.wizard(self.ask))
        path = self.tasks.path(task["name"])
        print(f"\n{T.to_yaml(task)}")
        question = f"{'REPLACE' if path.exists() else 'Save'} {path.name}? [y/N]: "
        if self.ask(question).strip().lower() not in ("y", "yes"):
            return "Not saved.", False
        return f"Saved {self.tasks.save(task)}"

    # ---- reminders, to-dos, calendar

    def add_reminder(self, rest):
        title, at = split_when(rest)
        return self.save_reminder(title, at)

    def save_reminder(self, title, at):
        when, repeat = parse_when(at)
        item = self.store.add("reminder", title, stamp(when), repeat=repeat)
        every = {"daily": ", then every day", "weekly": ", then every week"}.get(repeat, "")
        return f"Reminder {item}: {title}, {when:%a %d %b %H:%M}{every}"

    def add_event(self, rest):
        minutes = 60
        m = re.fullmatch(r"(.+?) for (\d+) (minute|hour)s?", rest, re.I | re.S)
        if m:
            rest, minutes = m[1], int(m[2]) * (60 if m[3].lower() == "hour" else 1)
        title, at = split_when(rest)
        when, repeat = parse_when(at)
        if repeat != "none":
            raise ValueError("Repeating events are not supported. Use a repeating reminder.")
        item = self.store.add("event", title, stamp(when), stamp(when + timedelta(minutes=minutes)))
        return f"Event {item}: {title}, {when:%a %d %b %H:%M}, {minutes} minutes"

    def add_todo(self, title):
        return f"To-do {self.store.add('todo', title)}: {title}"

    def list_items(self, kind=None):
        kind = re.sub(r"[- ]", "", kind.lower()) if kind else None
        lines = []
        for r in self.store.list(kind):
            at = f"  {datetime.fromisoformat(r['at']):%a %d %b %H:%M}" if r["at"] else ""
            every = f" ({r['repeat']})" if r["repeat"] != "none" else ""
            lines.append(f"{r['id']:>4}  {r['kind']:<8}  {r['title']}{at}{every}")
        return "\n".join(lines) or "Nothing saved."

    def set_status(self, number, status):
        if not self.store.set_status(int(number), status):
            return f"There is no item {number}.", False
        return f"Item {number} {status}."

    def export_calendar(self):
        events = self.store.list("event")
        if not events:
            return "There are no events to export.", False
        path = self.home / "calendar.ics"
        path.write_bytes(to_ics(events).encode("utf-8"))
        return f"Exported {len(events)} event(s) to {path}"


def split_when(text):
    """Split 'call Ravi tomorrow at 5 pm' into its title and its time."""
    words = text.split()
    for i in range(1, len(words)):  # the longest ending that is a time wins
        try:
            parse_when(" ".join(words[i:]))
        except ValueError as e:
            if getattr(e, "is_time", False):
                raise
            continue
        return " ".join(words[:i]), " ".join(words[i:])
    raise ValueError("Say what and when, for example: call Ravi tomorrow at 5 pm")


# ------------------------------------------------------------------ voice

class Listener:
    """Push-to-talk recording, turned into text on this computer with Whisper."""
    RATE = 16_000

    def __init__(self):
        import numpy
        import sounddevice
        from faster_whisper import WhisperModel
        self.np, self.sd = numpy, sounddevice
        print(f"Loading speech model '{WHISPER_MODEL}' (downloaded on first use only)...")
        self.model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")

    def listen(self, hint):
        chunks = []
        with self.sd.InputStream(samplerate=self.RATE, channels=1, dtype="float32",
                                 callback=lambda data, *_: chunks.append(data.copy())):
            input("Listening... press Enter to stop. ")
        if not chunks:
            return ""
        audio = self.np.concatenate(chunks)[:, 0]
        segments, _ = self.model.transcribe(audio, language=LANGUAGE, vad_filter=True,
                                            initial_prompt=hint)
        return " ".join(s.text.strip() for s in segments).strip()


class Speaker:
    """Speaks on its own thread so replies and reminders don't overlap."""

    def __init__(self):
        self.queue = queue.Queue()
        threading.Thread(target=self._work, daemon=True).start()

    def say(self, message):
        self.queue.put(message)

    def _work(self):
        while True:
            message = self.queue.get()
            try:
                import pyttsx3  # imported here: Windows speech must start on this thread
                engine = pyttsx3.init()
                engine.say(message)
                engine.runAndWait()
                engine.stop()
            except Exception as e:
                print(f"[speech unavailable: {e}]")
            finally:
                self.queue.task_done()


def watch_reminders(store, speaker, stop):
    while not stop.wait(5):
        for r in store.take_due(datetime.now()):
            print(f"\a\n*** Reminder: {r['title']} ***")
            if speaker:
                speaker.say(f"Reminder: {r['title']}")
            try:
                from plyer import notification
                notification.notify(title="DeskAgent reminder", message=r["title"][:250], timeout=10)
            except Exception:
                pass  # the message above has already been shown


# ------------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description="Run predefined tasks from typed or spoken phrases.")
    parser.add_argument("instruction", nargs="*", help="run this one instruction and exit")
    parser.add_argument("--speak", action="store_true", help="read results aloud")
    options = parser.parse_args()

    HOME.mkdir(parents=True, exist_ok=True)
    agent = DeskAgent(HOME, TASKS)
    speaker = Speaker() if options.speak else None

    def execute(line):
        message, ok = agent.handle(line)
        print(f"\n{message}\n")
        if speaker:
            speaker.say(message if len(message) < 200 else "Done.")
        return ok

    if options.instruction:
        try:
            ok = execute(" ".join(options.instruction))
        except (EOFError, KeyboardInterrupt):
            sys.exit("\nCancelled.")
        if speaker:
            speaker.queue.join()
        sys.exit(0 if ok else 1)

    found, errors = agent.tasks.all()
    for e in errors:
        print(f"PROBLEM: {e}")
    stop = threading.Event()
    threading.Thread(target=watch_reminders, args=(agent.store, speaker, stop), daemon=True).start()
    print(f"DeskAgent ready with {len(found)} tasks. Type an instruction, press Enter to talk, or type 'help'.")
    listener = None
    while True:
        try:
            line = input("> ").strip()
            if line.lower().lstrip("/") in ("quit", "exit"):
                break
            if not line:
                try:
                    listener = listener or Listener()
                    line = listener.listen(T.vocabulary(agent.tasks.all()[0]))
                except (ImportError, OSError) as e:
                    print(f"Voice is not available: {e}\nInstall requirements-voice.txt, or type instead.")
                    continue
                except Exception as e:
                    print(f"Voice failed: {type(e).__name__}: {e}")
                    continue
                if not line:
                    print("I didn't catch that.")
                    continue
                print(f"You said: {line}")
            execute(line)
        except KeyboardInterrupt:
            print("\nType 'quit' to exit.")
        except EOFError:
            break
    stop.set()


if __name__ == "__main__":
    main()
