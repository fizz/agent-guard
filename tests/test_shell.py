"""The shell reader: which programs run, with which words, and what they write."""

from __future__ import annotations

import pytest

from agent_guard.shell import ShellSyntaxError, read_commands
from agent_guard.writes import written_files


def lines(text: str) -> list[str]:
    return [" ".join(word.text for word in command.words) for command in read_commands(text)]


def writes(text: str) -> list[str]:
    return [path for command in read_commands(text) for path in written_files(command)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ls -la && git status; pwd", ["ls -la", "git status", "pwd"]),
        ("echo 'a; b' \"c && d\"", ["echo a; b c && d"]),
        ("ls # not; this", ["ls"]),
        ("one \\\n  two", ["one two"]),
        ("name=value; run $name '$name' \"$name\"", ["run value $name value"]),
        ("run $empty", ["run $empty"]),
        ("empty=; $empty run", ["run"]),
        ("case $x in a|b) run one;; *) run two;; esac", ["run one", "run two"]),
        ("case $x in\n  approve|deny) run one;;\nesac", ["run one"]),
        ("say() { run one; }; say", ["run one", "say"]),
        ("list=(a 'b c'); run", ["run"]),
        ("(( 1 > 2 )); run", ["run"]),
        ("run $'a\\tb'", ["run a\tb"]),
        ("FOO=1 env -i BAR=2 run x", ["run x"]),
        ("sh script.sh", ["sh script.sh"]),
        ("a=(run 'b c'); a+=(d); \"${a[@]}\"", ["run b c d"]),
        ("dir=$HOME/x; run $dir", ["run $HOME/x"]),
        ("echo $((1 + (2 * 3))); run", ["echo $((1 + (2 * 3)))", "run"]),
        ("[[ $x =~ ^(a|b)$ && c < d ]] || run", ["[[ $x =~ ^ a b $ c d ]]", "run"]),
        ("case $x in (a) one;; b) (two);; esac; three", ["one", "two", "three"]),
        ("run $'\\x41b\\u00e9\\U0001F600'", ["run Ab\u00e9\U0001f600"]),
        ("bash -o pipefail -c 'run x'", ["bash -o pipefail -c run x", "run x"]),
        ("", []),
        ("x=; case $x in a) one;; esac", ["one"]),
        # An unfinished script in a variable does not hide the commands around it.
        ('x="$y \'"; eval "$x"; run', ["eval $y '", "run"]),
        ("run \"${x%'\"'}\" ${x#\\'}; two", ["run ${x%'\"'} ${x#\\'}", "two"]),
    ],
)
def test_the_programs_of_a_command_line(text, expected):
    assert lines(text) == expected


def test_a_word_that_only_the_shell_can_resolve_is_marked():
    command = read_commands('run plain "$HOME/x" "$(date)" "$(echo known)"')[-1]
    assert [word.dynamic for word in command.words] == [False, False, True, True, False]
    assert command.words[-1].text == "known"


def test_a_directory_change_ends_with_its_subshell():
    commands = read_commands("(cd /srv && one); two; cd /opt/app; cd ..; three; cd $x; four")
    where = {command.program: command.cwd for command in commands}
    assert where["one"] == "/srv"
    assert where["two"] == ""
    assert where["three"] == "/opt"
    assert where["four"] == "$x"
    assert read_commands("cd $(pwd); five")[-1].cwd is None
    assert read_commands("pushd /srv; popd; six")[-1].cwd is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("run > a 2> b >> c &> d 2>&1 < e", ["a", "b", "c", "d"]),
        ("cat <<'EOF' > a; run > b\nx > c\nEOF", ["a", "b"]),
        ("cat <<-EOF\n\tx > c\n\tEOF\nrun > d", ["d"]),
        ("cp -r one two three", ["three", "three/one", "three/two"]),
        ("cp one two", ["two"]),
        ("mv a/one two/", ["two", "two/one"]),
        ("ln -s target", []),
        ("cd /srv; touch a ../b", ["/srv/a", "/b"]),
        ("curl -o- https://example.test", ["-"]),
        ("cd /srv; curl -O https://example.test/a", ["/srv"]),
        ("sed -i.bak -e s/a/b/ one two", ["one", "two"]),
        ("sed -n p one", []),
    ],
)
def test_the_files_that_a_command_writes(text, expected):
    assert writes(text) == expected


@pytest.mark.parametrize(
    "text", ["echo 'x", 'echo "x', "echo $(x", "echo `x", "(x", "${x", "x >", "x)", "[[ a"]
)
def test_incomplete_syntax_is_an_error(text):
    with pytest.raises(ShellSyntaxError):
        read_commands(text)


def test_a_loop_is_read_once_for_each_value():
    assert lines("for x in a b c; do run $x; done") == ["run $x", "run a", "run b", "run c"]


@pytest.mark.parametrize("text", ["$(" * 50, "(" * 100_000, "eval " * 50 + "x"])
def test_deep_nesting_is_an_error(text):
    with pytest.raises(ShellSyntaxError):
        read_commands(text)
