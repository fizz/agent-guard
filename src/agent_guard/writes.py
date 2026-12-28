"""The files that a shell command writes, as far as its arguments show them."""

from __future__ import annotations

import os
import posixpath
import re

from .shell import Command, Word, resolve

#: Programs that create or change every file they name, with options that take a value.
_WRITE_EVERY_ARGUMENT = {
    "mkdir": frozenset({"-m", "--mode"}),
    "tee": frozenset(),
    "touch": frozenset({"-A", "-d", "-r", "-t", "--date", "--reference"}),
}
#: Programs whose last argument is the destination, with options that take a value.
_WRITE_LAST_ARGUMENT = {
    "cp": frozenset({"-S", "--suffix"}),
    "install": frozenset({"-S", "-g", "-m", "-o", "--group", "--mode", "--owner", "--suffix"}),
    "ln": frozenset({"-S", "--suffix"}),
    "mv": frozenset({"-S", "--suffix"}),
    "rsync": frozenset(
        "-B -M -T -e -f --backup-dir --bwlimit --chmod --chown --exclude --exclude-from "
        "--files-from --filter --include --include-from --info --log-file --password-file "
        "--port --rsh --rsync-path --suffix --temp-dir --timeout".split()
    ),
}
#: Output options, and the short options without a value that can come before one ("-sLo").
_WRITE_OPTION = {
    "curl": (frozenset({"-o", "--output", "--output-dir"}), "#0123456789aBfgGhiIjJklLMnNOpqRsSvVZ"),
    "pandoc": (frozenset({"-o", "--output"}), "s"),
    "wget": (
        frozenset({"-O", "--output-document", "-P", "--directory-prefix"}),
        "bcdEFhHkKLmNnpqrSvVx",
    ),
}
#: Editors that change a file in place: the option for that, and the options for a script.
_EDIT_IN_PLACE = {
    "gsed": (
        re.compile(r"-[nErsuz]*i.*|--in-place.*"),
        re.compile(r"-[nErsuz]*[ef]|--(?:expression|file)"),
    ),
    "perl": (re.compile(r"-[0-9lnpsw]*i.*"), re.compile(r"-[0-9A-Za-z.]*e")),
    "sed": (
        re.compile(r"-[nErsuz]*i.*|--in-place.*"),
        re.compile(r"-[nErsuz]*[ef]|--(?:expression|file)"),
    ),
}
INTERPRETER = re.compile(r"(?:python|node|ruby|perl|bun|deno)[\d.]*")
_CODE_OPTION = re.compile(r"-[A-Za-z]*[ce]|--eval")
#: A literal path that Python code opens for writing.
_PYTHON_WRITE = re.compile(
    r"""\bopen\(\s*[rbuRBU]*(['"])(?P<opened>[^'"]+)\1\s*,\s*(?:mode\s*=\s*)?['"][rbt+]*[wax]"""
    r"""|\bPath\(\s*[rbuRBU]*(['"])(?P<path>[^'"]+)\3\s*\)\s*\.\s*"""
    r"""(?:write_text|write_bytes|mkdir|touch|open\(\s*['"][rbt+]*[wax])"""
)


def interpreter_code(command: Command) -> str:
    """The program text that ``python -c``, ``node -e`` or a heredoc gives an interpreter."""

    if not INTERPRETER.fullmatch(command.program):
        return ""
    arguments = command.arguments
    for option, value in zip(arguments, arguments[1:], strict=False):
        if _CODE_OPTION.fullmatch(option.text):
            return value.text
    runs_file = any(not word.text.startswith("-") for word in arguments)
    return command.stdin.text if command.stdin and not runs_file else ""


def _option_values(arguments: tuple[Word, ...], options: frozenset[str], flags: str) -> list[str]:
    """Values of ``-o X``, ``-oX``, ``-sLo X``, ``--output X`` and ``--output=X``."""

    short = "".join(re.escape(option[1]) for option in options if len(option) == 2)
    cluster = re.compile(rf"-[{re.escape(flags)}]*[{short}](.*)", re.DOTALL)
    found: list[str] = []
    for index, word in enumerate(arguments):
        following = arguments[index + 1].text if index + 1 < len(arguments) else None
        name, equals, value = word.text.partition("=")
        if word.text.startswith("--"):
            value = value if equals else following
            if name in options and value is not None:
                found.append(value)
        elif match := cluster.fullmatch(word.text):
            value = match[1] or following
            if value is not None:
                found.append(value)
    return found


def _positional(arguments: tuple[Word, ...], valued: frozenset[str] = frozenset()) -> list[str]:
    found: list[str] = []
    skip = only_names = False
    for word in arguments:
        if skip:
            skip = False
        elif word.text == "--" and not only_names:
            only_names = True
        elif word.text.startswith("-") and word.text != "-" and not only_names:
            skip = word.text in valued
        else:
            found.append(word.text)
    return found


def script_name(command: Command) -> Word | None:
    """The first argument that is not an option: the script that an interpreter runs."""

    return next((word for word in command.arguments if not word.text.startswith("-")), None)


def _edited_in_place(command: Command) -> list[str]:
    in_place, script = _EDIT_IN_PLACE[command.program]
    options = {word.text for word in command.arguments}
    if not any(in_place.fullmatch(option) for option in options):
        return []
    scripts = frozenset(option for option in options if script.fullmatch(option))
    # The BSD sed takes the suffix of a backup as a separate word, which is often empty.
    names = [name for name in _positional(command.arguments, scripts) if name]
    return names if scripts else names[1:]


def _downloads(command: Command) -> list[str]:
    options, flags = _WRITE_OPTION[command.program]
    found = _option_values(command.arguments, options, flags)
    texts = [word.text for word in command.arguments]
    if command.program == "curl":
        remote_name = re.compile(rf"-[{re.escape(flags)}]*O.*|--remote-name(?:-all)?")
        in_place = (
            any(remote_name.fullmatch(text) for text in texts) and "--output-dir" not in texts
        )
    else:
        in_place = command.program == "wget" and not found
    return [*found, "."] if in_place else found


def _destinations(command: Command) -> list[str]:
    program, arguments = command.program, command.arguments
    if program in _WRITE_EVERY_ARGUMENT:
        return _positional(arguments, _WRITE_EVERY_ARGUMENT[program])
    if program in _WRITE_LAST_ARGUMENT:
        texts = {word.text for word in arguments}
        if program == "install" and texts & {"-d", "--directory"}:
            return _positional(arguments, frozenset({"-g", "-m", "-o"}))
        directory: list[str] = []
        valued = _WRITE_LAST_ARGUMENT[program]
        if program != "rsync":
            target = frozenset({"-t", "--target-directory"})
            directory = _option_values(arguments, target, "afHiLnPpRrsuv")[-1:]
            valued |= target
        names = _positional(arguments, valued)
        if not directory:
            if len(names) < 2:
                return []
            *names, last = names
            directory = [last]
            if len(names) == 1 and not last.endswith("/") and last not in {".", ".."}:
                return directory
        # The new files keep their names inside the directory.
        inside = [posixpath.basename(name.rstrip("/")) for name in names]
        return directory + [f"{directory[0].rstrip('/')}/{name}" for name in inside if name]
    if program in _WRITE_OPTION:
        return _downloads(command)
    if program in _EDIT_IN_PLACE:
        edited = _edited_in_place(command)
        if edited:
            return edited
    if program == "dd":
        return [word.text[3:] for word in arguments if word.text.startswith("of=")]
    code = interpreter_code(command)
    return [match["opened"] or match["path"] for match in _PYTHON_WRITE.finditer(code)]


def written_files(command: Command) -> tuple[str, ...]:
    """Every destination that the command shows, joined to an earlier ``cd``."""

    paths = [word.text for word in command.outputs] + _destinations(command)
    start = "$PWD" if command.cwd is None else command.cwd
    return tuple(resolve(path, start) for path in paths if path)


def places(path: str, start: str) -> tuple[str, ...]:
    """The path from the start directory, then the file that it reaches through links."""

    shown = resolve(path.replace("\\", "/"), start)
    absolute = os.path.expanduser(shown)
    if not absolute.startswith("/"):
        return (shown,)
    try:
        return (shown, os.path.realpath(absolute))
    except (OSError, ValueError):
        return (shown,)
