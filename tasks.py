"""Predefined tasks: phrases, variables and an ordered list of actions, one YAML file each."""
import re
import shlex

import yaml

ACTIONS = {  # action -> fields it must have
    "powershell": ["command"],
    "shell": ["command"],
    "ansible": ["program", "args"],
    "open": ["target"],
    "reminder": ["title", "when"],
    "todo": ["title"],
}
ANSIBLE_PROGRAMS = ["ansible", "ansible-playbook", "ansible-inventory",
                    "ansible-galaxy", "ansible-doc", "ansible-lint", "ansible-config"]
STEP_FIELDS = {"action", "command", "program", "args", "target", "title", "when",
               "cwd", "timeout", "continue_on_error"}
VARIABLE_FIELDS = {"description", "default", "choices", "pattern"}
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,59}")
VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


class TaskError(ValueError):
    pass


def slug(name):
    return re.sub(r"[^a-z0-9_-]+", "-", str(name).strip().lower()).strip("-")


def validate(task):
    """Return a cleaned copy of the task, or raise TaskError saying what to fix."""
    if not isinstance(task, dict):
        raise TaskError("A task must have a name, variables and steps.")
    unknown = set(task) - {"name", "description", "phrases", "variables", "confirm", "steps"}
    if unknown:
        raise TaskError(f"Unknown task field: {', '.join(sorted(map(str, unknown)))}")
    name = slug(task.get("name", ""))
    if not NAME.fullmatch(name):
        raise TaskError("The task needs a name made of letters, digits, - or _.")

    variables = {}
    if not isinstance(task.get("variables") or {}, dict):
        raise TaskError("variables must map each name to its settings.")
    for var, spec in (task.get("variables") or {}).items():
        if not VARIABLE_NAME.fullmatch(str(var)):
            raise TaskError(f"Bad variable name: {var}. Use letters, digits and _.")
        spec = {} if spec is None else spec
        if not isinstance(spec, dict):
            spec = {"default": spec}  # shorthand  host: web01
        if set(spec) - VARIABLE_FIELDS:
            raise TaskError(f"Variable {var} can only have: {', '.join(sorted(VARIABLE_FIELDS))}")
        spec = dict(spec)
        if spec.get("default") is None:
            spec.pop("default", None)
        else:
            spec["default"] = str(spec["default"])
        if spec.get("choices"):
            if not isinstance(spec["choices"], list):
                raise TaskError(f"choices for {var} must be a list.")
            spec["choices"] = [str(c) for c in spec["choices"]]
        if spec.get("pattern"):
            try:
                re.compile(spec["pattern"])
            except re.error as e:
                raise TaskError(f"Bad pattern for {var}: {e}")
        if "default" in spec:
            check_value(var, spec, spec["default"])
        variables[var] = spec

    phrases = task.get("phrases") or []
    if not isinstance(phrases, list) or not all(isinstance(p, str) and p.strip() for p in phrases):
        raise TaskError("phrases must be a list of text.")
    for phrase in phrases:
        used = PLACEHOLDER.findall(phrase)
        if set(used) - set(variables):
            raise TaskError(f"The phrase {phrase!r} uses a name that is not in variables.")
        if len(used) != len(set(used)):
            raise TaskError(f"The phrase {phrase!r} uses the same variable twice.")
        if not words_of(PLACEHOLDER.sub(" ", phrase)):
            raise TaskError(f"The phrase {phrase!r} needs at least one fixed word.")
    confirm = task.get("confirm", True)
    if not isinstance(confirm, bool):
        raise TaskError("confirm must be true or false.")

    if not isinstance(task.get("steps"), list) or not task["steps"]:
        raise TaskError("The task needs at least one step.")
    steps = []
    for i, step in enumerate(task["steps"], 1):
        action = step.get("action") if isinstance(step, dict) else None
        if action not in ACTIONS:
            raise TaskError(f"Step {i} needs an action: {', '.join(ACTIONS)}")
        if set(step) - STEP_FIELDS:
            raise TaskError(f"Step {i} has unknown fields: {', '.join(sorted(set(step) - STEP_FIELDS))}")
        for field in ACTIONS[action]:
            if not step.get(field) and not (field == "args" and step.get(field) == []):
                raise TaskError(f"Step {i} ({action}) needs {field}.")
        step = dict(step)
        if action == "ansible":
            if not isinstance(step["args"], list):
                raise TaskError(f"Step {i}: args must be a list.")
            if step["program"] not in ANSIBLE_PROGRAMS:
                raise TaskError(f"Step {i}: program must be one of {', '.join(ANSIBLE_PROGRAMS)}")
            step["args"] = [str(a) for a in step["args"]]
        for field in ("command", "target", "title", "when", "cwd"):
            if field in step and not isinstance(step[field], str):
                raise TaskError(f"Step {i}: {field} must be text.")
            for used in PLACEHOLDER.findall(step.get(field, "")):
                if used not in variables:
                    raise TaskError(f"Step {i} uses {{{{{used}}}}}, which is not in variables.")
        if "timeout" in step and (type(step["timeout"]) is not int or step["timeout"] < 1):
            raise TaskError(f"Step {i}: timeout must be a whole number of seconds.")
        steps.append(step)
    return {"name": name, "description": str(task.get("description") or ""),
            "phrases": phrases, "variables": variables, "confirm": confirm, "steps": steps}


def words_of(text):
    return re.findall(r"\w+", text.lower())


def match(tasks, line):
    """Find the task whose phrase fits the whole line. Returns (task, values) or None.

    Case, punctuation and extra spaces don't matter. If several phrases fit, the one
    with the most fixed words wins.
    """
    best = None
    for task in tasks:
        for phrase in task["phrases"]:
            parts, names = [], []
            for piece in re.split(r"(\{\{\s*\w+\s*\}\})", phrase):
                m = PLACEHOLDER.fullmatch(piece)
                if m:
                    names.append(m[1])
                    parts.append(r"(\S.*?)")
                else:
                    parts += [re.escape(w) for w in words_of(piece)]
            found = re.fullmatch(r"\W*" + r"[\s,.:;!?-]+".join(parts) + r"[\s.,!?]*", line, re.I | re.S)
            if not found:
                continue
            values = {}
            for name, value in zip(names, found.groups()):
                value = value.strip(" ,\"")
                choices = task["variables"][name].get("choices")
                if choices:  # "Web 01" means web01
                    by_letters = {re.sub(r"\W", "", c.lower()): c for c in choices}
                    value = by_letters.get(re.sub(r"\W", "", value.lower()))
                values[name] = value
            if None in values.values():
                continue
            score = len(parts) - len(names)
            if best is None or score > best[0]:
                best = (score, task, values)
    return best and best[1:]


def vocabulary(tasks):
    """Words that help speech recognition spell your phrases and names correctly."""
    words = []
    for t in tasks:
        words += [PLACEHOLDER.sub("", p) for p in t["phrases"]]
        for spec in t["variables"].values():
            words += spec.get("choices", [])
    return ", ".join(" ".join(w.split()) for w in dict.fromkeys(words))[:600] or None


def check_value(var, spec, value):
    if "\0" in value:
        raise TaskError(f"{var} contains an invalid character.")
    if spec.get("choices") and value not in spec["choices"]:
        raise TaskError(f"{var} must be one of: {', '.join(spec['choices'])}")
    if spec.get("pattern") and not re.fullmatch(spec["pattern"], value):
        raise TaskError(f"{var} = {value!r} does not match {spec['pattern']}")


def missing(task, given):
    return [v for v, spec in task["variables"].items() if v not in given and "default" not in spec]


def resolve(task, given):
    """Fill in defaults and check every value."""
    unknown = set(given) - set(task["variables"])
    if unknown:
        raise TaskError(f"{task['name']} has no variable named {', '.join(sorted(unknown))}. "
                        f"It has: {', '.join(task['variables']) or 'none'}")
    if missing(task, given):
        raise TaskError(f"Missing values for: {', '.join(missing(task, given))}")
    values = {}
    for var, spec in task["variables"].items():
        values[var] = str(given.get(var, spec.get("default")))
        check_value(var, spec, values[var])
    return values


def fill(text, values):
    """Put values straight into text. Undeclared {{names}} are left for Ansible's own templates."""
    return PLACEHOLDER.sub(lambda m: values.get(m[1], m[0]), text)


PROMPT_VARIABLE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:=\s*(.*?)\s*)?\}\}")


def fill_prompt(text, remembered, ask=input):
    """Ask for each {{name}} or {{name=default}} in a typed instruction, once per name.

    `remembered` holds the values given earlier in the session, offered as defaults.
    With no default, pressing Enter leaves the {{name}} as written.
    """
    found = {}
    for m in PROMPT_VARIABLE.finditer(text):
        found[m[1]] = found.get(m[1]) or m[2]
    values = {}
    for name, default in found.items():
        default = default or remembered.get(name)
        value = ask(f"  {name} [{default or 'Enter = leave as is'}]: ").strip() or default
        if value:
            values[name] = remembered[name] = value
    return PROMPT_VARIABLE.sub(lambda m: values.get(m[1], m[0]), text)


def fill_script(text, action, values):
    """Point scripts at environment variables, so a value is never parsed as code."""
    form = "${env:VAR_%s}" if action == "powershell" else "${VAR_%s}"
    return PLACEHOLDER.sub(lambda m: form % m[1] if m[1] in values else m[0], text)


def fill_args(args, values):
    out = []
    for arg in args:
        filled = fill(arg, values)
        if filled.startswith("-") and not arg.startswith("-"):
            raise TaskError(f"The value {filled!r} would be read as an Ansible option.")
        out.append(filled)
    return out


def to_yaml(task):
    return yaml.safe_dump(task, sort_keys=False, allow_unicode=True, width=1000)


class TaskStore:
    def __init__(self, folder):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def path(self, name):
        name = slug(name)
        if not NAME.fullmatch(name):
            raise TaskError("Give the name of a task.")
        return self.folder / f"{name}.yml"

    def load(self, name):
        path = self.path(name)
        if not path.exists():
            names = ", ".join(p.stem for p in sorted(self.folder.glob("*.yml")))
            raise TaskError(f"There is no task named {path.stem}. Saved tasks: {names or 'none'}")
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            raise TaskError(f"{path} is not valid YAML: {e}")
        if isinstance(data, dict):
            data["name"] = path.stem  # the file name is the task name
        return validate(data)

    def save(self, task):
        path = self.path(task["name"])
        path.write_text(to_yaml(task), encoding="utf-8")
        return path

    def all(self):
        """Return (tasks, error messages)."""
        found, errors = [], []
        for path in sorted(self.folder.glob("*.yml")):
            try:
                found.append(self.load(path.stem))
            except TaskError as e:
                errors.append(f"{path.name}: {e}")
        return found, errors



def wizard(ask=input):
    """Ask for a task's name, variables and actions in the terminal."""
    task = {"name": ask("Task name: "), "description": ask("What does it do? "),
            "phrases": [], "variables": {}, "steps": []}
    print("\nPhrases you will say or type, e.g. restart {{service}} on {{host}}. Leave empty to finish.")
    while phrase := ask("  Phrase: ").strip():
        task["phrases"].append(phrase)
    names = list(dict.fromkeys(n for p in task["phrases"] for n in PLACEHOLDER.findall(p)))
    print("\nVariables. Leave the name empty when you have them all.")
    while var := (names.pop(0) if names else ask("  Another variable name: ").strip()):
        print(f"  {var}")
        spec = {}
        if default := ask("    Default value (Enter = always ask): ").strip():
            spec["default"] = default
        if choices := ask("    Allowed values, separated by commas (Enter = any): ").strip():
            spec["choices"] = [c.strip() for c in choices.split(",") if c.strip()]
        task["variables"][var] = spec
    print("\nActions, in order. Use {{name}} to insert a variable. Leave empty to finish.")
    while action := ask(f"  Action {len(task['steps']) + 1} ({', '.join(ACTIONS)}): ").strip().lower():
        if action not in ACTIONS:
            print("    Pick one from the list.")
            continue
        step = {"action": action}
        if action == "ansible":
            try:
                words = shlex.split(ask("    Command, e.g. ansible-playbook site.yml -l \"{{host}}\": "))
            except ValueError as e:
                print(f"    {e}")
                continue
            step["program"], step["args"] = (words or [""])[0], words[1:]
        else:
            for field in ACTIONS[action]:
                step[field] = ask(f"    {field.capitalize()}: ")
        task["steps"].append(step)
    return task
