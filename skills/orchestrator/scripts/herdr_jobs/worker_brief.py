"""Validate structured worker-brief declarations against their assignment.

A structured brief carries exactly one fenced ``json worker-brief`` block.
The block is the brief core: identity, repository binding, working directory,
and path scope live there and nowhere else in the brief. The launch boundary
compares the block with the coordinator's machine-readable assignment and
refuses copied identities, mismatched repositories or paths, and leftover or
duplicated instructions. Ambiguity is a failure, never a guess.
"""

import json
from pathlib import Path
import re
import shlex

from .records import (DEFAULT_PROTECTED_PATHS, WORKER_MODES, is_branch_name, is_commit_id,
                      paths_overlap)


DECLARATION_INFO = "json worker-brief"
DECLARATION_MARKER = re.compile(r"(?<!\w)worker-brief(?!\w)", re.IGNORECASE)
DECLARATION_SCHEMA = 1
DECLARATION_FIELDS = (
    "schema",
    "task_id",
    "assignment_revision",
    "worker_mode",
    "objective",
    "cwd",
    "output_directory",
    "repository",
    "scope",
    "authority",
    "required_context",
    "done_checks",
    "recovery",
    "stop_rules",
    "outcome",
    "result_schema",
    "output_redaction",
)
REPOSITORY_FIELDS = ("repo", "worktree", "branch", "base")
SCOPE_FIELDS = ("readable", "editable", "protected")
CONTEXT_FIELDS = ("path", "purpose")
CONTEXT_OPTIONAL_FIELDS = ("kind",)
MANAGED_OUTPUT = "managed"
MAX_REVISION = 2**63 - 1
MAX_TEXT = 100000
MAX_PATHS = 128
# Identity, repository, and path fields belong only in the declaration. A
# restatement elsewhere is a copied leftover or a second source of truth.
DECLARED_KEYS = (
    "task_id", "assignment_revision", "worker_mode", "cwd", "worktree", "branch",
    "base", "base_commit", "repo", "repository", "candidate_branch",
    "output_directory", "editable_paths", "protected_paths", "scope",
    "scope.readable", "scope.editable", "scope.protected",
)
KEY_RESTATEMENT = re.compile(
    r"^ {0,3}(?:[-*+]\s+)?(?:\*\*|__)?(?P<key>" + "|".join(re.escape(key) for key in DECLARED_KEYS)
    + r")(?:\*\*|__)?\s*:(?:\*\*|__)?",
    re.IGNORECASE,
)
PLACEHOLDERS = (re.compile(r"\{\{[^{}\n]*\}\}"), re.compile(r"\bEXACT_ATTEMPT_ID\b"))
HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
DUPLICATE_LINE_MINIMUM = 40
MARKDOWN_PREFIX = re.compile(r"^ {0,3}(?:>[ \t]?|(?:[-*+]|[0-9]{1,9}[.)])[ \t]+)")
INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
INLINE_EMPHASIS = re.compile(r"(?<!\w)(\*+|_+)(?=\S)(.+?)(?<=\S)\1(?!\w)")
PROSE_BOUNDARY = re.compile(INLINE_CODE.pattern + r"|(?P<boundary>[,.;]\s+(?:but|then)\s+)", re.IGNORECASE)
INSTRUCTION_PREFIX = re.compile(r"^(?:(?:please|then|you (?:may|must|are authorized to))\s+)*", re.IGNORECASE)
EXECUTION_PREFIX = re.compile(r"^(?:run|execute|invoke)(?:\s+|:\s*)", re.IGNORECASE)
SCRIPT_INSTRUCTION = re.compile(r"^(?:the|a|this)\s+(?:[\w-]+\s+)*script\b", re.IGNORECASE)
SCRIPT_INTERPRETER = re.compile(r"(?:ba|da|z|fi|k)?sh|python(?:[23](?:\.\d+)?)?|perl|ruby|node|source|\.")
SCRIPT_SUFFIXES = frozenset((".sh", ".bash", ".zsh", ".fish", ".py", ".pl", ".rb", ".js", ".mjs"))
SHELL_FENCES = frozenset(("", "bash", "sh", "shell", "zsh", "fish", "console"))
SHELL_SEPARATORS = frozenset((";", "&&", "||", "|", "&"))
SYSTEMCTL_ACTIONS = frozenset(("start", "restart", "enable"))
SYSTEMCTL_OPTIONS_WITH_VALUES = frozenset((
    "-H", "--host", "-M", "--machine", "-p", "--property", "-t", "--type", "--state",
    "--root", "--image", "--job-mode",
))
UNIT_NAME = re.compile(r"[A-Za-z0-9_.@:\\-]+")
UNIT_SUFFIXES = frozenset((
    "automount", "device", "mount", "path", "scope", "service", "slice", "socket", "swap", "target", "timer",
))
UNIT_INSTRUCTION = re.compile(
    r"^(?:start|restart|enable)\s+(?:the\s+)?(?:systemd\s+)?(?:"
    r"(?P<unit>[\w.@:-]+\.(?:" + "|".join(sorted(UNIT_SUFFIXES)) + r"))(?=[\s.,;]|$)"
    r"|(?:(?:\w[\w@.-]*)\s+)?(?:service|unit|timer)(?=\s*(?:[.,;]|$)))",
    re.IGNORECASE,
)
UNIT_STEPS_MARKER = "unit-steps output v1"
UNIT_STEPS_HEADER = re.compile(r"Unit steps: (\S+)")
EXEC_STEP = re.compile(r"Exec(?:Condition|Start(?:Pre|Post)?|Reload|Stop(?:Post)?)\s*=\s*\S")
SCRIPT_HEADER = re.compile(r"Script (/.*):")
SCRIPT_STEP = re.compile(r"[0-9]+:\s*\S")
STEPS_INSPECTED = re.compile(r"steps inspected\s*:\s*(.*)", re.IGNORECASE)
INSPECTION_REQUIRED = (
    "requires inspected steps; paste matching unit-steps output or add a 'steps inspected:' section"
)


def _markdown_line(line, *, inline=True):
    """Strip quote/list prefixes and, optionally, paired inline formatting."""
    while match := MARKDOWN_PREFIX.match(line):
        line = line[match.end():]
    if not inline:
        return line
    line = INLINE_CODE.sub(lambda match: match.group(2), line)
    while True:
        normalized = INLINE_EMPHASIS.sub(lambda match: match.group(2), line)
        if normalized == line:
            return line
        line = normalized


class BriefLines:
    """Classify brief lines by CommonMark fence membership.

    A fence closes only with its opening character and at least its opening
    length; an unclosed fence extends through the end of the document.
    """

    def __init__(self, content):
        self.source = content
        self.declarations = []
        self.declaration_errors = []
        self.prose = []
        self.other_fenced = []
        self.shell_fences = []
        fence = None
        for number, line in enumerate(content.splitlines(), 1):
            structural_line = _markdown_line(line, inline=False)
            if fence is None:
                opening = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", structural_line)
                if opening:
                    marker, info = opening.groups()
                    normalized_info = " ".join(info.split())
                    valid_opening = marker[0] == "~" or "`" not in info
                    if DECLARATION_MARKER.search(info) and (
                            normalized_info != DECLARATION_INFO or not valid_opening):
                        self.declaration_errors.append(
                            f"line {number} has an unsupported worker-brief declaration fence; "
                            "use ```json worker-brief")
                    if valid_opening:
                        fence = {"char": marker[0], "length": len(marker),
                                 "info": normalized_info, "line": number, "body": []}
                        continue
                self.prose.append((number, line))
                continue
            closing = re.match(r"^ {0,3}([`~]+)[ \t]*$", structural_line)
            if (closing and closing.group(1)[0] == fence["char"]
                    and len(closing.group(1)) >= fence["length"]
                    and len(set(closing.group(1))) == 1):
                self._close(fence, closed=True)
                fence = None
                continue
            body_line = structural_line if fence["info"] == DECLARATION_INFO else line
            fence["body"].append((number, body_line))
        if fence is not None:
            self._close(fence, closed=False)

    def _close(self, fence, closed):
        if fence["info"] == DECLARATION_INFO:
            self.declarations.append({"line": fence["line"], "closed": closed,
                                      "text": "\n".join(line for _, line in fence["body"])})
        else:
            self.other_fenced.extend(fence["body"])
            if fence["info"] in SHELL_FENCES:
                self.shell_fences.append(fence["body"])


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value and len(value) <= MAX_TEXT


def _exact_fields(value, required, optional, label, issues):
    if not isinstance(value, dict):
        issues.append(f"{label} must be an object")
        return False
    missing = [key for key in required if key not in value]
    unknown = sorted(set(value) - set(required) - set(optional))
    if missing:
        issues.append(f"{label} is missing required field(s): {', '.join(missing)}")
    if unknown:
        issues.append(f"{label} has unknown field(s): {', '.join(unknown)}")
    return not missing and not unknown


def _path_array(value, label, issues, require_nonempty=False):
    if not isinstance(value, list) or len(value) > MAX_PATHS:
        issues.append(f"{label} must be an array of at most {MAX_PATHS} paths")
        return []
    if require_nonempty and not value:
        issues.append(f"{label} must not be empty")
    paths = []
    for index, item in enumerate(value):
        if not _text(item) or len(item) > 4096:
            issues.append(f"{label}[{index}] must be a non-empty path string")
        else:
            paths.append(item)
    if len(set(paths)) != len(paths):
        issues.append(f"{label} must not contain duplicate paths")
    return paths


def validate_declaration(declaration):
    """Return schema issues for one parsed declaration object."""
    issues = []
    if not _exact_fields(declaration, DECLARATION_FIELDS, (), "worker-brief declaration", issues):
        return issues
    if type(declaration["schema"]) is not int or declaration["schema"] != DECLARATION_SCHEMA:
        issues.append(f"worker-brief declaration schema must be {DECLARATION_SCHEMA}")
    if not _text(declaration["task_id"]) or len(declaration["task_id"]) > 200:
        issues.append("task_id must be a non-empty string of at most 200 characters")
    revision = declaration["assignment_revision"]
    if type(revision) is not int or not 1 <= revision <= MAX_REVISION:
        issues.append(f"assignment_revision must be an integer from 1 to {MAX_REVISION}")
    if not isinstance(declaration["worker_mode"], str) or declaration["worker_mode"] not in WORKER_MODES:
        issues.append("worker_mode must be literal or inferential")
    for key in ("objective", "authority", "recovery", "stop_rules", "outcome",
                "result_schema", "output_redaction"):
        if not _text(declaration[key]):
            issues.append(f"{key} must be a non-empty string")
    if not _text(declaration["cwd"]) or not Path(declaration["cwd"]).is_absolute():
        issues.append("cwd must be an absolute path")
    output = declaration["output_directory"]
    if output != MANAGED_OUTPUT and (not _text(output) or not Path(output).is_absolute()):
        issues.append(f"output_directory must be an absolute path or {MANAGED_OUTPUT!r}")

    repository = declaration["repository"]
    if repository is not None and _exact_fields(
            repository, REPOSITORY_FIELDS, (), "repository", issues):
        for key in ("repo", "worktree"):
            if not _text(repository[key]) or not Path(repository[key]).is_absolute():
                issues.append(f"repository.{key} must be an absolute path")
        if not is_branch_name(repository["branch"]):
            issues.append("repository.branch must be a plain Git branch name")
        if not isinstance(repository["base"], str) or not is_commit_id(repository["base"]):
            issues.append("repository.base must be a full Git commit ID")

    scope = declaration["scope"]
    if _exact_fields(scope, SCOPE_FIELDS, (), "scope", issues):
        _path_array(scope["readable"], "scope.readable", issues)
        _path_array(scope["editable"], "scope.editable", issues)
        protected = _path_array(scope["protected"], "scope.protected", issues, require_nonempty=True)
        missing = [path for path in DEFAULT_PROTECTED_PATHS if path not in protected]
        if missing:
            issues.append(f"scope.protected is missing default protected path(s): {', '.join(missing)}")

    context = declaration["required_context"]
    if not isinstance(context, list) or len(context) > MAX_PATHS:
        issues.append(f"required_context must be an array of at most {MAX_PATHS} entries")
    else:
        for index, entry in enumerate(context):
            label = f"required_context[{index}]"
            if _exact_fields(entry, CONTEXT_FIELDS, CONTEXT_OPTIONAL_FIELDS, label, issues):
                for key in entry:
                    if not _text(entry[key]):
                        issues.append(f"{label}.{key} must be a non-empty string")

    checks = declaration["done_checks"]
    if not isinstance(checks, list) or not checks or not all(_text(item) for item in checks):
        issues.append("done_checks must be a non-empty array of non-empty strings")
    return issues


def _leftover_issues(lines):
    issues = []
    for number, line in lines.prose + lines.other_fenced:
        match = KEY_RESTATEMENT.match(_markdown_line(line))
        if match:
            issues.append(
                f"line {number} restates {match.group('key')!r} outside the worker-brief "
                "declaration; keep identity, repository, and paths only in the declaration")
    seen_lines = {}
    seen_headings = {}
    for number, line in lines.prose:
        normalized_line = _markdown_line(line)
        heading = HEADING.match(normalized_line)
        if heading:
            title = " ".join(heading.group(2).split())
            seen_headings.setdefault(title, []).append(number)
            continue
        normalized = " ".join(normalized_line.split())
        if len(normalized) >= DUPLICATE_LINE_MINIMUM:
            seen_lines.setdefault(normalized, []).append(number)
    for title, numbers in seen_headings.items():
        if len(numbers) > 1:
            issues.append(f"duplicate section heading {title!r} at lines "
                          f"{', '.join(map(str, numbers))}; remove the leftover copy")
    for numbers in seen_lines.values():
        if len(numbers) > 1:
            issues.append(f"duplicate instruction at lines {', '.join(map(str, numbers))}; "
                          "remove the leftover copy")
    return issues


def parse(content):
    """Return ``(declaration, issues)``; declaration is None when absent or invalid."""
    issues = []
    for pattern in PLACEHOLDERS:
        for match in pattern.finditer(content):
            line = content.count("\n", 0, match.start()) + 1
            issues.append(f"line {line} has an unreplaced template placeholder {match.group(0)!r}")
    lines = BriefLines(content)
    issues.extend(lines.declaration_errors)
    if not lines.declarations:
        return None, issues + ["brief has no ```json worker-brief declaration block"]
    if len(lines.declarations) > 1:
        starts = ", ".join(str(block["line"]) for block in lines.declarations)
        return None, issues + [f"brief has duplicate worker-brief declaration blocks at lines {starts}"]
    block = lines.declarations[0]
    if not block["closed"]:
        issues.append(f"worker-brief declaration at line {block['line']} is not closed")
    issues.extend(_leftover_issues(lines))
    try:
        declaration = json.loads(block["text"], object_pairs_hook=_unique_object)
    except (json.JSONDecodeError, ValueError) as error:
        return None, issues + [f"worker-brief declaration is not valid JSON: {error}"]
    schema_issues = validate_declaration(declaration)
    if schema_issues:
        return None, issues + schema_issues
    return declaration, issues


def is_structured_brief(content):
    """Whether task text looks like a worker brief and so must carry a declaration."""
    lines = BriefLines(content)
    if lines.declarations or lines.declaration_errors:
        return True
    return False


def _canonical(value, base=None):
    path = Path(str(value)).expanduser()
    if base is not None and not path.is_absolute():
        path = Path(base) / path
    try:
        return path.resolve(strict=False)
    except (OSError, RuntimeError):
        return None


def _same_path(declared, assigned, base=None):
    left, right = _canonical(declared, base), _canonical(assigned, base)
    return left is not None and left == right


def assignment_issues(declaration, assignment):
    """Compare a valid declaration with the coordinator's assignment record."""
    issues = []
    if declaration["task_id"] != assignment["task_id"]:
        issues.append(f"task_id {declaration['task_id']!r} does not match assignment "
                      f"{assignment['task_id']!r}")
    if declaration["assignment_revision"] != assignment["assignment_revision"]:
        issues.append(f"assignment_revision {declaration['assignment_revision']} does not match "
                      f"assignment {assignment['assignment_revision']}")
    if declaration["worker_mode"] != assignment["worker_mode"]:
        issues.append(f"worker_mode {declaration['worker_mode']!r} does not match assignment "
                      f"{assignment['worker_mode']!r}")
    cwd = assignment["cwd"]
    if not _same_path(declaration["cwd"], cwd):
        issues.append(f"cwd {declaration['cwd']!r} does not match assignment {cwd!r}")
    output = assignment["output_directory"]
    if (declaration["output_directory"] == MANAGED_OUTPUT) != (output == MANAGED_OUTPUT) or (
            output != MANAGED_OUTPUT and not _same_path(declaration["output_directory"], output)):
        issues.append(f"output_directory {declaration['output_directory']!r} does not match "
                      f"assignment {output!r}")

    repository = declaration["repository"]
    worktree = assignment["repository_worktree"]
    if worktree is None:
        if repository is not None:
            issues.append("repository is declared but the assignment does not write a repository")
    elif repository is None:
        issues.append("repository must be declared for a repository-writing assignment")
    else:
        for declared_key, assigned_key in (("worktree", "path"), ("repo", "repo_root")):
            if not _same_path(repository[declared_key], worktree[assigned_key]):
                issues.append(f"repository.{declared_key} {repository[declared_key]!r} does not match "
                              f"assignment {worktree[assigned_key]!r}")
        if repository["base"].lower() != worktree["base_commit"].lower():
            issues.append(f"repository.base {repository['base']!r} does not match assignment "
                          f"{worktree['base_commit']!r}")
        branch = assignment["candidate_branch"]
        if branch is None:
            issues.append("assignment does not record candidate_branch; the declared branch "
                          "cannot be verified")
        elif repository["branch"] != branch:
            issues.append(f"repository.branch {repository['branch']!r} does not match assignment "
                          f"{branch!r}")

    scope = declaration["scope"]
    declared_editable = {_canonical(path, cwd) for path in scope["editable"]}
    assigned_editable = {_canonical(path, cwd) for path in assignment["editable_paths"]}
    if None in declared_editable or declared_editable != assigned_editable:
        issues.append(f"scope.editable {scope['editable']!r} does not match assignment "
                      f"editable_paths {list(assignment['editable_paths'])!r}")
    for protected in assignment["protected_paths"]:
        if not any(_same_path(path, protected, cwd) for path in scope["protected"]):
            issues.append(f"scope.protected omits assigned protected path {protected!r}")
    for editable in scope["editable"]:
        if any(paths_overlap(editable, protected, base=cwd) for protected in scope["protected"]):
            issues.append(f"scope.editable path is protected: {editable}")
    return issues


def _unit_name(argument):
    name = Path(argument).name
    if not UNIT_NAME.fullmatch(name):
        return None
    return name if name.rpartition(".")[2] in UNIT_SUFFIXES else name + ".service"


def _listed_steps(lines):
    units, scripts = set(), set()
    for block in (lines.prose, lines.other_fenced):
        previous_number, previous_line = 0, ""
        unit = script = None
        for number, raw in block:
            line = raw.strip()
            if number != previous_number + 1 or not line or HEADING.match(line) or line == UNIT_STEPS_MARKER:
                unit = script = None
            elif previous_line == UNIT_STEPS_MARKER and (header := UNIT_STEPS_HEADER.fullmatch(line)):
                unit = _unit_name(header[1])
            elif unit:
                if EXEC_STEP.match(line):
                    units.add(unit)
                    script = None
                elif header := SCRIPT_HEADER.fullmatch(line):
                    script = header[1]
                elif script and SCRIPT_STEP.match(line):
                    scripts.add(script)
                    script = None
            previous_number, previous_line = number, line
    return units, scripts


def _manual_steps_present(lines):
    body = sorted(lines.prose + lines.other_fenced)
    for number, raw in lines.prose:
        line = _markdown_line(raw).strip()
        heading = HEADING.match(line)
        label = heading[2] if heading else line
        match = STEPS_INSPECTED.fullmatch(label)
        if not match and not (heading and label.lower() == "steps inspected"):
            continue
        if match and match[1]:
            return True
        for next_number, raw_step in body:
            if next_number <= number:
                continue
            step = _markdown_line(raw_step).strip()
            if step:
                if not HEADING.match(step):
                    return True
                break
    return False


def _systemctl_units(arguments):
    if "--help" in arguments or "-h" in arguments or "--version" in arguments:
        return set()
    operands = iter(arguments)
    positional = []
    for word in operands:
        if word in SYSTEMCTL_OPTIONS_WITH_VALUES:
            next(operands, None)
        elif not word.startswith("-"):
            positional.append(word)
    if len(positional) > 1 and positional[0] in SYSTEMCTL_ACTIONS:
        return {_unit_name(word.rstrip(".,")) for word in positional[1:]}
    return set()


def _script_path(program, arguments, explicit):
    path = Path(program)
    if program.startswith(("./", "../")) or (
            explicit and (path.suffix in SCRIPT_SUFFIXES or "scripts" in path.parts[:-1])):
        return program
    if not SCRIPT_INTERPRETER.fullmatch(Path(program).name):
        return None
    for word in arguments:
        if word in ("-c", "-m", "-n", "--noexec", "-"):
            return None
        if not word.startswith("-"):
            return word if explicit or "/" in word or Path(word).suffix in SCRIPT_SUFFIXES else None
    return None


def _command_groups(text):
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|")
    lexer.whitespace_split = True
    words = []
    for word in lexer:
        if word in SHELL_SEPARATORS:
            if words:
                yield words
            words = []
        else:
            words.append(word)
    if words:
        yield words


def _prose_clauses(line):
    start = 0
    for match in PROSE_BOUNDARY.finditer(line):
        if match["boundary"]:
            yield line[start:match.start()]
            start = match.end()
    yield line[start:]


def _line_actions(line, *, shell=False):
    if shell:
        clauses = [line.strip().removeprefix("$ ")]
    else:
        if line.lstrip().startswith((">", "#")):
            return
        clauses = _prose_clauses(_markdown_line(line, inline=False).strip())
    for clause in clauses:
        text = INSTRUCTION_PREFIX.sub("", clause, count=1)
        verb = EXECUTION_PREFIX.match(text)
        if verb:
            text = text[verb.end():]
            if SCRIPT_INSTRUCTION.match(text):
                yield "script execution", {None}
                continue
        if code := INLINE_CODE.match(text):
            if not verb and text[code.end():].strip() not in ("", "."):
                continue
            text = code[2]
        if not shell and (unit := UNIT_INSTRUCTION.match(_markdown_line(text))):
            yield "systemd unit action", {unit["unit"]}
            continue
        try:
            for program, *arguments in _command_groups(text):
                if Path(program).name == "sudo" and arguments:
                    program, *arguments = arguments
                if Path(program).name == "systemctl":
                    if units := _systemctl_units(arguments):
                        yield "systemctl action", units
                elif script := _script_path(program, arguments, shell or verb is not None or code is not None):
                    yield "script execution", {script}
        except ValueError:
            # An unclosed shell quote does not describe a complete invocation.
            continue


def _logical_lines(block):
    pending = ""
    previous = 0
    for number, line in block:
        if not pending or number != previous + 1:
            start, pending = number, ""
        text = pending + line.strip()
        if text.endswith("\\"):
            pending = text[:-1] + " "
        else:
            yield start, text
            pending = ""
        previous = number


def _generated_result_contract(lines):
    marker = "## Worker result record (generated by `worker-records.py schema --format md`)"
    if marker not in lines.source:
        return range(0)
    # Deferred for worker_records.py -> worker_brief.py -> worker_records.py.
    from .worker_records import result_schema_markdown

    schema = result_schema_markdown().rstrip()
    if not schema.startswith(marker) or (offset := lines.source.find(schema)) == -1:
        return range(0)
    start = lines.source.count("\n", 0, offset) + 1
    return range(start, start + schema.count("\n") + 1)


def _instruction_lines(lines, declaration):
    contract = _generated_result_contract(lines)
    for number, line in _logical_lines(lines.prose):
        if number not in contract:
            yield f"line {number}", line, False
    for body in lines.shell_fences:
        for number, line in _logical_lines(body):
            if number not in contract:
                yield f"line {number}", line, True
    if declaration is not None:
        for field in ("objective", "authority", "recovery", "stop_rules"):
            for _, line in _logical_lines(enumerate(declaration[field].splitlines(), 1)):
                yield field, line, False
        for index, check in enumerate(declaration["done_checks"]):
            for _, line in _logical_lines(enumerate(check.splitlines(), 1)):
                yield f"done_checks[{index}]", line, False


def _side_effect_issues(lines, declaration=None):
    if _manual_steps_present(lines):
        return []
    units, scripts = _listed_steps(lines)
    for location, line, shell in _instruction_lines(lines, declaration):
        for action, targets in _line_actions(line, shell=shell):
            listed = scripts if action == "script execution" else units
            if targets - listed:
                return [f"{location}: {action} {INSPECTION_REQUIRED}"]
    return []


def brief_issues(content, assignment=None):
    """Parse a brief and, when given, compare it with its assignment record."""
    declaration, issues = parse(content)
    issues.extend(_side_effect_issues(BriefLines(content), declaration))
    if declaration is not None and assignment is not None:
        issues.extend(assignment_issues(declaration, assignment))
    return declaration, issues


def assignment_from_job(job):
    """Project a prepared managed job onto the fields its brief must match."""
    identity = job.get("worker_result") or {"task_id": job["job_id"], "assignment_revision": 1}
    return {
        "task_id": identity["task_id"],
        "assignment_revision": identity["assignment_revision"],
        "worker_mode": job["worker_mode"],
        "cwd": job["cwd"],
        # The helper assigns each managed attempt's output directory at launch.
        "output_directory": MANAGED_OUTPUT,
        "repository_worktree": (job.get("repository_worktree") or
                                ({**job["repository_checkout"], "repo_root": job["repository_checkout"]["path"]}
                                 if "repository_checkout" in job else None)),
        "candidate_branch": job.get("candidate_branch"),
        "editable_paths": job["editable_paths"],
        "protected_paths": job["protected_paths"],
    }


def requires_declaration(job):
    """Only an explicit structured_brief opt-in requires a declaration."""
    return job.get("structured_brief") is True


def job_brief_errors(job):
    """Check inspected steps and match any structured declaration to the job."""
    if "review_of" in job:
        return []
    required = requires_declaration(job)
    content = job.get("task", "")
    if not required and not is_structured_brief(content):
        return _side_effect_issues(BriefLines(content))
    declaration, issues = brief_issues(content, assignment_from_job(job))
    if declaration is None and required:
        issues.append("the assignment requires a structured brief (structured_brief=true); "
                      "prose task text cannot satisfy it")
    return issues
