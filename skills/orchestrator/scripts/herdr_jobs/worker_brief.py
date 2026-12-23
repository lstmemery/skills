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
# Clause boundaries in prose, tried in this order at each position. A reset
# ("but", "then") starts an independent instruction; a continuation ("and",
# "or") inherits the previous clause's negation or descriptive voice; a
# sentence or fresh boundary (comma, colon, dash) starts a new clause that a
# bare inline-code item joins only after an execution verb. A comma is told
# apart from a colon or dash because only a comma continues a negated verb
# series ("Do not start, stop or restart X"; not "Do not edit it: restart X").
CLAUSE_BOUNDARY = re.compile(
    r"(?P<reset>(?:[,;.]\s+|\s+)(?:but|then|and then|after that)\s+)"
    r"|(?P<cont>,?\s+(?:and|or|&|and/or)\s+)"
    r"|(?P<sentence>[.!?;]+[)\"'*_]*(?:\s+|$))"
    r"|(?P<comma>,\s+)"
    r"|(?P<fresh>:\s+|\s+[-–—]{1,2}\s+)",
    re.IGNORECASE,
)
INSTRUCTION_PREFIX = re.compile(
    r"^[\s(\[*_]*(?:(?:please|then|also|and|or|now|next|first|finally|afterwards?|just|so|again"
    r"|go ahead and|feel free to|be sure to|make sure to|remember to"
    r"|you (?:may|must|should|can|will|need to|are (?:authorized|allowed|permitted|cleared) to)"
    r"|use\s+`?(?:sudo\s+)?systemctl`?\s+to)[\s,*_]+)*",
    re.IGNORECASE,
)
NEGATION = re.compile(
    r"^(?:never|not|no|don'?t|do not|must not|mustn'?t|should not|shouldn'?t|may not|cannot|can'?t"
    r"|avoid|without|neither|nor|under no)\b",
    re.IGNORECASE,
)
# A clause written in the descriptive voice ("systemd can restart ...") makes an
# "and ..." continuation descriptive too.
DESCRIPTIVE = re.compile(
    r"\b(?:can|could|will|would|may|might|shall|should|does|did|is|are|was|were|has|have|had|been|being)\b",
    re.IGNORECASE,
)
EXECUTION_VERB = r"(?:re-?run|run|execute|invoke|launch|trigger)"
EXECUTION_PREFIX = re.compile(r"^" + EXECUTION_VERB + r"[*_]*(?:\s+|:\s*)", re.IGNORECASE)
# Imperatives that apply a command given in inline code ("Apply the change with `systemctl ...`").
APPLY_PREFIX = re.compile(r"^(?:apply|use|issue|perform|do)\b", re.IGNORECASE)
SCRIPT_INSTRUCTION = re.compile(r"^(?P<phrase>(?:the|a|this)\s+(?:[\w-]+\s+)*script)\b", re.IGNORECASE)
SCRIPT_INTERPRETER = re.compile(r"(?:ba|da|z|fi|k)?sh|python(?:[23](?:\.\d+)?)?|perl|ruby|node|source|\.")
SCRIPT_SUFFIXES = frozenset((".sh", ".bash", ".zsh", ".fish", ".py", ".pl", ".rb", ".js", ".mjs"))
# Files that hold text or data; naming one by a relative path in prose runs nothing.
DATA_SUFFIXES = frozenset((".md", ".txt", ".json", ".jsonl", ".toml", ".yaml", ".yml", ".csv", ".tsv", ".html",
                           ".css", ".pdf", ".png", ".svg", ".log", ".ini", ".cfg", ".conf", ".diff", ".patch",
                           ".tex", ".lock"))
# A script in done_checks needs no inspected steps when its file name has one of these
# as a whole word. Words end at a separator, a digit or a capital ("runTests2.sh").
CHECK_WORDS = frozenset(("test", "tests", "check", "lint"))
FILE_NAME = re.compile(r"[A-Za-z0-9._-]+")
FILE_NAME_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
QUOTED_WORD = re.compile(r"([`'\"])(\S+?)\1")
# Where a command can start inside another command's arguments or after prose
# ("run-tests.sh, then bash deploy"). A dot at the start of a command sources a file,
# and "and /srv/app is unchanged" only describes a path.
ARGUMENT_COMMAND = re.compile(r"[`'\"\\]|\s[-\u2013\u2014]{1,2}(?=\s)"
                              r"|(?:(?<=[^\s;&|(])(?<![\s(=][`'\"])[.,:]|(?<!\S)(?:and|or|then|after|before))(?=\s)"
                              r"(?!\s+\S+\s+(?:is|are|was|were|has|have|stays?|remains?)\b)"
                              r"|(?<!\S)(?=(?:\S*/)?(?:systemctl|service)\s)")
# Executables invoked by path from these directories are system binaries, not scripts.
SYSTEM_BIN_DIRS = ("/bin/", "/sbin/", "/usr/bin/", "/usr/sbin/")
SHELL_FENCES = frozenset(("", "bash", "sh", "shell", "zsh", "fish", "console"))
SHELL_SEPARATORS = frozenset((";", "&&", "||", "|", "&", "(", ")"))
SHELL_NAMES = frozenset(("sh", "bash", "dash", "zsh", "ksh", "fish"))
# Leading words that precede a command without changing what it runs.
SHELL_KEYWORDS = frozenset(("if", "then", "else", "elif", "do", "while", "until", "!", "{", "}",
                            "fi", "done", "esac"))
# Compound-command headers whose remaining words are data, not a command.
SHELL_HEADERS = frozenset(("for", "case", "select", "function"))
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.DOTALL)
# Command wrappers and their options that take a separate value. A wrapper runs
# the command that follows its options (and, for timeout, its duration).
COMMAND_WRAPPERS = {
    "sudo": frozenset(("-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-T", "-U", "-R", "--user",
                       "--group", "--host", "--prompt", "--chdir", "--role", "--type", "--other-user",
                       "--close-from", "--command-timeout", "--chroot")),
    "doas": frozenset(("-u", "-C")),
    "run0": frozenset(("-u", "--user", "-g", "--group", "-D", "--chdir", "--unit", "--property",
                       "--description", "--slice", "--setenv", "--nice", "--machine", "--background")),
    "pkexec": frozenset(("--user",)),
    "env": frozenset(("-u", "--unset", "-C", "--chdir")),
    "nohup": frozenset(),
    "setsid": frozenset(),
    "nice": frozenset(("-n", "--adjustment")),
    "ionice": frozenset(("-c", "--class", "-n", "--classdata")),
    "stdbuf": frozenset(("-i", "-o", "-e", "--input", "--output", "--error")),
    "time": frozenset(("-f", "--format", "-o", "--output")),
    "command": frozenset(),
    "exec": frozenset(("-a",)),
    "timeout": frozenset(("-s", "--signal", "-k", "--kill-after")),
    "xargs": frozenset(("-a", "--arg-file", "-d", "--delimiter", "-E", "-e", "-I", "-i", "-L", "-l",
                        "-n", "--max-args", "-P", "--max-procs", "-s", "--max-chars")),
    "systemd-run": frozenset(("-u", "--unit", "-p", "--property", "-E", "--setenv", "--description",
                              "--slice", "-H", "--host", "-M", "--machine", "--uid", "--gid", "--nice",
                              "--working-directory", "--on-active", "--on-boot", "--on-startup",
                              "--on-unit-active", "--on-unit-inactive", "--on-calendar",
                              "--timer-property", "--path-property", "--socket-property",
                              "--service-type")),
}
# Programs that run a command given in their arguments and also do work of their own.
FIND_EXEC_OPTIONS = frozenset(("-exec", "-execdir", "-ok", "-okdir"))
WATCH_OPTIONS_WITH_VALUES = frozenset(("-n", "--interval", "-q", "--equexit", "-s", "--shotsdir"))
GIT_OPTIONS_WITH_VALUES = frozenset(("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path",
                                     "--super-prefix", "--config-env", "--attr-source"))
# Git settings whose value is a command. core.hooksPath names a directory and is not read.
GIT_COMMAND_KEY = re.compile(
    r"core\.(?:pager|editor|sshcommand|askpass|fsmonitor|gitproxy)|pager\..+|sequence\.editor|alias\..+"
    r"|diff\.external|diff\..+\.(?:command|textconv)|(?:difftool|mergetool|browser|man)\..+\.cmd"
    r"|merge\..+\.driver|filter\..+\.(?:clean|smudge|process)|credential\.(?:.+\.)?helper"
    r"|gpg\.(?:.+\.)?program|interactive\.difffilter|trailer\..+\.(?:cmd|command)"
    r"|remote\..+\.(?:uploadpack|receivepack)|uploadpack\.packobjectshook", re.IGNORECASE)
GIT_REBASE_EXEC = re.compile(r"--exec(?:=(.*))?|-[ikfrvqnm]*x(.*)", re.DOTALL)
# Wrappers whose command follows a fixed operand: lock file (flock), container
# (pct exec VMID, lxc-attach -n NAME) or a "run" subcommand (uv, poetry, pipenv).
FLOCK_OPTIONS_WITH_VALUES = frozenset(("-w", "--timeout", "-E", "--conflict-exit-code"))
LXC_ATTACH_OPTIONS_WITH_VALUES = frozenset(("-n", "--name", "-P", "--lxcpath", "-s", "--namespaces",
                                            "-v", "--set-var", "-u", "--uid", "-g", "--gid", "-f",
                                            "--rcfile", "-e", "--elevated-privileges"))
RUN_SUBCOMMAND_OPTIONS_WITH_VALUES = frozenset((
    "--with", "--with-requirements", "--python", "-p", "--project", "--directory", "--extra",
    "--group", "--env-file", "--package", "--index", "--index-url", "-C",
))
# docker/podman exec [opts] CONTAINER CMD, nsenter [opts] [--] CMD, chroot [opts] ROOT CMD.
CONTAINER_EXEC_OPTIONS_WITH_VALUES = frozenset(("-e", "--env", "--env-file", "-u", "--user", "-w",
                                                "--workdir", "--detach-keys"))
NSENTER_OPTIONS_WITH_VALUES = frozenset(("-t", "--target", "-S", "--setuid", "-G", "--setgid",
                                         "-r", "--root", "-w", "--wd"))
CHROOT_OPTIONS_WITH_VALUES = frozenset(("--userspec", "--groups"))
# qm guest exec VMID [--timeout N] [--synchronous 0|1] [--pass-stdin 0|1] [--] CMD.
QM_GUEST_EXEC_OPTIONS_WITH_VALUES = frozenset(("--timeout", "--synchronous", "--pass-stdin"))
# docker/podman compose [global opts] exec|run [opts] SERVICE CMD (also docker-compose/podman-compose).
COMPOSE_GLOBAL_OPTIONS_WITH_VALUES = frozenset(("-f", "--file", "-p", "--project-name", "--profile",
                                                "--env-file", "--project-directory", "--ansi", "--progress",
                                                "--parallel"))
COMPOSE_EXEC_OPTIONS_WITH_VALUES = frozenset(("-e", "--env", "-u", "--user", "-w", "--workdir", "--index"))
COMPOSE_RUN_OPTIONS_WITH_VALUES = frozenset((
    "-e", "--env", "--env-from-file", "--entrypoint", "--name", "-u", "--user", "-w", "--workdir", "-v",
    "--volume", "-p", "--publish", "-l", "--label", "--cap-add", "--cap-drop", "--pull",
))
# machinectl [opts] shell [opts] [USER@]NAME [PATH [ARGS...]].
MACHINECTL_OPTIONS_WITH_VALUES = frozenset(("-M", "--machine", "-H", "--host", "--uid", "-E", "--setenv",
                                            "-p", "--property"))
# su and runuser take a shell command string with -c, like sh -c.
SU_OPTIONS_WITH_VALUES = frozenset(("-u", "--user", "-g", "--group", "-G", "--supp-group", "-s",
                                    "--shell", "-w", "--whitelist-environment"))
# sysvinit-style "service NAME ACTION" runs systemctl ACTION NAME.service.
SERVICE_ACTIONS = frozenset(("start", "restart", "reload", "force-reload", "try-restart", "condrestart"))
SSH_OPTIONS_WITH_VALUES = frozenset(("-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L",
                                     "-l", "-m", "-O", "-o", "-p", "-Q", "-R", "-S", "-W", "-w"))
# Programs that print, search or page their arguments; a "--" among them ends
# options, it does not introduce a command.
NON_EXECUTING = frozenset(("echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "git", "man", "info",
                           "cat", "less", "more", "head", "tail", "sed", "awk", "jq", "tee", "wc"))
SHELL_OPTIONS_WITH_VALUES = frozenset(("-o", "+o", "-O", "+O", "--rcfile", "--init-file"))
MAX_COMMAND_DEPTH = 4
SYSTEMCTL_ACTIONS = frozenset((
    "start", "restart", "enable", "reenable", "reload-or-restart", "try-restart",
    "try-reload-or-restart", "condrestart", "force-reload", "isolate", "preset",
))
SYSTEMCTL_OPTIONS_WITH_VALUES = frozenset((
    "-H", "--host", "-M", "--machine", "-p", "--property", "-t", "--type", "--state",
    "--root", "--image", "--job-mode", "-n", "--lines", "-o", "--output", "-s", "--signal",
    "--kill-whom", "--what", "--when", "--timestamp", "--check-inhibitors", "--preset-mode",
))
UNIT_NAME = re.compile(r"[A-Za-z0-9_.@:\\-]+")
UNIT_SUFFIXES = frozenset((
    "automount", "device", "mount", "path", "scope", "service", "slice", "socket", "swap", "target", "timer",
))
UNIT_SUFFIX_PATTERN = "|".join(sorted(UNIT_SUFFIXES))
UNIT_VERBS = (r"(?:re-?start|start|re-?enable|enable|reload-or-restart|try-restart"
              r"|try-reload-or-restart|force-reload|bounce|kick\s+off)")
UNIT_DETERMINER = r"(?:the\s+|a\s+|both\s+|all\s+|each\s+of\s+)?"
# Words that end a multiword unit phrase ("the nginx service") without being part of it.
PHRASE_STOP = r"(?:of|on|in|for|with|about|from|to|by|after|before|when|if|that|which|and|or|then|but)"
UNIT_INSTRUCTION = re.compile(
    r"^" + UNIT_VERBS + r"\s+(?:up\s+)?(?:"
    + UNIT_DETERMINER + r"(?:systemd\s+|user\s+)*(?P<unit>[\w.@:-]+\.(?:" + UNIT_SUFFIX_PATTERN
    + r"))(?=[\s.,;:!?)]|$)"
    r"|(?P<phrase>" + UNIT_DETERMINER + r"(?:(?!" + PHRASE_STOP + r"\b)[\w@.-]+\s+){0,4}"
    r"(?:service|unit|timer|daemon)s?)\b"
    r"(?=\s*(?:[.,;:!?)]|$)|\s+(?:now|again|afterwards|after|once|when|if|on|in|with|for|to|then|so"
    r"|before|first|immediately|manually|via|using|and|or)\b))",
    re.IGNORECASE,
)
UNIT_OPERAND = re.compile(r"[\w.@:-]+\.(?:" + UNIT_SUFFIX_PATTERN + r")\.?", re.IGNORECASE)
PHRASE_FILLER = frozenset(("the", "a", "an", "this", "both", "all", "each", "of", "and", "or", "systemd",
                           "user", "service", "services", "unit", "units", "timer", "timers", "daemon",
                           "daemons", "script"))
# "Restart the backup" + "and cleanup services": a unit verb whose object is
# completed by a plural noun in the following "and" clause.
UNIT_PENDING = re.compile(r"^" + UNIT_VERBS + r"\s+" + UNIT_DETERMINER + r"([\w@.-]+)\s*$", re.IGNORECASE)
PHRASE_TAIL = re.compile(r"^(?:the\s+)?(?:[\w@.-]+\s+){0,3}(?:service|unit|timer|daemon)s\b", re.IGNORECASE)
UNIT_STEPS_MARKER = "unit-steps output v1"
UNIT_STEPS_HEADER = re.compile(r"Unit steps: (\S+)")
EXEC_STEP = re.compile(r"Exec(?:Condition|Start(?:Pre|Post)?|Reload|Stop(?:Post)?)\s*=\s*\S")
SCRIPT_HEADER = re.compile(r"Script (/.*):")
SCRIPT_STEP = re.compile(r"[0-9]+:\s*\S")
# Unit-steps output lines below the header are either indented or a directive.
LISTING_DIRECTIVE = re.compile(r"[A-Za-z][\w-]*\s*[=:]")
STEPS_INSPECTED = re.compile(r"steps inspected\s*:?\s*(.*)", re.IGNORECASE)
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|[0-9]{1,9}[.)])\s+")
# Inspected-steps text that names nothing that was inspected.
PLACEHOLDER_STEPS = frozenset((
    "", "none", "n/a", "na", "tbd", "todo", "pending", "nothing", "skip", "skipped", "yes", "no",
    "done", "ok", "okay", "checked", "inspected", "verified", "not applicable", "not inspected",
    "see above", "see below", "same as above", "x", "-", "...",
))
# A body whose first word is one of these is a placeholder ("none for deploy.sh yet").
PLACEHOLDER_FIRST_WORDS = frozenset(("none", "n/a", "na", "tbd", "todo", "pending", "nothing", "skip",
                                     "skipped", "later", "unknown"))
# The last clause of a colon lead-in that forbids running what follows: a negation
# directly governing an execution verb, or a "forbidden ..." label.
# The negated verb must govern the list itself and end the lead-in: "Do not run
# any of these:" qualifies, "Never use sudo for the following:" and "Do not run
# these as root:" do not.
PROHIBITION_CLAUSE = re.compile(
    r"^(?:(?:never|do not|don'?t|must not|mustn'?t|should not|shouldn'?t|may not|cannot|can'?t)\s+(?:ever\s+)?"
    r"(?:" + EXECUTION_VERB + r"|start|restart|enable|type)\s+(?:any\s+of\s+)?(?:these|this|the\s+following|them)"
    r"(?:\s+(?:commands?|units?|scripts?))?\s*$"
    r"|(?:forbidden|prohibited|disallowed|banned|off-limits)\b)",
    re.IGNORECASE,
)
# Phrases that negate hesitation, not the action ("Do not forget to run these:").
NOT_A_PROHIBITION = re.compile(r"\b(?:forget|hesitate|fail|neglect|skip|wait)\s+to\b", re.IGNORECASE)
# A negated hesitation at the start of a clause ("Don't hesitate to restart X",
# "No need to wait"); the rest of the clause is read as an ordinary instruction.
HESITATION = re.compile(
    r"^(?:do not|don'?t|never|no need to)\s+(?:forget|hesitate|fail|neglect|wait|delay)(?:\s+to)?\b[\s,]*",
    re.IGNORECASE,
)
# A negated clause that ends in a verb starts a verb list the negation spans
# ("Do not start, stop, enable or restart X"); "Without delay, restart X" does not.
NEGATED_VERB_END = re.compile(
    r"\b(?:re-?start|start|stop|reload|re-?enable|enable|disable|mask|run|execute|invoke)\s*$", re.IGNORECASE)
# A negation that governs a verb directly ("Do not edit the config, restart, or enable
# any unit"; "You must not ..." leaves "not ..."): a bare unit or execution verb after
# its clause joins the negated list. "Without delay, ..." and "No ..." do not.
STRICT_NEGATION = re.compile(
    r"^(?:never|not|do not|don'?t|must not|mustn'?t|should not|shouldn'?t|may not|cannot|can'?t)\b",
    re.IGNORECASE)
# Verbs that open each clause of a negated series closed by "or" ("Do not edit any
# live file, run sync-context.sh, or start sessions"; "Do not install, link,
# enable or start any unit").
SERIES_VERB = re.compile(
    r"(?:re-?start|start|stop|reload|re-?enable|enable|disable|mask|run|execute|invoke|install|uninstall"
    r"|link|unlink|edit|modify|write|touch|delete|remove|push|merge|commit|deploy)\b", re.IGNORECASE)
OR_CONTINUATION = re.compile(r"\bor\b", re.IGNORECASE)
# ", and" after the closing "or" of a negated list starts a new instruction
# ("Never push, merge, or deploy, and restart X").
COMMA_AND = re.compile(r",\s+(?:and|&)\s", re.IGNORECASE)
# "..., and start no service" goes on forbidding; it is not that instruction.
UNIT_NONE = re.compile(UNIT_VERBS + r"\s+no\s", re.IGNORECASE)
# Words after bare inline code that leave it an instruction ("`./deploy.sh --apply` now.").
TRAILING_ADVERB = re.compile(
    r"(?:(?:\s+|,\s*)(?:right\s+(?:now|away)|once\s+more|now|first|next|last|afterwards?|again|once|twice|too"
    r"|also|immediately|please))+", re.IGNORECASE)
# An unquoted relative path that opens a clause, and the text after it.
RELATIVE_PATH = re.compile(r"(\.\.?/\S*)\s*(.*)", re.DOTALL)
# Words after a listed path that say something about it and are not its arguments.
PATH_QUALIFIER = re.compile(r"\(|(?:for|in|of|on|against|that|which|versus|vs)\b", re.IGNORECASE)
PATH_WORD = re.compile(r"[`'\"(\[]*(?:~|\.{1,2})?/")
EXAMPLE_END = re.compile(r"(?:\be\.g|\bi\.e|\bsuch as|\bfor example)\.?\s*$", re.IGNORECASE)
# A sentence opener whose comma introduces an instruction, not the next item of a list.
SUBORDINATE = re.compile(r"(?:if|when|once|after|before|unless|until|while|as|in|inside|from|cd|go|change|switch)\b",
                         re.IGNORECASE)
# A clause that is a single bare verb, as in the list "do not start, stop, enable or restart X".
BARE_VERB = re.compile(r"[A-Za-z][\w-]*")
# The last clause of a colon lead-in that asks the worker to run what follows.
EXECUTION_LEAD = re.compile(r"^(?:" + EXECUTION_VERB + r"|" + UNIT_VERBS + r")\b", re.IGNORECASE)
SCRIPT_ACTION = "script execution"
WRAPPED_ACTION = "wrapped command"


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
        # Opening line number -> body line numbers of each non-declaration fence.
        self.fence_bodies = {}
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
            self.fence_bodies[fence["line"]] = [number for number, _ in fence["body"]]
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


class Phrase(str):
    """A target named only in prose ("the nginx service", "the deploy script")."""

    def words(self):
        found = [word.lower() for word in re.findall(r"[\w@.-]+", self)]
        words = [word for word in found if word not in PHRASE_FILLER]
        return set(words) | ({"-".join(words)} if len(words) > 1 else set())


class Unread(str):
    """A command that another program runs and the brief does not show."""


def _unit_name(argument):
    name = Path(argument).name
    if not UNIT_NAME.fullmatch(name):
        return None
    return name if name.rpartition(".")[2] in UNIT_SUFFIXES else name + ".service"


def _listings(lines):
    """Return ``(units, scripts, region)`` for pasted unit-steps output.

    A listing starts at its marker line and continues through contiguous lines
    shaped like helper output: the ``Unit steps:`` header, a directive, or an
    indented script line. ``region`` holds those line numbers so the listing is
    read as evidence only, never as commands to run.
    """
    units, scripts, region = set(), set(), set()
    for block in (lines.prose, lines.other_fenced):
        previous_number, previous_line = 0, ""
        active, indent = False, ""
        unit = script = None
        for number, raw in block:
            line = raw.strip()
            body = raw[len(indent):] if raw.startswith(indent) else raw.lstrip()
            if line == UNIT_STEPS_MARKER:
                active, indent = True, raw[:len(raw) - len(raw.lstrip())]
                unit = script = None
                region.add(number)
            elif (active and number == previous_number + 1 and line and not HEADING.match(line)
                  and (body[:1].isspace() or LISTING_DIRECTIVE.match(body)
                       or (previous_line == UNIT_STEPS_MARKER and UNIT_STEPS_HEADER.fullmatch(line)))):
                region.add(number)
                if previous_line == UNIT_STEPS_MARKER and (header := UNIT_STEPS_HEADER.fullmatch(line)):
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
            else:
                active, unit, script = False, None, None
            previous_number, previous_line = number, line
    return units, scripts, region


def _inspected_sections(lines):
    """Return ``(bodies, placeholders)`` for 'steps inspected' sections.

    A heading section runs to the next heading of the same or a higher level,
    so per-target subheadings stay inside it. A label line
    ('Steps inspected: ...') covers its own text and the lines that continue
    it, or, when the label stands alone, the list or fence that follows it.
    Instruction lines never belong to a section, so an instruction cannot name
    its own targets as inspected. A body that names nothing ('none', 'TBD', an
    empty label, a short body such as 'none for deploy.sh yet') is reported by
    line number in ``placeholders`` and covers no target.
    """
    numbered = sorted(lines.prose + lines.other_fenced)
    fenced = {number for number, _ in lines.other_fenced}
    # Every line the brief asks the worker to run, shell fences included.
    instructions = {int(location[5:]) for location, line, shell in _instruction_lines(lines, None)
                    if any(True for _ in _line_actions(line, shell=shell))}

    def instruction(number, step):
        return number in instructions

    bodies, placeholders = [], []
    for index, (number, raw) in enumerate(numbered):
        if number in fenced:
            continue
        text = _markdown_line(raw).strip()
        heading = HEADING.match(text)
        label = _markdown_line(heading[2]).strip() if heading else text
        match = STEPS_INSPECTED.fullmatch(label)
        if not match or (not heading and not re.match(r"steps inspected\s*:", label, re.IGNORECASE)):
            continue
        body = [match[1]]
        following = numbered[index + 1:]
        if heading:
            level = len(heading[1])
            for next_number, step in following:
                nested = next_number not in fenced and HEADING.match(_markdown_line(step).strip())
                if nested and len(nested[1]) <= level:
                    break
                if not instruction(next_number, step):
                    body.append(step)
        elif match[1].strip():
            previous = number
            for next_number, step in following:
                if (next_number != previous + 1 or not step.strip() or HEADING.match(step.strip())
                        or instruction(next_number, step)):
                    break
                body.append(step)
                previous = next_number
        else:
            # Only a list, an indented block or a fence may follow after a blank
            # line; a paragraph counts only when it directly continues the label.
            previous = number
            for next_number, step in following:
                if not step.strip():
                    continue
                listed = LIST_ITEM.match(step) or step[:1].isspace() or next_number in fenced
                continues = next_number == previous + 1
                if (HEADING.match(step.strip()) or not (listed or continues)
                        or instruction(next_number, step)):
                    break
                body.append(step)
                previous = next_number
        joined = "\n".join(body)
        # List markers are dropped line by line, so "- TBD for deploy.sh ..." under an
        # empty label starts with its placeholder word, not with "-".
        words = re.findall(r"[\w./~@-]+", "\n".join(
            _markdown_line(part) for part in joined.splitlines()).lower())
        # A placeholder first word always marks a placeholder ("TBD: will paste
        # ..."), except that "none"/"nothing" may begin a real sentence ("none of
        # deploy.sh's steps touch the network; it runs ..."), so only a short such
        # body ("none for deploy.sh yet") is a placeholder.
        first = words[0].strip(".,;:") if words else ""
        short = len(words) <= 5 or words[1].strip(".,;:") in ("for", "yet", "so", "-", "")
        if (len(words) < 2 or " ".join(words).strip(" .") in PLACEHOLDER_STEPS
                or (first in PLACEHOLDER_FIRST_WORDS and (first not in ("none", "nothing") or short))):
            placeholders.append(number)
        else:
            bodies.append(joined)
    return bodies, placeholders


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
    if positional and positional[0] in SYSTEMCTL_ACTIONS:
        # A unit given by a variable or read from input cannot match a listing.
        return {_unit_name(word.rstrip(".,")) for word in positional[1:]} or {None}
    return set()


def _script_path(program, arguments, explicit):
    path = Path(program)
    name = program if program == "." else path.name
    if program.startswith(("./", "../")) or (
            explicit and (path.suffix in SCRIPT_SUFFIXES or "scripts" in path.parts[:-1])):
        return program
    if not SCRIPT_INTERPRETER.fullmatch(name):
        # An explicitly invoked path outside the system binary directories is a
        # script or local program, with or without a suffix.
        if explicit and ("/" in program or program.startswith("~")) and not program.startswith(SYSTEM_BIN_DIRS):
            return program
        return None
    for word in arguments:
        if word in ("-c", "-m", "-n", "--noexec", "-"):
            return None
        if not word.startswith("-"):
            return word if explicit or "/" in word or Path(word).suffix in SCRIPT_SUFFIXES else None
    return None


def _command_groups(text, shell_syntax=True):
    """Yield ``(words, piped)`` per command; ``piped`` when a pipe feeds its input."""
    punctuation = ";&|()" if shell_syntax else ";&|"
    lexer = shlex.shlex(text, posix=True, punctuation_chars=punctuation)
    lexer.whitespace_split = True
    words, piped = [], False
    for word in lexer:
        if word in SHELL_SEPARATORS or (shell_syntax and set(word) <= set(punctuation)):
            if words:
                yield words, piped
            # A subshell after a pipe ("| (sh)") still reads the pipe.
            piped = word in ("|", "|&", "|(") or (piped and not words and word == "(")
            words = []
        else:
            words.append(word)
    if words:
        yield words, piped


def _skip_options(words, with_values):
    index = 0
    while index < len(words):
        word = words[index]
        if word == "--":
            return words[index + 1:]
        if not word.startswith("-") or word == "-":
            break
        index += 2 if word in with_values else 1
    return words[index:]


def _unwrap(words):
    """Return ``(command, payload)`` after shell keywords, assignments and wrappers.

    ``payload`` is a nested command string (an ssh remote command, the
    ``-c`` string of su, runuser or flock, or ``env -S``) that is checked as a
    command line of its own. ``pct exec VMID``, ``qm guest exec VMID``,
    ``lxc-attach [-n] NAME``, ``docker``/``podman exec CONTAINER``,
    ``docker compose exec|run SERVICE``, ``machinectl shell NAME``, ``nsenter``,
    ``chroot ROOT``,
    ``runuser -u USER``, ``flock FILE`` and ``uv``/``poetry``/``pipenv run`` are
    stripped like the option-only wrappers.
    """
    while words:
        first = words[0]
        name = Path(first).name
        if first in SHELL_HEADERS:
            return [], None
        if first in SHELL_KEYWORDS or ASSIGNMENT.fullmatch(first):
            words = words[1:]
        elif name == "ssh":
            remote = _skip_options(words[1:], SSH_OPTIONS_WITH_VALUES)[1:]
            if remote[:1] == ["--"]:
                remote = remote[1:]
            return [], " ".join(remote) or None
        elif name in ("su", "runuser") and (command := _command_option(words[1:])) is not None:
            return [], command
        elif name == "su":
            return [], None
        elif name == "runuser":
            words = _skip_options(words[1:], SU_OPTIONS_WITH_VALUES)
        elif name == "pct":
            if words[1:2] != ["exec"]:
                return [], None
            words = words[3:]
            if words[:1] == ["--"]:
                words = words[1:]
        elif name == "lxc-attach":
            words = _skip_options(words[1:], LXC_ATTACH_OPTIONS_WITH_VALUES)
            if words and "--" in words:
                # A positional container name ("lxc-attach 114 -- CMD").
                words = words[words.index("--") + 1:]
        elif name == "qm":
            if words[1:3] != ["guest", "exec"]:
                return [], None
            words = _skip_options(words[4:], QM_GUEST_EXEC_OPTIONS_WITH_VALUES)
            if words[:1] == ["--"]:
                words = words[1:]
        elif ((name in ("docker", "podman") and words[1:2] == ["compose"])
              or name in ("docker-compose", "podman-compose")):
            rest = _skip_options(words[2 if words[1:2] == ["compose"] else 1:],
                                 COMPOSE_GLOBAL_OPTIONS_WITH_VALUES)
            if rest[:1] == ["run"]:
                words = _compose_run_command(rest[1:])
            elif rest[:1] == ["exec"]:
                words = _skip_options(rest[1:], COMPOSE_EXEC_OPTIONS_WITH_VALUES)[1:]
            else:
                return [], None
        elif name in ("docker", "podman"):
            if words[1:2] != ["exec"]:
                return [], None
            words = _skip_options(words[2:], CONTAINER_EXEC_OPTIONS_WITH_VALUES)[1:]
        elif name == "machinectl":
            rest = _skip_options(words[1:], MACHINECTL_OPTIONS_WITH_VALUES)
            if rest[:1] != ["shell"]:
                return [], None
            # Drop the machine operand; the command follows it.
            words = _skip_options(rest[1:], MACHINECTL_OPTIONS_WITH_VALUES)[1:]
        elif name == "nsenter":
            words = _skip_options(words[1:], NSENTER_OPTIONS_WITH_VALUES)
        elif name == "chroot":
            words = _skip_options(words[1:], CHROOT_OPTIONS_WITH_VALUES)[1:]
        elif name == "flock":
            if (command := _command_option(words[1:])) is not None:
                return [], command
            words = _skip_options(words[1:], FLOCK_OPTIONS_WITH_VALUES)[1:]
        elif name in ("uv", "poetry", "pipenv"):
            if words[1:2] != ["run"]:
                return [], None
            words = _skip_options(words[2:], RUN_SUBCOMMAND_OPTIONS_WITH_VALUES)
        elif name == "env" and any(word in ("-S", "--split-string") or word.startswith("--split-string=")
                                   for word in words[1:]):
            for index, word in enumerate(words[1:], 1):
                if word.startswith("--split-string="):
                    return [], " ".join([word.partition("=")[2]] + words[index + 1:])
                if word in ("-S", "--split-string"):
                    return [], " ".join(words[index + 1:])
        elif name in COMMAND_WRAPPERS:
            if name == "command" and any(word in ("-v", "-V") for word in words[1:]):
                return [], None
            words = _skip_options(words[1:], COMMAND_WRAPPERS[name])
            if name == "timeout":
                words = words[1:]
        else:
            break
    return words, None


def _compose_run_command(arguments):
    """The words ``compose run [opts] SERVICE CMD`` runs, after any ``--entrypoint``."""
    command = _skip_options(arguments, COMPOSE_RUN_OPTIONS_WITH_VALUES)
    options = arguments[:len(arguments) - len(command)]
    entrypoint = []
    for index, word in enumerate(options):
        if word == "--entrypoint":
            entrypoint = options[index + 1:index + 2]
        elif word.startswith("--entrypoint="):
            entrypoint = [word.partition("=")[2]]
    try:
        entrypoint = shlex.split(" ".join(entrypoint))
    except ValueError:
        pass
    return entrypoint + command[1:]


def _command_option(arguments):
    """The STRING of ``-c STRING``/``--command=STRING`` (su, runuser, flock), else None."""
    for index, word in enumerate(arguments):
        if word == "--":
            return None
        if word in ("-c", "--command"):
            return arguments[index + 1] if index + 1 < len(arguments) else None
        if word.startswith("--command="):
            return word.partition("=")[2]
    return None


def _shell_payload(arguments):
    """The command string of ``sh -c STRING`` (or ``bash -lc``), else None."""
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word in SHELL_OPTIONS_WITH_VALUES:
            index += 2
            continue
        if not word.startswith(("-", "+")) or word in ("-", "--"):
            return None
        if not word.startswith("--") and "c" in word[1:]:
            return arguments[index + 1] if index + 1 < len(arguments) else None
        index += 1
    return None


def _reads_commands_from_input(arguments):
    """Whether a shell with these arguments runs what is piped into it."""
    if _shell_payload(arguments) is not None:
        return False
    words = iter(arguments)
    for word in words:
        if word in ("-n", "--noexec", "--version", "--help"):
            return False
        if word in SHELL_OPTIONS_WITH_VALUES:
            next(words, None)
        elif word in ("-", "/dev/stdin") or re.fullmatch(r"-[A-Za-z]*s[A-Za-z]*", word):
            return True
        elif not word.startswith(("-", "+")):
            # An output redirection is not a script operand ("| sh > log").
            return bool(re.match(r"\d*>", word))
    return True


def _embedded_commands(words):
    """Yield ``(command, label)`` for each command a program takes in its arguments.

    These programs do work of their own, so ``_unwrap`` cannot replace them by
    the command they run: ``find -exec``, ``git -c KEY=COMMAND``, ``git rebase
    --exec``, ``git bisect run``, ``git submodule foreach``, ``watch`` and ``eval``.
    """
    name, arguments = Path(words[0]).name, words[1:]
    if name == "eval":
        yield " ".join(arguments), "passed to eval"
    elif name == "watch":
        yield " ".join(_skip_options(arguments, WATCH_OPTIONS_WITH_VALUES)), "passed to watch"
    elif name == "find" or words[0].startswith("-"):
        # The lexer reads "\;" and "\)" as separators, so the rest of a find command
        # arrives as a group of its own that starts with an option.
        for index, word in enumerate(words):
            if word in FIND_EXEC_OPTIONS:
                end = index + 1
                while end < len(words) and words[end] not in (";", "+") and words[end] not in FIND_EXEC_OPTIONS:
                    end += 1
                yield shlex.join(words[index + 1:end]), f"passed to find {word}"
    elif name == "git":
        yield from _git_commands(arguments)


def _git_commands(arguments):
    while arguments and arguments[0].startswith("-"):
        option, inline, value = arguments[0].partition("=")
        if option in GIT_OPTIONS_WITH_VALUES and not inline:
            value = arguments[1] if len(arguments) > 1 else ""
        key, _, command = value.partition("=")
        if option in ("-c", "--config-env") and GIT_COMMAND_KEY.fullmatch(key):
            label = f"set by git {option} {key}"
            if option == "--config-env":
                command = f"${command}"  # the name of an environment variable
            elif command.startswith("!"):
                command = command[1:]
            elif key.lower().startswith("alias."):
                command = f"git {command}"
            elif key.lower().startswith("credential.") and "/" not in command:
                command = ""  # a helper name such as "store"
            yield command, label
        arguments = arguments[2 if option in GIT_OPTIONS_WITH_VALUES and not inline else 1:]
    if arguments[:1] == ["rebase"]:
        for index, word in enumerate(arguments):
            if match := GIT_REBASE_EXEC.fullmatch(word):
                # The command is attached to the option or is the next word.
                command = match[1] or match[2] or " ".join(arguments[index + 1:index + 2])
                yield command, "passed to git rebase --exec"
    elif arguments[:2] == ["bisect", "run"]:
        yield shlex.join(arguments[2:]), "passed to git bisect run"
    elif arguments[:1] == ["submodule"] and "foreach" in arguments:
        yield (" ".join(_skip_options(arguments[arguments.index("foreach") + 1:], ())),
               "passed to git submodule foreach")


def _embedded_actions(command, label, depth):
    """Actions of one embedded command; a command that cannot be read is itself an action."""
    unread = WRAPPED_ACTION, {Unread(f"a command {label} that the brief does not show")}
    try:
        groups = list(_command_groups(command))
    except ValueError:
        yield unread
        return
    if depth >= MAX_COMMAND_DEPTH:
        if groups:
            yield unread
        return
    for words, _ in groups:
        program = (_unwrap(words)[0] or [""])[0]
        if program == "{}" or (program.startswith(("$", "`")) and "/" not in program):
            yield unread
            break
    yield from _command_actions(command, True, True, depth + 1)


def _command_actions(text, explicit, shell_syntax=True, depth=0, piped_input=False):
    """Yield ``(action, targets)`` for each command in a shell command line.

    ``explicit`` is True for an instruction ('Run ...') or a shell fence, and
    "code" for a bare inline-code item, which names a script only when it has
    arguments or a ./ path. ``piped_input`` is True when a pipe feeds the line.
    """
    if depth > MAX_COMMAND_DEPTH:
        return
    try:
        groups = list(_command_groups(text, shell_syntax))
    except ValueError:
        # An unclosed shell quote does not describe a complete invocation.
        return
    # In unquoted prose "*.py|sh" is a choice and a table row has cells; only a spaced
    # pipe whose last command is the shell is a pipeline.
    pipeline = explicit or (re.search(r"\s\|&?\s", text) and not text.strip().startswith("|")
                            and not text.strip().endswith("|"))
    for index, (words, piped) in enumerate(groups):
        piped = piped or (piped_input and index == 0)
        words, payload = _unwrap(words)
        if payload is not None:
            yield from _command_actions(payload, True, True, depth + 1, piped)
            continue
        if not words:
            continue
        program, *arguments = words
        name = Path(program).name
        if piped and name in SHELL_NAMES and _reads_commands_from_input(arguments):
            if pipeline and (explicit or index == len(groups) - 1):
                yield WRAPPED_ACTION, {Unread(f"a command piped into {name} that the brief does not show")}
            continue
        for command, label in _embedded_commands(words):
            # "Watch" and "eval" are also words of prose; without backticks or an
            # option they count only when a unit action follows.
            loose = (explicit is False and name in ("watch", "eval")
                     and not (arguments and arguments[0].startswith("-")))
            for action in _embedded_actions(command, label, depth):
                if not loose or action[0] not in (SCRIPT_ACTION, WRAPPED_ACTION):
                    yield action
        if name == "systemctl":
            if units := _systemctl_units(arguments):
                yield "systemctl action", units
        elif name == "service" and len(arguments) >= 2 and arguments[1] in SERVICE_ACTIONS:
            yield "systemctl action", {_unit_name(arguments[0])}
        elif name in SHELL_NAMES and (nested := _shell_payload(arguments)) is not None:
            yield from _command_actions(nested, True, True, depth + 1)
        elif explicit == "code" and not arguments:
            # A lone path in inline code ("- `./deploy.sh`") is a file reference.
            continue
        else:
            if script := _script_path(program, arguments, True if explicit == "code" else explicit):
                yield SCRIPT_ACTION, {script}
            if explicit and name not in NON_EXECUTING and "--" in arguments:
                yield from _after_double_dash(arguments, depth)


def _after_double_dash(arguments, depth):
    """Unit actions of the command after a literal ``--`` of an unlisted wrapper.

    ``kubectl exec app -- systemctl restart X``, ``incus exec 114 -- sh -c ...``
    and similar wrappers are not enumerated; what follows their ``--`` is read
    as a command line of its own (systemctl, service, sh -c, sudo, ...). Only
    unit actions are kept: the words after ``--`` of an unknown program are
    often file operands, not a script to run. Callers apply this only to
    executed command text and never to echo/grep-like programs.
    """
    tail = arguments[arguments.index("--") + 1:]
    for action in _command_actions(" ".join(map(shlex.quote, tail)), True, True, depth + 1):
        if action[0] != SCRIPT_ACTION:
            yield action


def _prose_clauses(line):
    """Yield ``(kind, clause, boundary)``.

    ``kind`` is sentence, reset, cont, comma or fresh; ``boundary`` is the text
    that separated the clause from the one before it.
    """
    masked = INLINE_CODE.sub(lambda match: "\0" * len(match.group(0)), line)
    start, kind, boundary = 0, "sentence", ""
    for match in CLAUSE_BOUNDARY.finditer(masked):
        if match.start() == match.end():
            continue
        yield kind, line[start:match.start()], boundary
        start, kind, boundary = match.end(), match.lastgroup, match.group(0)
    yield kind, line[start:], boundary


def _negated_series(clauses):
    """Whether the clauses after a strict negation form a negated series.

    The series runs over comma and continuation clauses through the first
    "or" continuation, and every clause in it starts with an action verb:
    "Do not edit any live file, run sync-context.sh, or start sessions".
    "Do not edit the config, wait, or enable X" is not a series.
    """
    series = []
    for kind, clause, boundary in clauses:
        if kind not in ("comma", "cont"):
            break
        series.append(clause)
        if kind == "cont" and OR_CONTINUATION.search(boundary):
            return all(SERIES_VERB.match(_markdown_line(item.strip())) for item in series)
    return False


def _clause_actions(clause, kind, previous):
    """Return ``(state, actions)`` for one prose clause.

    ``state`` is run (an execution verb), apply (an imperative that applies a
    command given in inline code), unit (a unit verb), reference (a bare
    inline-code item that runs nothing), negated, descriptive or neutral;
    ``previous`` is the state of the clause before it in the same sentence, or
    the state of the lead-in a list item belongs to.
    """
    text = INSTRUCTION_PREFIX.sub("", clause.strip(), count=1).strip()
    if hesitation := HESITATION.match(text):
        text = text[hesitation.end():]
        if not text:
            return "neutral", []
    if NEGATION.match(text):
        return "negated", []
    if verb := EXECUTION_PREFIX.match(text):
        rest = text[verb.end():].strip()
        if script := SCRIPT_INSTRUCTION.match(rest):
            return "run", [(SCRIPT_ACTION, {Phrase(script["phrase"])})]
        if code := INLINE_CODE.match(rest):
            return "run", list(_command_actions(code[2], True))
        return "run", list(_command_actions(rest, True, shell_syntax=False))
    if APPLY_PREFIX.match(text):
        return "apply", [action for span in INLINE_CODE.finditer(text)
                         for action in _command_actions(span[2], True) if action[0] != SCRIPT_ACTION]
    plain = _markdown_line(text).strip(" .")
    if unit := UNIT_INSTRUCTION.match(_markdown_line(text)):
        phrase = unit["phrase"]
        # "Start a timer for 10 minutes" names no unit; "start the timer" may.
        if unit["unit"] or not (re.match(r"a\s", phrase, re.IGNORECASE) and not Phrase(phrase).words()):
            return "unit", [("systemd unit action", {unit["unit"] or Phrase(" ".join(phrase.split()))})]
    if previous == "unit" and UNIT_OPERAND.fullmatch(plain):
        return "unit", [("systemd unit action", {plain.rstrip(".")})]
    if code := INLINE_CODE.match(text):
        after = text[code.end():].rstrip(" .")
        if (after and not TRAILING_ADVERB.fullmatch(after)) or not (
                kind in ("sentence", "reset") or previous in ("run", "apply", "reference")):
            return previous or "neutral", []
        actions = list(_command_actions(code[2], True if previous in ("run", "apply") else "code"))
        if previous == "apply":
            return previous, [action for action in actions if action[0] != SCRIPT_ACTION]
        if previous in (None, "reference") and not actions:
            # A bare reference ("`archive/`, `publish/` ...") opens no run series, but
            # the code items after it are still read as code: one with arguments
            # ("`README.md`, `./deploy.sh --apply`") is a command.
            return "reference", []
        if previous == "reference":
            return "run", actions
        return previous or "run", actions
    actions = list(_command_actions(text, False, shell_syntax=False))
    return ("descriptive" if DESCRIPTIVE.search(text) else "neutral"), actions


def _named_paths(clauses):
    """Map the index of each clause that only names an unquoted ``./x`` or ``../x`` it opens with.

    The path is a name when it is a directory or a text or data file, when a verb
    such as "is" says something about it, or when it is an example: the value is
    True. It is also a name as an item in a list of paths, unless the clause before
    it ran something: the value is False. An option or a shell operator after the
    path always makes it a command, and so do arguments after a listed path
    ("Update x.yaml and ./deploy production").
    """
    opened = [_markdown_line(INSTRUCTION_PREFIX.sub("", clause.strip(), count=1)) for _, clause, _ in clauses]
    paths = [RELATIVE_PATH.match(text) for text in opened]
    # "./x is ...", or "./x and ../y are ...": the sentence is about the paths.
    described = [False] * (len(clauses) + 1)
    for index in range(len(clauses) - 1, -1, -1):
        if match := paths[index]:
            tail = match[2].strip(" .")
            described[index] = (bool(DESCRIPTIVE.match(tail)) if tail else
                                clauses[index + 1:index + 2] != [] and clauses[index + 1][0] in ("comma", "cont")
                                and described[index + 1])
    names, first = {}, 0
    for index, match in enumerate(paths):
        kind = clauses[index][0]
        if kind in ("sentence", "reset"):
            first = index
        if not match or re.search(r"[;&|]|(?:^|\s)-", match[2]):
            continue
        path, rest = match[1].rstrip(".,:;)\"'") or match[1], match[2].strip(" .")
        suffix = Path(path).suffix.lower()
        if (match[1].rstrip(",:;)").endswith("/") or suffix in DATA_SUFFIXES or described[index]
                or (index and EXAMPLE_END.search(opened[index - 1]))):
            names[index] = True
            continue
        if index == first or kind not in ("comma", "cont") or SUBORDINATE.match(opened[first]) or (
                rest and not PATH_QUALIFIER.match(rest)):
            continue
        before = (opened[index - 1].split() or [""])[-1].strip("`,:;)")
        following = clauses[index + 1][0] if index + 1 < len(clauses) else ""
        # "Compare a/x.sh and ./x.sh" lists two files; "Test /srv/app and ./deploy.sh" may not.
        if (Path(before).suffix.lower() in DATA_SUFFIXES | SCRIPT_SUFFIXES
                or (suffix not in SCRIPT_SUFFIXES
                    and (PATH_WORD.match(before)
                         or (not rest and following in ("comma", "cont") and PATH_WORD.match(opened[index + 1]))))):
            names[index] = False
    return names


def _clause_states(line, lead=None):
    """Yield ``(clause, state, actions)`` for each clause of a prose line.

    ``lead`` is the state of a colon lead-in that introduces this line as a
    list item ("Run these scripts in order:").
    """
    clauses = list(_prose_clauses(line))
    previous, pending, negated_tail, negated_head, series = lead, None, "", "", False
    closed, ran, names = False, lead is not None, _named_paths(clauses)
    for index, (kind, clause, boundary) in enumerate(clauses):
        plain = _markdown_line(INSTRUCTION_PREFIX.sub("", clause.strip(), count=1)).strip(" .")
        if index and kind in ("sentence", "reset"):
            if kind == "reset" and (previous == "descriptive" or (
                    previous == "negated" and not re.match(r"[;.]|.*\bbut\b", boundary, re.IGNORECASE))):
                # "It will run `a`, then `b --x`" and "Never run `a`, then `b --x`" still
                # describe or forbid the bare code after "then"; a verb there is read as usual.
                kind = "fresh"
            previous, ran = None, False
        elif (kind == "cont" and previous in ("negated", "descriptive")
              and not (closed and previous == "negated" and COMMA_AND.match(boundary)
                       and not UNIT_NONE.match(plain))):
            if OR_CONTINUATION.search(boundary):
                # A negated series ends at its closing "or" clause ("Never push, merge,
                # or deploy, restart X instead" still asks for the restart).
                series, closed = False, True
            yield clause, previous, []
            continue
        elif (kind == "comma" and previous == "negated"
              and (series or (BARE_VERB.fullmatch(plain)
                              and (NEGATED_VERB_END.search(negated_tail)
                                   or (NEGATED_VERB_END.fullmatch(plain)
                                       and STRICT_NEGATION.match(negated_head)))))):
            # Only a comma continues a negation. "Do not start, stop, enable or restart ...":
            # the negation spans the verb list; "Do not edit the config, restart, or enable
            # any unit" lists verbs after a negated clause with an object; and a series
            # closed by "or" whose clauses all start with an action verb is negated whole.
            negated_tail = plain
            yield clause, previous, []
            continue
        elif kind == "cont" and previous == "pending" and PHRASE_TAIL.match(plain):
            previous = "unit"
            yield clause, previous, [("systemd unit action", {Phrase(f"the {pending} and {plain}")})]
            continue
        closed = False
        if names.get(index, False) or (index in names and not ran):
            # A path between commas ends a negation, as any other item does ("Do not edit
            # x.py, ./a.md, and restart X" asks for the restart).
            if DESCRIPTIVE.search(clause):
                previous = "descriptive"
            elif previous in (None, "negated", "descriptive"):
                previous = "neutral"
            yield clause, previous, []
            continue
        previous, actions = _clause_actions(clause, "fresh" if kind == "comma" else kind, previous)
        # "Run make, ./deploy and ./migrate": "make" needs no listing, but the paths still run.
        ran = ran or bool(actions) or previous in ("run", "apply", "unit")
        negated_tail = negated_head = plain if previous == "negated" else ""
        series = (previous == "negated" and bool(STRICT_NEGATION.match(plain))
                  and _negated_series(clauses[index + 1:]))
        if previous == "neutral" and not actions and (match := UNIT_PENDING.match(plain)):
            previous, pending = "pending", match[1]
        yield clause, previous, actions


def _line_actions(line, *, shell=False):
    """Yield ``(action, targets)`` for one instruction line.

    ``shell`` is True for a shell-fence line, or the state ("run", "unit") of
    the colon lead-in whose list this prose line belongs to.
    """
    if shell is True:
        yield from _command_actions(line.strip().removeprefix("$ "), True)
        return
    if line.lstrip().startswith((">", "#")):
        return
    lead = shell or None
    for _, _, actions in _clause_states(_markdown_line(line, inline=False).strip(), lead):
        yield from actions


def _lead_in(raw):
    """Classify a colon lead-in line as ``(kind, direct)``.

    ``kind`` is "prohibited", "run", "unit", or None; ``direct`` is True when the
    lead-in's last clause itself asks to run what follows ("Execute this on
    pve:"), not only an earlier clause ("Run `find ...` and confirm the output
    is:").

    A lead-in is prohibitive only when no clause authorizes anything and its
    last clause is a negation directly governing an execution verb ("Do not run
    any of these:") or a "forbidden ..." label. "Do not forget to run these:"
    and "Run the following; never use sudo:" are not prohibitions.
    """
    text = _markdown_line(raw).strip().rstrip("*_ ")
    if not text.endswith(":") or HEADING.match(text) or raw.lstrip().startswith(">"):
        return None, False
    states = list(_clause_states(text[:-1].strip()))
    if not states:
        return None, False
    last = INSTRUCTION_PREFIX.sub("", states[-1][0].strip(), count=1).strip()
    authorizing = [state for _, state, actions in states if state in ("run", "apply", "unit") or actions]
    if EXECUTION_LEAD.match(last):
        return ("unit" if re.match(UNIT_VERBS, last, re.IGNORECASE) else "run"), True
    if authorizing:
        return ("unit" if authorizing[-1] == "unit" else "run"), False
    if PROHIBITION_CLAUSE.match(last) and not NOT_A_PROHIBITION.search(text):
        return "prohibited", True
    return None, False


def _lead_regions(lines):
    """Map each line of a list or fence introduced by a colon lead-in to the lead-in's kind.

    A fence belongs to a prohibitive or a direct execution lead-in only, so
    expected output after "... and confirm the output is:" stays text.
    """
    source = lines.source.splitlines()
    regions = {}
    for number, raw in lines.prose:
        kind, direct = _lead_in(raw)
        if kind is None:
            continue
        following = number + 1
        while following <= len(source) and not source[following - 1].strip():
            following += 1
        if following in lines.fence_bodies:
            if direct:
                regions.update(dict.fromkeys(lines.fence_bodies[following], kind))
            continue
        in_list = False
        while following <= len(source):
            line = source[following - 1]
            if not line.strip():
                following += 1
                continue
            if LIST_ITEM.match(line) or (in_list and line[:1].isspace()):
                regions[following] = kind
                in_list = True
                following += 1
                continue
            break
    return regions


def _logical_lines(block, *, shell=False):
    """Join lines continued by a backslash and, in shell text, by a closing pipe."""
    pending = ""
    previous = 0
    for number, line in block:
        if pending and number != previous + 1:
            yield start, pending
            pending = ""
        if not pending:
            start = number
        text = pending + line.strip()
        if text.endswith("\\"):
            pending = text[:-1] + " "
        elif shell and text.endswith("|") and not text.startswith("|") and "#" not in text:
            pending = text + " "
        else:
            yield start, text
            pending = ""
        previous = number
    if pending:
        yield start, pending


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
    """Yield ``(location, line, shell)``; see ``_line_actions`` for ``shell``.

    Generated result contracts, pasted unit-steps listings and lists or fences
    after a prohibitive lead-in are skipped. A list after an execution lead-in
    is read in that lead-in's state, and any fence after it as shell commands.
    """
    regions = _lead_regions(lines)
    skipped = (set(_generated_result_contract(lines)) | _listings(lines)[2]
               | {number for number, kind in regions.items() if kind == "prohibited"})
    for number, line in _logical_lines(lines.prose):
        if number not in skipped:
            yield f"line {number}", line, regions.get(number, False)
    shell_lines = {number for body in lines.shell_fences for number, _ in body}
    fenced = [(number, line) for number, line in lines.other_fenced
              if number in shell_lines or number in regions]
    for number, line in _logical_lines(fenced, shell=True):
        if number not in skipped:
            yield f"line {number}", line, True
    if declaration is not None:
        for field in ("objective", "authority", "recovery", "stop_rules"):
            for _, line in _logical_lines(enumerate(declaration[field].splitlines(), 1)):
                yield field, line, False
        for index, check in enumerate(declaration["done_checks"]):
            for _, line in _logical_lines(enumerate(check.splitlines(), 1)):
                yield f"done_checks[{index}]", line, False


def _names(text, token):
    pattern = r"(?<![\w-])" + re.escape(token) + r"(?![\w-]|\.\w)"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _stem(name):
    return Path(name).name.rpartition(".")[0].lower() or Path(name).name.lower()


def _covered(action, target, units, scripts, sections):
    listed = scripts if action == SCRIPT_ACTION else units
    if target is None or isinstance(target, Unread):
        return bool(sections)
    if isinstance(target, Phrase):
        words = target.words()
        if not words:
            return bool(sections)
        return (any(_stem(item) in words for item in listed)
                or any(_names(section, word) for word in words for section in sections))
    if target in listed:
        return True
    # A unit is named by its full name; a stem ("backup") also matches unrelated prose.
    tokens = {target}
    if action == SCRIPT_ACTION and Path(target).suffix:
        tokens.add(Path(target).name)
    return any(_names(section, token) for token in tokens for section in sections)


def _is_check_script(target):
    name = target.rstrip(".,:").rpartition("/")[2]
    return FILE_NAME.fullmatch(name) is not None and any(
        word.lower() in CHECK_WORDS for word in FILE_NAME_WORD.findall(name))


def _exempts_checks(line, covered):
    """Whether everything on a line that could need steps is a check script or covered.

    The scripts of a line are not all reported ("Run run-tests.sh and deploy.sh"
    reports the first), and arguments are not read as commands. So a check script
    is exempt only when nothing else on its line lacks steps.
    """
    for word in re.split(r"[\s`'\"\\=;&|()<>{},*\[\]\u201c\u201d]+", line):
        word = word.rstrip(".,:")
        if ((word.startswith(("./", "../")) or word.lower().endswith(tuple(SCRIPT_SUFFIXES)))
                and not _is_check_script(word) and not covered(SCRIPT_ACTION, word)):
            return False
    commands = ARGUMENT_COMMAND.sub(" ; ", QUOTED_WORD.sub(r" \2", line.replace("#", " ")))
    return all(covered(action, target) or (action == SCRIPT_ACTION and (
                   _is_check_script(target) or Path(target).suffix.lower() in DATA_SUFFIXES))
               for action, targets in _command_actions(commands, True) for target in targets)


def _describe(target):
    if isinstance(target, Unread):
        return str(target)
    if target is None:
        return "a target the brief does not name (a shell variable or piped input)"
    if isinstance(target, Phrase):
        return f"{str(target)!r}"
    return target


def _side_effect_issues(lines, declaration=None):
    units, scripts, _ = _listings(lines)
    sections, placeholders = _inspected_sections(lines)
    issues = []

    def covered(action, target):
        return _covered(action, target, units, scripts, sections)

    # Report brief lines in document order, then declaration fields.
    ordered = sorted(enumerate(_instruction_lines(lines, declaration)), key=lambda item: (
        (0, int(item[1][0][5:])) if item[1][0].startswith("line ") else (1, item[0])))
    for _, (location, line, shell) in ordered:
        done_check = location.startswith("done_checks[")
        exempt = done_check and _exempts_checks(line, covered)
        for action, targets in _line_actions(line, shell=shell):
            for target in sorted(targets, key=lambda item: (item is None, str(item))):
                check_script = done_check and action == SCRIPT_ACTION and _is_check_script(target)
                if covered(action, target) or (exempt and check_script):
                    continue
                notes = []
                if check_script:
                    notes.append("its name exempts it only when nothing else on the line needs steps "
                                 "(another script or ./ path counts, also a file that is only read)")
                listed = sorted(scripts if action == SCRIPT_ACTION else units)
                if listed:
                    notes.append(f"the pasted unit-steps output covers only {', '.join(listed)}")
                if sections:
                    notes.append("no 'steps inspected:' section names it")
                if placeholders:
                    notes.append("the 'steps inspected:' section at line "
                                 f"{', '.join(map(str, placeholders))} lists no steps")
                if isinstance(target, Unread):
                    notes.append("write the command out and list its steps, or add a 'steps inspected:' "
                                 "section that says what it runs")
                elif target is None or isinstance(target, Phrase):
                    notes.append("name the target and paste its unit-steps output, or add a "
                                 "'steps inspected:' section that names it")
                else:
                    notes.append("paste matching unit-steps output or add a 'steps inspected:' "
                                 "section that names it")
                issue = f"{location}: {action} requires inspected steps for {_describe(target)}; "
                issue += "; ".join(notes)
                if issue not in issues:
                    issues.append(issue)
    return issues


def brief_issues(content, assignment=None):
    """Parse a brief and, when given, compare it with its assignment record."""
    declaration, issues = parse(content)
    issues.extend(_side_effect_issues(BriefLines(content), declaration))
    if declaration is not None and assignment is not None:
        issues.extend(assignment_issues(declaration, assignment))
    return declaration, issues


def side_effect_issues(content):
    """Inspected-steps issues for the brief text outside its declaration.

    Plain ``check-brief`` reads the prose and fences; the declaration's
    instruction fields are checked with it by ``brief_issues`` (``--worker-brief``
    and the launch boundary).
    """
    return _side_effect_issues(BriefLines(content))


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
