# DeskAgent

Runs predefined tasks when you type or say a phrase. There is no AI agent, account or API key: an instruction either matches a phrase you defined, or nothing runs. After setup it works without internet.

## Set up (once, while online)

You need Python 3.10 or later. Keep all the files in one folder.

**Windows (PowerShell)**

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python agent.py
```

**Linux or macOS**

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python agent.py
```

**Voice (optional):** `pip install -r requirements-voice.txt`, then use voice once while online so the speech model downloads. On Debian or Ubuntu also run `sudo apt install libportaudio2 espeak-ng`. Speech is turned into text on your computer by Whisper, a speech-recognition model. It only writes down words and doesn't decide anything. Skip this step if you only want to type.

**Ansible on Windows** runs through WSL, so install Ansible in your default WSL distribution. Ansible ignores an `ansible.cfg` in a world-writable folder, which `/mnt/c/...` often is.

## Use

```
> restart nginx on web01                       matches a phrase
> restart-service service=nginx host=web01     by task name
> restart {{service=nginx}} on {{host}}        asks for each value
> remind me to check backups every day at 9 am
> tasks                                        lists everything you can say
```

Press Enter on an empty line to talk, and Enter again to stop. `python agent.py restart nginx on web01` runs one instruction and exits. `--speak` reads results aloud. `help` lists the built-in commands.

## Define a task

Type `new task` to answer questions, or add a `.yml` file to `my-tasks`. The file name is the task name. Changes apply straight away.

```yaml
description: Restart a Linux service with Ansible
phrases:
  - restart {{service}} on {{host}}
variables:
  service:
    choices: [nginx, postgresql, docker]
  host:
    description: Inventory host or group      # no default, so it is asked for if missing
  inventory:
    default: hosts.ini
steps:
  - action: ansible
    program: ansible
    args: ["{{host}}", -i, "{{inventory}}", -b, -m, service, -a, "name={{service}} state=restarted"]
```

**Phrases** must match the whole instruction. Capitals and punctuation don't matter. If two fit, the one with more fixed words wins.

**Variables** can have `description`, `default`, `choices` and `pattern` (a regular expression). Use `choices` for anything you say aloud: "Web 01" then becomes `web01`, and a misheard name is refused.

| Action | Needs | Does |
|---|---|---|
| `powershell` | `command` | Runs PowerShell |
| `shell` | `command` | Runs bash (Linux and macOS) |
| `ansible` | `program`, `args` | Runs an Ansible program |
| `open` | `target` | Opens an app, file or URL |
| `reminder` | `title`, `when` | Sets a reminder, e.g. `when: in 30 minutes` |
| `todo` | `title` | Adds a to-do |

Command steps can have `cwd` and `timeout` (seconds, none by default). Any step can have `continue_on_error: true`. Otherwise the task stops at the first failure.

- In `powershell` and `shell`, write `"{{name}}"` in double quotes. Single quotes stop it being filled in. Values arrive as environment variables, so they can't run as code.
- In `ansible` args the value is inserted as text. Set `choices` or `pattern` on values used in `-a` or `-e`, because Ansible interprets those.
- Don't use variables for passwords. Values are shown and logged.

## Approval

Before a task runs you see every step with its real values: `y` runs it, `a` always allows that task with exactly those values, and Enter cancels. For harmless tasks add `confirm: false` to the file and it runs without asking. "Always" doesn't notice if a script or playbook the task calls changes later.

## Good to know

- Tasks run with your permissions. Restarting Windows services needs an administrator terminal.
- Reminders appear only while the agent is open. Missed ones appear at the next start.
- The calendar is local. `export calendar` writes an `.ics` file that other calendars can import.
- Reminders, "always" choices (`always_allow.json`) and the log (`audit.jsonl`) are in `.deskagent` in your home folder.

| Setting (environment variable) | Default | Purpose |
|---|---|---|
| `DESKAGENT_TASKS` | `my-tasks` beside `agent.py` | Task folder |
| `DESKAGENT_HOME` | `~/.deskagent` | Data folder |
| `DESKAGENT_WHISPER` | `small` | Speech model: `base` is faster, `medium` more accurate |
| `DESKAGENT_LANGUAGE` | detected | Speech language, such as `en` |

Test with `pip install pytest`, then `python -m pytest test_agent.py`.
