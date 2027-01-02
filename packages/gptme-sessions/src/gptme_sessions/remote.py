"""Run a command on the machine that holds the sessions, over ssh.

One machine can hold the index and the records of several (see ``[[roots]]``).
``gptme-sessions --host HUB stats`` runs there. With ``remote.host`` in the
config file, the commands that only read the index or the records do so by
default, so every machine gives the same answers.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import click

from .config import configured_remote_host
from .session_index import INDEX_ENV

HOST_ENV = "GPTME_SESSIONS_HOST"
LOCAL = "local"
#: Naming a store or an index on this machine keeps reads here.
LOCAL_STORE_ENVS = ("GPTME_SESSIONS_DIR", INDEX_ENV)

#: What a default host applies to: reads of the index and the records. Commands
#: that write, or that look at this machine's files and processes, stay here.
READS = frozenset(
    {
        "compare",
        "cost",
        "query",
        "read",
        "refs",
        "runs",
        "schema",
        "search",
        "show",
        "sql",
        "stats",
        "thread",
        "threads",
    }
)

# No connection, a connection that broke, or a command there that was killed.
_SSH_FAILED = 255


def choose_host(option: str | None, command: str | None, sessions_dir: Path | None) -> str | None:
    """The ssh destination to run ``command`` on, or None for this machine.

    ``--host`` names a machine for any command. The environment variable, which
    child processes inherit, and the config file are defaults for reads only,
    unless a local store or index is given.
    """
    host = option
    if host is not None:
        if not host.strip():  # such as an unset variable in a script
            raise click.BadParameter("empty host name", param_hint="'--host'")
    else:
        if sessions_dir is not None or any(map(os.environ.get, LOCAL_STORE_ENVS)):
            return None
        if command is not None and command not in READS:
            return None
        host = os.environ.get(HOST_ENV) or configured_remote_host()
    return None if host == LOCAL else host


def run_on(host: str, args: Sequence[str]) -> int:
    """Run ``gptme-sessions ARGS`` on ``host`` and return its exit code."""
    if host.startswith("-"):  # ssh would take it for an option
        raise click.BadParameter(f"not a host name: {host!r}", param_hint="'--host'")
    # The script goes through stdin, because the login shell there may be one that
    # quotes differently (fish). A command run by ssh often lacks ~/.local/bin,
    # where uv and pipx install. The variable stops that machine from passing it on.
    script = (
        f'PATH="$HOME/.local/bin:$PATH" {HOST_ENV}={LOCAL} '
        f"exec gptme-sessions {shlex.join(args)} </dev/null\n"
    )
    try:
        done = subprocess.run(
            ["ssh", "-T", "-o", "ConnectTimeout=10", "--", host, "sh", "-s"],
            input=script,
            encoding="utf-8",
        )
    except FileNotFoundError as exc:
        raise click.ClickException("ssh is not installed") from exc
    if done.returncode == _SSH_FAILED:
        raise click.ClickException(
            f"ssh to {host} failed, so any output above is incomplete "
            f"(--host {LOCAL} reads the sessions of this machine)"
        )
    return done.returncode


def note_default(host: str) -> None:
    """Say where the numbers come from when a default chose the machine."""
    if sys.stderr.isatty():
        click.echo(f"From {host} (--host {LOCAL} for this machine)\n", err=True)
