"""Running a command on the machine that holds the sessions."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import click
import pytest
from click.testing import CliRunner
from gptme_sessions import remote
from gptme_sessions.config import ConfigError, load_config
from gptme_sessions.reader_cli import cli


@pytest.fixture(autouse=True)
def _no_host_in_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (remote.HOST_ENV, *remote.LOCAL_STORE_ENVS):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    def write(text: str) -> None:
        path = tmp_path / "config.toml"
        path.write_text(text, encoding="utf-8")
        monkeypatch.setenv("GPTME_SESSIONS_CONFIG", str(path))

    return write


def _run(*args: str, code: int = 0):
    """Invoke the CLI with stand-ins for running a command, on a host or here."""
    with (
        patch.object(remote, "run_on", return_value=code) as run_on,
        patch.object(click.Group, "invoke"),
    ):
        result = CliRunner().invoke(cli, list(args))
    return result, [(call.args[0], list(call.args[1])) for call in run_on.call_args_list]


def test_host_option_runs_any_command_there():
    for args in (["stats", "--since", "7d"], ["active"], ["stats", "--help"], []):
        result, calls = _run("--host", "hub", *args)
        assert (result.exit_code, calls) == (0, [("hub", args)])


def test_exit_code_of_the_other_machine_is_returned():
    result, _ = _run("--host", "hub", "stats", "--nope", code=2)
    assert result.exit_code == 2


def test_configured_host_is_for_reads_only(config):
    config('[remote]\nhost = "hub"\n')
    for args in ([], ["stats"], ["search", "two words"], ["search", "--", "--help"]):
        assert _run(*args)[1] == [("hub", args)]
    for args in (["discover", "--since", "1d"], ["sync", "--dry-run"], ["active"]):
        assert _run(*args)[1] == []


def test_environment_host_is_for_reads_only(monkeypatch, tmp_path: Path):
    """Child processes inherit it, so it must not send a write to another machine."""
    monkeypatch.setenv(remote.HOST_ENV, "hub")
    assert _run("stats")[1] == [("hub", ["stats"])]
    for args in (["sync"], ["index"], ["prune", "--apply"], ["post-session"]):
        assert _run(*args)[1] == []
    assert _run("--sessions-dir", str(tmp_path), "stats")[1] == []


def test_configured_reads_exist():
    """A renamed command must not quietly start to read local data."""
    assert remote.READS <= set(cli.list_commands(None))  # type: ignore[arg-type]


def test_this_machine_can_still_be_asked(config, monkeypatch, tmp_path: Path):
    config('[remote]\nhost = "hub"\n')
    assert _run("--host", "local", "stats")[1] == []
    assert _run("--sessions-dir", str(tmp_path), "stats")[1] == []
    assert _run("stats", "--help")[1] == []
    for name in remote.LOCAL_STORE_ENVS:
        with monkeypatch.context() as env:
            env.setenv(name, str(tmp_path / "store"))
            assert _run("stats")[1] == []
    monkeypatch.setenv(remote.HOST_ENV, "local")
    assert _run("stats")[1] == []


def test_option_wins_over_environment_over_config(config, monkeypatch):
    config('[remote]\nhost = "hub"\n')
    monkeypatch.setenv(remote.HOST_ENV, "other")
    assert _run("stats")[1] == [("other", ["stats"])]
    assert _run("--host", "third", "stats")[1] == [("third", ["stats"])]


def test_sessions_dir_goes_along_with_a_host():
    assert _run("--host", "hub", "--sessions-dir", "/srv/x", "stats")[1] == [
        ("hub", ["--sessions-dir", "/srv/x", "stats"])
    ]


@pytest.mark.parametrize("value", ['"-oProxyCommand=x"', '""', "3", "[]"])
def test_a_bad_host_in_the_config_is_an_error(config, value: str):
    config(f"[remote]\nhost = {value}\n")
    with pytest.raises(ConfigError, match="remote.host"):
        load_config()


BAD_ROOT = '[[roots]]\nharness = "nope"\npath = "/x"\n'


@pytest.mark.parametrize(
    "text",
    [
        BAD_ROOT,
        'archives = [\n  "remote-backup",\n  "remote"]\n' + BAD_ROOT,
        "[[roots]\n",  # not TOML
    ],
)
def test_a_mistake_in_a_config_without_a_host_does_not_stop_a_read(config, caplog, text: str):
    config(text)
    result, calls = _run("stats")
    assert (result.exit_code, calls) == (0, [])
    assert "Ignoring the gptme-sessions config file" in caplog.text


@pytest.mark.parametrize(
    "text",
    [
        '[remote]\nhost = "hub"\n' + BAD_ROOT,
        'remote.host = "hub"\n' + BAD_ROOT,
        '[remote]\nhots = "hub"\n',
        '[[remote]]\nhost = "hub"\n',
        '"remote".host = "hub"\n' + BAD_ROOT,
        '[remote]\nhost = "hub\n',
        '"remote".host = "hub"\n[[roots]\n',
    ],
)
def test_a_mistake_in_a_config_with_a_host_stops_a_read(config, text: str):
    """Local data would look like the other machine's answer."""
    config(text)
    result, calls = _run("stats")
    assert (result.exit_code, calls) == (1, [])
    assert "config.toml" in result.output
    assert _run("--host", "local", "stats")[0].exit_code == 0
    assert _run("sync")[0].exit_code == 0


def test_an_empty_host_is_an_error_not_the_default(config):
    config('[remote]\nhost = "hub"\n')
    for command in ("stats", "sync"):
        result, calls = _run("--host", "", command)
        assert (result.exit_code, calls) == (2, [])


def test_an_ssh_option_is_not_a_host():
    with patch.object(subprocess, "run") as run:
        result = CliRunner().invoke(cli, ["--host=-oProxyCommand=x", "stats"])
    assert result.exit_code == 2
    assert not run.called


def test_arguments_arrive_as_they_were_given(monkeypatch, tmp_path: Path):
    """Through a real shell, with a stand-in for ssh that runs the command here."""
    bin_dir = tmp_path / "bin"
    installed = tmp_path / "home/.local/bin"
    bin_dir.mkdir()
    installed.mkdir(parents=True)
    out = tmp_path / "out"
    (bin_dir / "ssh").write_text(
        '#!/bin/sh\nwhile [ "$1" != "--" ]; do shift; done\nshift 2\nexec $*\n', encoding="utf-8"
    )
    (installed / "gptme-sessions").write_text(
        '#!/bin/sh\n{ echo "$GPTME_SESSIONS_HOST"; printf "%s\\0" "$@"; cat; } > "$OUT"\nexit 3\n',
        encoding="utf-8",
    )
    for script in (bin_dir / "ssh", installed / "gptme-sessions"):
        script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OUT", str(out))
    args = ["sql", "SELECT 'a\\b' \"c\" -- $HOME `id` ~ *", "", "två\nrader"]
    assert remote.run_on("hub", args) == 3
    first, rest = out.read_text(encoding="utf-8").split("\n", 1)
    assert first == "local"  # so that the other machine does not pass it on
    assert rest.split("\0") == [*args, ""]


def test_failed_ssh_is_an_error_not_local_data():
    failed = subprocess.CompletedProcess([], 255)
    with patch.object(subprocess, "run", return_value=failed):
        result = CliRunner().invoke(cli, ["--host", "hub", "stats"])
    assert result.exit_code == 1
    assert "ssh to hub failed" in result.output
    assert "--host local" in result.output
