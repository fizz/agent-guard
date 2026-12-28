"""Read a shell command line as the list of programs it would run.

A rule that searches the text of a command makes two kinds of mistake. It refuses
text that is only data: a quoted string, a comment, a document in a heredoc. It
misses a program that the text does not spell out: a name in a variable, a script
inside ``sh -c``, a command inside ``$(...)``. This module reads the quotes,
heredocs, substitutions, variables and wrappers, so a rule can look at the
programs, their arguments and the files they write.

It reads commands and never runs them. It knows only the values that the command
itself assigns. A word that needs anything else, such as ``$HOME`` or the output
of a program, keeps its source text and is marked ``dynamic``. A loop is read once
for each value in its list. A command that this module cannot read raises
ShellSyntaxError, so the caller can choose a stricter check. This is a policy aid,
not a sandbox: a program can still do anything that its arguments do not show.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

MAX_DEPTH = 12
#: How many loop values one text is read with, by nesting depth.
MAX_LOOP_VALUES = (200, 20)
#: Longer values stay unresolved, because "x=$x$x" doubles each time.
MAX_VALUE_LENGTH = 100_000
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(\+?)=(.*)", re.DOTALL)
_KEYWORDS = frozenset("if then elif else fi while until do done esac select ! { } coproc".split())
_DECLARATIONS = frozenset({"export", "declare", "local", "readonly", "typeset"})
_ANSI_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b"}
#: A word that is one variable, which can hold an array.
_WHOLE_VARIABLE = re.compile(r'"?\$(?:(\w+)|\{(\w+)(?:\[[@*]\])?\})"?')
_WITH_DEFAULT = re.compile(r"\$\{(\w+):?[-=]([^{}]*)\}")
#: The forms of "${name...}" where a single quote always quotes: ${x%'"'}, ${x#a}, ${x/a/b}.
_TRIMS = re.compile(r"\$\{\w+(?:\[[^]]*\])?[%#/]")
_PARENTHESES = re.compile(r"""\\.|'[^']*'|"(?:[^"\\]|\\.)*"|[()]""", re.DOTALL)
_HOME = re.compile(r"\$(?:HOME\b|\{HOME\})")
#: A path that does not depend on the current directory, as far as its text shows.
_ROOTED = re.compile(r"[/~`]|\$(?:\w+|\{[^}]*\}|\(.*\))(?:/|$)", re.DOTALL)

#: Programs that run the rest of their arguments, with the options that take a value.
_WRAPPERS: Mapping[str, frozenset[str]] = {
    "arch": frozenset({"-arch", "-d", "-e"}),
    "builtin": frozenset(),
    "caffeinate": frozenset({"-t", "-w"}),
    "command": frozenset(),
    "doas": frozenset({"-C", "-u"}),
    "env": frozenset({"-C", "--chdir", "-P", "-u", "--unset"}),
    "exec": frozenset({"-a"}),
    "flock": frozenset({"-E", "-w", "--timeout", "--wait"}),
    "ionice": frozenset({"-c", "-n"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "nocorrect": frozenset(),
    "noglob": frozenset(),
    "nohup": frozenset(),
    "setsid": frozenset(),
    "stdbuf": frozenset({"-e", "-i", "-o"}),
    "sudo": frozenset(
        "-C -D -R -T -U -g -h -p -r -t -u --chdir --group --host --prompt --user".split()
    ),
    "time": frozenset({"-f", "-o"}),
    "timeout": frozenset({"-k", "--kill-after", "-s", "--signal"}),
    "uv": frozenset(
        "-p --python --with --with-editable --with-requirements --group --extra --package "
        "--directory --project --env-file --index --default-index --index-url".split()
    ),
    "watch": frozenset({"-n", "--interval"}),
    "xargs": frozenset("-E -I -J -L -P -R -S -a -d -n -s --max-args --max-procs".split()),
}
#: Homebrew installs the GNU programs with a "g" before the name.
_GNU_NAMES = frozenset({"genv", "gnice", "gnohup", "gstdbuf", "gtime", "gtimeout", "gxargs"})
#: Programs that run what follows "--", with the subcommands that do so.
_AFTER_DASHES = {"mise": frozenset({"exec", "x"}), "op": frozenset({"run"})}


class ShellSyntaxError(ValueError):
    """The command is not complete shell syntax, or it is nested too deeply."""


@dataclass(frozen=True)
class Word:
    """One shell word with its quotes removed."""

    text: str
    #: Part of the text is an expansion that only the shell can resolve.
    dynamic: bool = False


#: What a shell variable holds: one word, or the words of an array.
_Value = Word | tuple[Word, ...]


def program_name(word: Word) -> str:
    """The file name of the program that a word names, without its directory."""

    default = _WITH_DEFAULT.fullmatch(word.text)
    return posixpath.basename(default[2] if default else word.text)


@dataclass(frozen=True)
class Command:
    """One program that the command line would run."""

    words: tuple[Word, ...]
    #: Files that a redirection opens for writing.
    outputs: tuple[Word, ...] = ()
    #: Text from a heredoc, a here-string or a simple ``echo ... |``.
    stdin: Word | None = None
    #: The directory from an earlier ``cd``: "" is the start directory, None is unknown.
    cwd: str | None = ""
    #: Variables assigned in the same command line, for programs that read them.
    environment: Mapping[str, str] = field(default_factory=dict, compare=False)

    @property
    def program(self) -> str:
        """The file name of the program, without its directory."""

        return program_name(self.words[0]) if self.words else ""

    @property
    def arguments(self) -> tuple[Word, ...]:
        return self.words[1:]


@dataclass(eq=False)
class _Shared:
    """What the nested readers of one text have in common."""

    #: The value to use for a loop variable in this reading.
    pinned: Mapping[str, Word] = field(default_factory=dict)
    #: Loops over more than one value, which need one more reading for each value.
    loops: list[tuple[str, Word]] = field(default_factory=list)
    #: What ``<(...)`` prints, by its source text.
    printed: dict[str, Word] = field(default_factory=dict)
    functions: set[str] = field(default_factory=set)


@dataclass(eq=False)
class _Draft:
    """A command that is still being read. A heredoc body arrives after the command."""

    words: list[Word] = field(default_factory=list)
    outputs: list[Word] = field(default_factory=list)
    stdin: Word | None = None
    cwd: str | None = ""
    environment: dict[str, _Value] = field(default_factory=dict)
    variables: dict[str, _Value] = field(default_factory=dict)
    arrays: dict[str, tuple[Word, ...]] = field(default_factory=dict)
    piped_from: _Draft | None = None
    depth: int = 0
    shared: _Shared = field(default_factory=_Shared)

    def build(self) -> list[Command]:
        """This command, then any commands that its script text would run."""

        variables = {**self.variables, **self.environment}
        known = {
            name: value.text
            for name, value in variables.items()
            if isinstance(value, Word) and not value.dynamic
        }
        words, outputs = tuple(self.words), tuple(self.outputs)
        built = [Command(words, outputs, self.stdin, self.cwd, known)]
        program = built[0].program
        script: Word | None = None
        if program == "eval":
            script = _joined(self.words[1:])
        elif program in SHELLS:
            script = self._shell_script()
        elif program in {"source", "."} and len(words) > 1:
            script = self._script_file(words[1])
        if script is not None and script.text:
            try:
                built += _read(script.text, variables, self.cwd, self.depth + 1)
            except ShellSyntaxError:
                if not script.dynamic or self.depth >= MAX_DEPTH:
                    raise  # otherwise only the shell knows the rest of the script
        if program in self.shared.functions and len(words) > 1:
            # A function such as run() { "$@"; } runs its own arguments.
            inner = replace(self, environment=dict(self.environment), outputs=[])
            inner.words = _unwrapped(self.words[1:], inner.environment)
            built += inner.build()
        return built

    def _shell_script(self) -> Word | None:
        arguments = list(self.words[1:])
        takes_script = False
        while arguments:
            option = arguments.pop(0)
            if not option.text.startswith(("-", "+")):
                return option if takes_script else self._script_file(option)
            if re.fullmatch(r"-[A-Za-z]*s[A-Za-z]*", option.text):
                break
            if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", option.text):
                takes_script = True
            if re.fullmatch(r"[-+][A-Za-z]*[oO]|--rcfile|--init-file", option.text):
                arguments = arguments[1:]
        return self._input()

    def _script_file(self, name: Word) -> Word | None:
        """The text of a script file, when the command line itself holds that text."""

        if name.text == "/dev/stdin":
            return self._input()
        return self.shared.printed.get(name.text)

    def _input(self) -> Word | None:
        if self.stdin is not None:
            return self.stdin
        printed = _printed(self.piped_from) if self.piped_from else None
        return _with_line_breaks(printed) if printed else None


def _with_line_breaks(word: Word) -> Word:
    """``printf`` and some shells' ``echo`` turn a written \\n into a line break."""

    return Word(word.text.replace("\\n", "\n"), word.dynamic)


def _joined(words: list[Word]) -> Word:
    return Word(" ".join(word.text for word in words), any(word.dynamic for word in words))


def _printed(draft: _Draft) -> Word | None:
    """What a plain ``echo``, ``printf``, ``cat`` or ``tee`` prints, or None."""

    if not draft.words or any(word.text != "/dev/null" for word in draft.outputs):
        return None
    program = program_name(draft.words[0])
    arguments = draft.words[1:]
    if program == "tee" or (program == "cat" and all(word.text == "-" for word in arguments)):
        if draft.stdin is not None:
            return draft.stdin
        return _printed(draft.piped_from) if draft.piped_from else None
    if program == "echo":
        while arguments and re.fullmatch(r"-[neE]+", arguments[0].text):
            arguments = arguments[1:]
    elif program != "printf" or len(arguments) != 1 or "%" in arguments[0].text:
        return None
    return _joined(arguments)


def _looked_up(words: list[Word]) -> Word | None:
    """The program that ``which name`` or ``command -v name`` finds."""

    if len(words) < 2 or words[-1].dynamic:
        return None
    asks = words[0].text in {"command", "type", "whence"} and words[1].text.startswith("-")
    if words[0].text == "which" or (asks and len(words) > 2):
        return Word(words[-1].text, True)
    return None


class _Reader:
    """A reader for the parts of shell syntax that decide which programs run."""

    def __init__(
        self,
        text: str,
        variables: dict[str, _Value],
        cwd: str | None,
        depth: int,
        shared: _Shared,
    ) -> None:
        if depth > MAX_DEPTH:
            raise ShellSyntaxError("the command is nested too deeply")
        self.text = text
        self.position = 0
        self.variables = variables
        self.cwd = cwd
        self.depth = depth
        self.shared = shared
        self.expects_pattern = False
        self.drafts: list[_Draft] = []
        self.heredocs: list[tuple[_Draft, str, bool, bool]] = []

    def _nested(self, text: str) -> _Reader:
        """A reader for text that runs in a subshell of this one."""

        return _Reader(text, dict(self.variables), self.cwd, self.depth + 1, self.shared)

    # Commands -----------------------------------------------------------------

    def read_list(self, closer: str = "") -> None:
        """Read commands up to the closing character, or to the end of the text."""

        draft = _Draft()
        raw_words: list[str] = []
        piped_from: _Draft | None = None

        def finish(pipe: bool = False) -> None:
            nonlocal draft, raw_words, piped_from
            draft.piped_from = piped_from
            kept = self._finish(draft, raw_words)
            piped_from = draft if pipe and kept else None
            draft, raw_words = _Draft(), []

        while True:
            if self.expects_pattern:
                finish()
                self._read_case_pattern()
            self._skip_blanks()
            if self.position >= len(self.text):
                if closer:
                    raise ShellSyntaxError(f"missing {closer!r}")
                finish()
                return
            here = self.text[self.position]
            if here == "\n":
                self.position += 1
                finish()
                self._read_heredoc_bodies()
            elif here == ")":
                self.position += 1
                if closer != ")":
                    raise ShellSyntaxError("unexpected ')'")
                finish()
                return
            elif here == "(":
                if self._open_parenthesis(draft, raw_words):
                    self.shared.functions.add(draft.words[-1].text)
                    draft, raw_words = _Draft(), []
            elif self._at("&>"):
                self._read_redirection(draft)
            elif here in ";&|":
                operator = self._take_while(";&|")
                finish(pipe=operator in {"|", "|&"})
                self.expects_pattern = operator.startswith((";;", ";&"))
            elif here in "<>" and not self._at("<(") and not self._at(">("):
                self._read_redirection(draft)
            else:
                start = self.position
                word, splits = self._read_word()
                raw = self.text[start : self.position]
                following = self.text[self.position : self.position + 1]
                if raw.isdigit() and following in {"<", ">"}:
                    continue  # a file descriptor
                words = self._shell_words(raw, word, splits)
                draft.words += words
                raw_words += [raw] * len(words)
                own_words = _without_keywords(raw_words)
                if raw == "[[" and len(own_words) == 1:
                    self._read_condition(draft, raw_words)
                elif raw == "in" and own_words[0] == "case":
                    self.expects_pattern = True

    def _shell_words(self, raw: str, word: Word, splits: bool) -> list[Word]:
        """The words that the shell makes from one written word."""

        whole = _WHOLE_VARIABLE.fullmatch(raw)
        value = self.variables.get(whole[1] or whole[2]) if whole else None
        if isinstance(value, tuple):
            return list(value)
        if splits and not _ASSIGNMENT.fullmatch(raw):
            return [Word(piece, word.dynamic) for piece in word.text.split()]
        return [word]

    def _open_parenthesis(self, draft: _Draft, raw_words: list[str]) -> bool:
        """Read what a "(" opens. Returns whether it was the "()" after a function name."""

        own_words = _without_keywords(raw_words)
        if self._at("((") and own_words in ([], ["for"]) and self._skip_arithmetic(2):
            return False
        self.position += 1
        array = _ASSIGNMENT.fullmatch(raw_words[-1]) if raw_words else None
        if raw_words and not array and self._at(")"):
            self.position += 1
            return True
        if array:
            before = self.variables.get(array[1]) if array[2] else ()
            items = before if isinstance(before, tuple) else (before,) if before else ()
            draft.arrays[array[1]] = (*items, *self._read_array())
            return False
        variables, cwd = dict(self.variables), self.cwd
        self.read_list(")")
        self.variables, self.cwd = variables, cwd
        return False

    def _skip_arithmetic(self, opening: int) -> bool:
        """Step over ``((...))``, whose substitutions still run. False for two subshells."""

        inside = self.position + opening
        end = _closing_parenthesis(self.text, inside)
        if not self.text.startswith(")", end + 1):
            return False
        self._expand_body(self.text[inside:end])
        self.position = end + 2
        return True

    def _read_array(self) -> list[Word]:
        items: list[Word] = []
        while True:
            self._skip_blanks()
            if self.position >= len(self.text):
                raise ShellSyntaxError("missing ')'")
            if self._at(")"):
                self.position += 1
                return items
            if self.text[self.position] in "\n;&|<>(" and not self._at("<("):
                self.position += 1
                continue
            start = self.position
            word, splits = self._read_word()
            items += self._shell_words(self.text[start : self.position], word, splits)

    def _read_condition(self, draft: _Draft, raw_words: list[str]) -> None:
        """The rest of ``[[ ... ]]``, where ``>``, ``|`` and ``(`` only compare."""

        raw = ""
        while raw != "]]":
            self._skip_blanks()
            if self.position >= len(self.text):
                raise ShellSyntaxError("missing ']]'")
            if self.text[self.position] in "\n;&|<>()" and not self._at("<("):
                self.position += 1
                continue
            start = self.position
            draft.words.append(self._read_word()[0])
            raw = self.text[start : self.position]
            raw_words.append(raw)

    def _read_case_pattern(self) -> None:
        """The pattern of a case branch, such as "a|b)". None of it is a program."""

        self.expects_pattern = False
        self._skip_blanks()
        while self._at("\n"):
            self.position += 1
            self._read_heredoc_bodies()
            self._skip_blanks()
        if re.compile(r"esac(?![^\s;&|<>()])").match(self.text, self.position):
            return
        opened = 0
        if self._at("("):
            self.position += 1
        while self.position < len(self.text):
            here = self.text[self.position]
            if here == ")" and not opened:
                self.position += 1
                return
            if here in ";&":
                break
            if here in " \t\r\n|<>()":
                opened += {"(": 1, ")": -1}.get(here, 0)
                self.position += 1
            else:
                self._read_word()
        raise ShellSyntaxError("missing ')' after a pattern")

    def _finish(self, draft: _Draft, raw_words: list[str]) -> bool:
        """Resolve assignments, keywords and wrappers. Returns whether a program runs."""

        raw_words = _without_keywords(raw_words)
        words = draft.words[len(draft.words) - len(raw_words) :]
        if words and raw_words[0] == "function":
            self.shared.functions.update(word.text for word in words[1:2])
            raw_words = _without_keywords(raw_words[2:])
            words = words[len(words) - len(raw_words) :]
        if words and raw_words[0] == "for":
            self._assign_loop_variable(words)
            return False
        if words and raw_words[0] == "case":
            return False

        assignments: dict[str, _Value] = {}
        while words and (match := _ASSIGNMENT.fullmatch(raw_words[0])):
            before = assignments.get(match[1], self.variables.get(match[1]))
            assignments[match[1]] = _assigned(match, words[0], draft.arrays, before)
            words, raw_words = words[1:], raw_words[1:]
        if not words:
            self.variables.update(assignments)
            if draft.outputs:
                draft.words, draft.cwd = [], self.cwd
                self.drafts.append(draft)
            return False

        if words[0].text in _DECLARATIONS:
            self._declare(words[1:], draft.arrays)
        draft.environment = assignments
        draft.variables = dict(self.variables)
        draft.cwd = self.cwd
        draft.depth = self.depth
        draft.shared = self.shared
        draft.words = _unwrapped(words, draft.environment)
        self.drafts.append(draft)
        for words_of_find in _find_actions(draft.words):
            action = _Draft(words=_unwrapped(words_of_find, {}), cwd=self.cwd, depth=self.depth)
            self.drafts.append(action)
        if draft.words and draft.words[0].text in {"cd", "pushd"}:
            self._change_directory(draft.words[1:])
        elif draft.words and draft.words[0].text == "popd":
            self.cwd = None
        return bool(draft.words)

    def _assign_loop_variable(self, words: list[Word]) -> None:
        if len(words) < 2:
            return
        name = words[1].text
        self.variables.pop(name, None)
        # The output of a program is not one of the values that the text shows.
        values = [word for word in words[3:] if not word.text.startswith(("$(", "`"))]
        if name in self.shared.pinned:
            self.variables[name] = self.shared.pinned[name]
        elif len(values) == 1 and len(words) == 4:
            self.variables[name] = values[0]
        else:
            self.shared.loops += [(name, value) for value in values]

    def _declare(self, words: list[Word], arrays: Mapping[str, tuple[Word, ...]]) -> None:
        for word in words:
            if match := _ASSIGNMENT.fullmatch(word.text):
                before = self.variables.get(match[1])
                self.variables[match[1]] = _assigned(match, word, arrays, before)

    def _change_directory(self, arguments: list[Word]) -> None:
        targets = [word for word in arguments if not re.fullmatch(r"-[A-Za-z]+|--", word.text)]
        target = targets[0].text if len(targets) == 1 else "-"
        unknown = target.startswith(("$(", "`")) or target == "-"
        if unknown or (self.cwd is None and not _ROOTED.match(target)):
            self.cwd = None
        else:
            self.cwd = resolve(target, self.cwd)

    # Redirections and heredocs --------------------------------------------------

    def _read_redirection(self, draft: _Draft) -> None:
        operator = re.compile(r"&>>?|<<<|<<-?|<>|<&|>>?[&|!]?|<").match(self.text, self.position)
        if operator is None:
            raise ShellSyntaxError("unknown redirection")
        self.position = operator.end()
        self._skip_blanks()
        start = self.position
        target, _ = self._read_word()
        raw = self.text[start : self.position]
        if not raw:
            raise ShellSyntaxError("a redirection has no target")
        kind = operator[0]
        if kind in {"<<", "<<-"}:
            quoted = any(mark in raw for mark in "'\"\\")
            self.heredocs.append((draft, target.text, kind == "<<-", quoted))
        elif kind == "<<<":
            draft.stdin = target
        elif kind == "<" and target.text in self.shared.printed:
            draft.stdin = self.shared.printed[target.text]
        elif kind in {"<", "<&"} or (kind.endswith("&") and re.fullmatch(r"\d*-?", target.text)):
            return
        else:
            draft.outputs.append(target)

    def _read_heredoc_bodies(self) -> None:
        waiting, self.heredocs = self.heredocs, []
        for draft, delimiter, strips_tabs, quoted in waiting:
            lines: list[str] = []
            while self.position < len(self.text):
                end = self.text.find("\n", self.position)
                end = len(self.text) if end < 0 else end
                line = self.text[self.position : end]
                self.position = min(end + 1, len(self.text))
                line = line.lstrip("\t") if strips_tabs else line
                if line == delimiter:
                    break
                lines.append(line)
            body = "\n".join(lines)
            draft.stdin = Word(body) if quoted else self._expand_body(body)

    def _expand_body(self, body: str) -> Word:
        reader = self._nested(body)
        word = reader._read_double_quoted(closer="")
        self.drafts += reader.drafts
        return word

    # Words ----------------------------------------------------------------------

    def _read_word(self) -> tuple[Word, bool]:
        """One word, and whether the shell may split it at blanks."""

        pieces: list[str] = []
        dynamic = splits = False
        while self.position < len(self.text):
            here = self.text[self.position]
            if self._at("<(") or self._at(">("):
                piece = self._read_substitution(2)
                pieces.append(piece.text)
                dynamic = True
            elif here in " \t\r\n;&|<>()":
                break
            elif here == "\\":
                if not self._at("\\\n"):
                    pieces.append(self.text[self.position + 1 : self.position + 2])
                self.position += 2
            elif here == "'":
                pieces.append(self._read_until_quote())
            elif here == '"' or self._at('$"'):
                self.position += 2 if here == "$" else 1
                piece = self._read_double_quoted()
                pieces.append(piece.text)
                dynamic |= piece.dynamic
            elif self._at("$'"):
                self.position += 1
                pieces.append(self._read_ansi_quoted())
            elif here in "$`":
                piece = self._read_expansion()
                pieces.append(piece.text)
                dynamic |= piece.dynamic
                splits |= not piece.dynamic
            else:
                pieces.append(here)
                self.position += 1
        return Word("".join(pieces), dynamic), splits

    def _read_until_quote(self) -> str:
        end = self.text.find("'", self.position + 1)
        if end < 0:
            raise ShellSyntaxError("missing closing quote")
        value = self.text[self.position + 1 : end]
        self.position = end + 1
        return value

    def _read_ansi_quoted(self) -> str:
        match = re.compile(r"'((?:[^'\\]|\\.)*)'", re.DOTALL).match(self.text, self.position)
        if match is None:
            raise ShellSyntaxError("missing closing quote")
        self.position = match.end()

        def decode(escape: re.Match[str]) -> str:
            if hexadecimal := escape[1] or escape[2] or escape[3]:
                return chr(min(int(hexadecimal, 16), 0x10FFFF))
            if escape[4]:
                return chr(int(escape[4], 8) & 0xFF)
            return _ANSI_ESCAPES.get(escape[5], escape[5])

        digit = "[0-9A-Fa-f]"
        pattern = rf"\\(?:x({digit}{{1,2}})|u({digit}{{1,4}})|U({digit}{{1,8}})|([0-7]{{1,3}})|(.))"
        return re.sub(pattern, decode, match[1], flags=re.DOTALL)

    def _read_double_quoted(self, closer: str = '"') -> Word:
        pieces: list[str] = []
        dynamic = False
        while self.position < len(self.text):
            here = self.text[self.position]
            if closer and here == closer:
                self.position += 1
                return Word("".join(pieces), dynamic)
            if here == "\\":
                escaped = self.text[self.position + 1 : self.position + 2]
                if escaped not in {"$", "`", '"', "\\", "\n"}:
                    pieces.append(here)
                pieces.append("" if escaped == "\n" else escaped)
                self.position += 2
            elif here in "$`":
                piece = self._read_expansion()
                pieces.append(piece.text)
                dynamic |= piece.dynamic
            else:
                pieces.append(here)
                self.position += 1
        if closer:
            raise ShellSyntaxError("missing closing quote")
        return Word("".join(pieces), dynamic)

    def _read_expansion(self) -> Word:
        """A variable or a substitution, at a ``$`` or a backtick."""

        start = self.position
        if self.text[start] == "`":
            match = re.compile(r"`((?:[^`\\]|\\.)*)`", re.DOTALL).match(self.text, start)
            if match is None:
                raise ShellSyntaxError("missing closing backtick")
            self.position = match.end()
            inner = re.sub(r"\\([`$\\])", r"\1", match[1])
            reader = self._nested(inner)
            reader.read_list()
            return self._substituted(reader.drafts, match[0])
        if self._at("$((") and self._skip_arithmetic(3):
            return Word(self.text[start : self.position], True)
        if self._at("$("):
            return self._read_substitution(2)
        if self._at("${"):
            return self._read_parameter()
        name = _NAME.match(self.text, start + 1)
        if name is None:
            special = self.text[start + 1 : start + 2]
            found = bool(special) and special in "0123456789@*#?$!-"
            self.position += 2 if found else 1
            return Word(self.text[start : self.position], found)
        self.position = name.end()
        return self._variable(name[0], self.text[start : self.position])

    def _read_parameter(self) -> Word:
        """``${name}``, or a longer form that stays as it is written."""

        start = self.position
        plain = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}").match(self.text, start)
        if plain:
            self.position = plain.end()
            return self._variable(plain[1], plain[0])
        self.position += 2
        while self.position < len(self.text):
            here = self.text[self.position]
            if here == "}":
                self.position += 1
                source = self.text[start : self.position]
                default = _WITH_DEFAULT.fullmatch(source)
                known = self.variables.get(default[1]) if default else None
                return known if isinstance(known, Word) and known.text else Word(source, True)
            if here == "\\":
                self.position += 2
            elif here == '"':
                self.position += 1
                self._read_double_quoted()
            elif here == "'" and _TRIMS.match(self.text, start):
                self._read_until_quote()
            elif here in "$`":
                self._read_expansion()
            else:
                self.position += 1
        raise ShellSyntaxError("missing '}'")

    def _variable(self, name: str, source: str) -> Word:
        value = self.variables.get(name)
        if isinstance(value, tuple):
            return _joined(list(value))
        return value if value is not None else Word(source, True)

    def _read_substitution(self, opening: int) -> Word:
        """The commands inside ``$(...)``, ``<(...)`` or ``>(...)``."""

        start = self.position
        reader = self._nested(self.text)
        reader.position = start + opening
        reader.read_list(")")
        self.position = reader.position
        return self._substituted(reader.drafts, self.text[start : self.position])

    def _substituted(self, drafts: list[_Draft], source: str) -> Word:
        """Keep the inner commands. Resolve the text when the shell's answer is plain."""

        self.drafts += drafts
        if len(drafts) != 1:
            return Word(source, True)
        only = drafts[0]
        printed = _printed(only)
        if source[0] not in "$`":
            if printed is not None:
                self.shared.printed[source] = _with_line_breaks(printed)
            return Word(source, True)
        if printed is not None and not printed.dynamic and not only.outputs:
            # Shells disagree about a backslash in "echo", so that text is not certain.
            if "\\" not in printed.text or only.words[0].text == "cat":
                return Word(printed.text.rstrip("\n"))
        return _looked_up(only.words) or Word(source, True)

    # Characters -----------------------------------------------------------------

    def _at(self, expected: str) -> bool:
        return self.text.startswith(expected, self.position)

    def _take_while(self, characters: str) -> str:
        start = self.position
        while self.position < len(self.text) and self.text[self.position] in characters:
            if self._at("&>") and self.position > start:
                break
            self.position += 1
        return self.text[start : self.position]

    def _skip_blanks(self) -> None:
        while self.position < len(self.text):
            if self.text[self.position] in " \t\r":
                self.position += 1
            elif self._at("\\\n"):
                self.position += 2
            elif self._at("#"):
                end = self.text.find("\n", self.position)
                self.position = len(self.text) if end < 0 else end
            else:
                return


def _closing_parenthesis(text: str, position: int) -> int:
    """Where the parenthesis closes that opened just before the position."""

    opened = 1
    for match in _PARENTHESES.finditer(text, position):
        opened += {"(": 1, ")": -1}.get(match[0], 0)
        if not opened:
            return match.start()
    raise ShellSyntaxError("missing ')'")


def _without_keywords(raw_words: list[str]) -> list[str]:
    start = 0
    while start < len(raw_words) and raw_words[start] in _KEYWORDS:
        start += 1
    return raw_words[start:]


def _assigned(
    match: re.Match[str],
    word: Word,
    arrays: Mapping[str, tuple[Word, ...]],
    before: _Value | None,
) -> _Value:
    """The value that ``name=word``, ``name+=word`` or ``name=(...)`` gives a variable."""

    name = match[1]
    if name in arrays:
        return arrays[name]
    value = Word(word.text.partition("=")[2], word.dynamic)
    if match[2]:
        start = before if isinstance(before, Word) else Word(f"${{{name}}}", True)
        value = Word(start.text + value.text, start.dynamic or value.dynamic)
    return value if len(value.text) <= MAX_VALUE_LENGTH else Word(f"${{{name}}}", True)


def _takes_next(option: str, valued: frozenset[str]) -> bool:
    """Whether the value of an option is the next word, as in ``-u name`` or ``-iu name``."""

    if option in valued:
        return True
    if option.startswith("--"):
        return False
    letters = [f"-{letter}" in valued for letter in option[1:]]
    return True in letters and letters.index(True) == len(letters) - 1


def _unwrapped(words: list[Word], environment: dict[str, _Value]) -> list[Word]:
    """Step over wrappers such as ``env``, ``sudo`` and ``timeout``."""

    while words:
        name = program_name(words[0])
        name = name[1:] if name in _GNU_NAMES else name
        subcommand = words[1].text if len(words) > 1 else ""
        if subcommand in _AFTER_DASHES.get(name, ()):
            texts = [word.text for word in words]
            if "--" not in texts:
                return words
            words = words[texts.index("--") + 1 :]
            continue
        if name not in _WRAPPERS or (name == "uv" and subcommand != "run"):
            return words
        rest = words[2 if name == "uv" else 1 :]
        if name == "command" and rest and re.fullmatch(r"-[pvV]*[vV][pvV]*", rest[0].text):
            return words  # "command -v name" only looks the name up
        while rest and rest[0].text.startswith("-") and rest[0].text != "-":
            option = rest[0].text
            rest = rest[1:]
            if option == "--":
                break
            attached = re.fullmatch(r"(?:-S|--split-string=)(.+)", option, re.DOTALL)
            if name == "env" and attached:
                rest = [Word(piece) for piece in attached[1].split()] + rest
            elif name == "env" and option in {"-S", "--split-string"} and rest:
                rest = [Word(piece, rest[0].dynamic) for piece in rest[0].text.split()] + rest[1:]
            elif _takes_next(option, _WRAPPERS[name]):
                rest = rest[1:]
        if name in {"flock", "timeout"}:
            rest = rest[1:]
        if name == "flock" and rest and rest[0].text == "-c":
            return [Word("sh"), *rest]
        if name == "watch" and rest:
            return [Word("sh"), Word("-c"), _joined(rest)]
        while name in {"env", "sudo", "doas"} and rest:
            match = _ASSIGNMENT.fullmatch(rest[0].text)
            if match is None:
                break
            environment[match[1]] = Word(match[3], rest[0].dynamic)
            rest = rest[1:]
        if not rest:
            return words
        words = rest
    return words


def _find_actions(words: list[Word]) -> list[list[Word]]:
    """The programs that ``find -exec`` runs."""

    actions: list[list[Word]] = []
    if not words or posixpath.basename(words[0].text) not in {"find", "gfind"}:
        return actions
    current: list[Word] | None = None
    for word in words[1:]:
        if word.text in {"-exec", "-execdir", "-ok", "-okdir"}:
            current = []
            actions.append(current)
        elif word.text in {";", "+"}:
            current = None
        elif current is not None:
            current.append(word)
    return [action for action in actions if action]


def _read(
    text: str,
    variables: dict[str, _Value],
    cwd: str | None = "",
    depth: int = 0,
    pinned: tuple[str, Word] | None = None,
) -> list[Command]:
    shared = _Shared(pinned=dict([pinned]) if pinned else {})
    reader = _Reader(text, dict(variables), cwd, depth, shared)
    reader.read_list()
    commands = [command for draft in reader.drafts for command in draft.build()]
    if pinned is None and depth < len(MAX_LOOP_VALUES):
        for choice in shared.loops[: MAX_LOOP_VALUES[depth]]:
            found = _read(text, variables, cwd, depth, choice)
            commands += [command for command in found if command not in commands]
    return commands


def read_commands(text: str) -> list[Command]:
    """Every program that a command line would run, in the order they are written.

    Raises ShellSyntaxError when the text is not complete shell syntax.
    """

    try:
        return _read(text, {})
    except RecursionError as error:
        raise ShellSyntaxError("the command is nested too deeply") from error


def resolve(path: str, cwd: str | None) -> str:
    """The path without ``..`` parts, joined to the directory of an earlier ``cd``."""

    path = _HOME.sub("~", path, count=1) if _HOME.match(path) else path
    if cwd and path and not _ROOTED.match(path):
        path = f"{cwd}/{path}"
    if not path:
        return path
    if path.startswith("~") and ".." in path.split("/"):
        path = posixpath.expanduser(path)  # "~/../.." leaves the home directory
    normal = posixpath.normpath(path)
    return normal[1:] if normal.startswith("//") else normal
