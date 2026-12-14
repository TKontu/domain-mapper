"""SITE-712: every ``landscape`` command and option that README.md shows exists in the CLI."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
import typer

from app.cli import app

_README = Path(__file__).resolve().parents[1] / "README.md"
_FENCE = re.compile(r"^```[^\n]*\n(.*?)^```", re.MULTILINE | re.DOTALL)
_INLINE = re.compile(r"`([^`]+)`")
_CALL = re.compile(r"(?:^|\s)landscape\s+(\S.*)")
_NEXT_COMMAND = re.compile(r"\s(?:&&|\|\||\||;)\s")


def _shown_calls(markdown: str) -> list[list[str]]:
    """The arguments of each ``landscape ...`` call in code blocks and inline code."""
    lines: list[str] = []
    for block in _FENCE.findall(markdown):
        lines += re.sub(r"\\\n\s*", " ", block).splitlines()
    lines += [" ".join(code.split()) for code in _INLINE.findall(_FENCE.sub("", markdown))]
    calls = []
    for line in lines:
        for part in _NEXT_COMMAND.split(line):
            if match := _CALL.search(part):
                if args := shlex.split(match[1], comments=True):
                    calls.append(args)
    return calls


def _problems(markdown: str) -> list[str]:
    """Each shown command or option that the Typer app does not have."""
    found = []
    for args in _shown_calls(markdown):
        command = typer.main.get_command(app)
        path = "landscape"
        rest = list(args)
        while subcommands := getattr(command, "commands", None):
            name = rest.pop(0) if rest else "(no subcommand)"
            path += f" {name}"
            if name not in subcommands:
                found.append(f"no such command: {path}")
                break
            command = subcommands[name]
        else:
            known = {"--help"}
            for param in command.params:
                known.update(param.opts, param.secondary_opts)
            options = [arg.split("=", 1)[0] for arg in rest if arg.startswith("--")]
            found += [f"no such option: {path} {o}" for o in options if o not in known]
    return found


def test_readme_shows_only_real_commands_and_options() -> None:
    markdown = _README.read_text(encoding="utf-8")
    assert _shown_calls(markdown), "README.md shows no landscape command; is the parser broken?"
    assert _problems(markdown) == []


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        ("```bash\nlandscape nope --scope x  # why\n```\n", ["no such command: landscape nope"]),
        (
            "```bash\nuv run landscape crawl \\\n  --scope x --nope=1\n```\n",
            ["no such option: landscape crawl --nope"],
        ),
        ("run `landscape crawl\n--nope` now", ["no such option: landscape crawl --nope"]),
        ("`landscape flag nope`", ["no such command: landscape flag nope"]),
        ("`landscape flag list --scope x --open`", []),
        ("the `landscape` command; `landscape assess --no-staged --help`", []),
    ],
)
def test_checker_reports_what_the_cli_lacks(markdown: str, expected: list[str]) -> None:
    assert _problems(markdown) == expected
