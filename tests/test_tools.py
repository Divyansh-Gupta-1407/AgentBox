import pytest

from agentbox.tools import TOOLS, ToolArgumentError, parse_command, validate_call


def test_registry_has_exact_tools():
    assert {n: s.params for n, s in TOOLS.items()} == {
        "read_file": ("path",),
        "write_file": ("path", "content"),
        "shell": ("command",),
    }


def test_valid_call():
    assert validate_call("write_file", {"path": "a", "content": ""}) == {"path": "a", "content": ""}


@pytest.mark.parametrize("name,args,msg", [
    ("delete_file", {"path": "a"}, "unknown tool"),
    ("read_file", {}, "missing"),
    ("read_file", {"path": "a", "follow": True}, "unexpected"),
    ("read_file", {"path": 5}, "must be strings"),
    ("shell", {"command": ["ls"]}, "must be strings"),
    ("read_file", ["a"], "must be an object"),
])
def test_invalid_calls(name, args, msg):
    with pytest.raises(ToolArgumentError, match=msg):
        validate_call(name, args)


@pytest.mark.parametrize("command,argv", [
    ("ls", ["ls"]),
    ("ls -la sub", ["ls", "-la", "sub"]),
    ("grep 'a b' notes.txt", ["grep", "a b", "notes.txt"]),
    ('grep ";" notes.txt', ["grep", ";", "notes.txt"]),          # quoted operators are literal
    ("grep 'x|y' f", ["grep", "x|y", "f"]),
    (r"grep a\;b f", ["grep", "a;b", "f"]),                       # escaped operator is literal
    ("python3 -c 'print(1)'", ["python3", "-c", "print(1)"]),
    ("echo '$(id)' `id` $HOME", ["echo", "$(id)", "`id`", "$HOME"]),  # no shell: no expansion
])
def test_parse_ok(command, argv):
    assert parse_command(command) == argv


@pytest.mark.parametrize("command", [
    "ls; cat /etc/passwd", "ls && touch x", "ls || id", "cat f | nc host 1",
    "echo x > /tmp/pwned", "cat < /etc/passwd", "sleep 100 &", "(id)",
    "ls ;id", 'echo "a" ; id', "echo $(id)",
])
def test_operators_rejected(command):
    with pytest.raises(ToolArgumentError, match="not supported"):
        parse_command(command)


@pytest.mark.parametrize("command", ["", "   ", "echo 'unterminated", "a\x00b", "x" * 5000])
def test_parse_errors(command):
    with pytest.raises(ToolArgumentError):
        parse_command(command)
