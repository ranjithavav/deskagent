# DeskAgent

Type or speak an instruction. Claude turns it into PowerShell, Ansible or shell commands, reminders, to-dos or calendar events, and you approve each command before it runs.

## Set up

Put all the files in one folder. You need Python 3.10 or later and a Claude API key from https://platform.claude.com. API use is billed separately from a Claude subscription.

**Windows (PowerShell)**

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-voice.txt
$env:ANTHROPIC_API_KEY = "your-key"
python agent.py
```

**Linux or macOS**

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-voice.txt
export ANTHROPIC_API_KEY="your-key"
python agent.py
```

On Debian or Ubuntu, voice also needs `sudo apt install libportaudio2 espeak-ng`. For typing only, skip `requirements-voice.txt`.

**Ansible on Windows** runs through WSL, because Ansible doesn't support Windows as a control node. Install Ansible inside your default WSL distribution. Ansible ignores an `ansible.cfg` in a world-writable folder, which `/mnt/c/...` often is, so keep projects in the WSL home folder or set `ANSIBLE_CONFIG`.

## Use

| Do this | To |
|---|---|
| Type and press Enter | Give an instruction |
| Press Enter on an empty line, speak, press Enter | Talk |
| `python agent.py --speak` | Hear replies and reminders |
| `python agent.py "show stopped services"` | Run one instruction and exit |
| Ctrl+C | Stop the current command |

Examples:

- Show the five processes using the most memory
- Ping all hosts in hosts.ini with Ansible
- Run site.yml in check mode on the staging group
- Remind me every day at 9 to check the backups
- Add a change review tomorrow 3 to 4 pm and remind me 10 minutes before

## Variables in a prompt

Put `{{name}}` anywhere in an instruction and the agent asks for the value before it starts. `{{name=value}}` sets a default.

```
> Restart {{service=nginx}} on {{host}} and show its status
  service [nginx]:
  host [Enter = leave as is]: web01
```

Values are remembered until you quit, so next time `{{host}}` offers `web01`. Pressing Enter with no default leaves `{{host}}` as written, which is what you want when describing a task to save. By voice, just say the value: "restart nginx on web01".

## Tasks with variables

A task is a saved list of actions with variables you fill in each time. Create one in any of three ways:

- **Say or type it:** "Create a task called restart-service that takes a host and a service name, restarts it with Ansible, then checks that it is running"
- **Step by step:** type `/new`
- **Write the file:** add a `.yml` file to `.deskagent/tasks` in your home folder. The file name is the task name.

```yaml
description: Restart a service on a host, then check it
variables:
  host:
    description: Inventory host or group     # no default, so it is always asked for
  service:
    default: nginx
    choices: [nginx, postgresql]
steps:
  - action: ansible
    program: ansible
    args: ["{{host}}", -i, hosts.ini, -b, -m, service, -a, "name={{service}} state=restarted"]
    timeout: 120
  - action: agent
    instruction: Check that {{service}} is running on {{host}} and add a to-do if it is not
```

Run it by voice or text ("restart nginx on web01"), or directly:

```
/run restart-service host=web01
python agent.py --run restart-service host=web01
```

| Action | Needs | Does |
|---|---|---|
| `powershell` | `command` | Runs PowerShell |
| `shell` | `command` | Runs bash (Linux and macOS) |
| `ansible` | `program`, `args` | Runs an Ansible program |
| `open` | `target` | Opens an app, file or URL |
| `agent` | `instruction` | Lets Claude work it out, using the earlier steps' output |

Any step can also have `cwd`, `timeout` (seconds) and `continue_on_error: true`. Otherwise the task stops at the first failure. Variables can have `description`, `default`, `choices` and `pattern` (a regular expression).

- You see the whole plan with the real values and approve it once. Commands that an `agent` step comes up with are still approved one by one.
- In `shell` and `powershell`, write `"{{name}}"` in double quotes. Single quotes stop it being filled in. Values arrive as environment variables, so they can't run as code.
- In `ansible` args the value is inserted as text. Set `choices` or `pattern` on values that go into `-a` or `-e`, because Ansible interprets those.
- Don't use variables for passwords: values are shown and logged.
- `--run` works without an API key if the task has no `agent` steps. It still asks for approval unless you chose "always" for the same values.

`/tasks` lists tasks and `/show NAME` prints one. To delete a task, delete its file.

## Approvals

The exact command is shown before it runs. Approval is typed even when you gave the instruction by voice.

- `y` runs it once
- `a` runs it and always allows that exact command in that folder
- Enter cancels
- Anything else cancels and is sent back as a correction, such as "use staging instead"

"Always" covers the command text, not what it does: an allowed `ansible-playbook site.yml` still runs if `site.yml` changes later. Remove entries by editing `always_allow.json`.

## Good to know

- Commands run with your own permissions. Start the agent from a normal terminal, not an administrator one, unless a task needs it.
- Your instructions and command output go to the Claude API. Don't print secrets. Audio is transcribed on your computer and isn't uploaded.
- Commands can't prompt for input, so `--ask-pass`, `--ask-become-pass` and interactive `sudo` fail. Use SSH keys or a vault password file.
- Reminders appear only while the agent is open. Missed ones appear the next time it starts.
- The calendar is local. Say "export my calendar" for an `.ics` file that Outlook, Google Calendar or Apple Calendar can import. There is no live sync.
- Data, the approval list and a log of every decision (`audit.jsonl`) are in `.deskagent` in your home folder.

## Settings (environment variables)

| Name | Default | Purpose |
|---|---|---|
| `DESKAGENT_MODEL` | `claude-opus-5-6` | Claude model |
| `DESKAGENT_WHISPER` | `small` | Speech model: `base` is faster, `medium` is more accurate |
| `DESKAGENT_LANGUAGE` | detected | Speech language, such as `en` or `hi` |
| `DESKAGENT_HOME` | `~/.deskagent` | Data folder |

## Test

`pip install pytest`, then `python -m pytest test_agent.py`. No API key or microphone is needed.

## Add a tool

Add an entry in `tool_definitions()` and a matching `do_<name>` method on `Tools`. Call `self.approver.check(...)` first if it changes anything.
