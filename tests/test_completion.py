from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from tether import completions
from tether.cli import main


def _script_for(
    tmp_path: Path, command: click.Command, app: str = "tether"
) -> Path:
    script = tmp_path / f"{app}.bash"
    script.write_text(
        completions.generate_bash(command, app, "0.3.0"), encoding="utf-8"
    )
    return script


def _complete(
    script: Path, function: str, app: str, words: list[str]
) -> list[str]:
    quoted = " ".join(shlex.quote(word) for word in words)
    code = f"""
    source {shlex.quote(str(script))}
    COMP_WORDS=({quoted})
    COMP_CWORD={len(words) - 1}
    COMPREPLY=()
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    prev="${{COMP_WORDS[COMP_CWORD-1]}}"
    {function} {app} "$cur" "$prev"
    printf '%s\\n' "${{COMPREPLY[@]}}"
    """
    result = subprocess.run(
        ["bash", "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if line]


def _run_completion(
    tmp_path: Path, words: list[str], cword: int | None = None
) -> list[str]:
    script = _script_for(tmp_path, main)
    quoted = " ".join(shlex.quote(word) for word in words)
    index = len(words) - 1 if cword is None else cword
    code = f"""
    source {shlex.quote(str(script))}
    COMP_WORDS=({quoted})
    COMP_CWORD={index}
    COMPREPLY=()
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    prev="${{COMP_WORDS[COMP_CWORD-1]}}"
    _tether_complete tether "$cur" "$prev"
    printf '%s\\n' "${{COMPREPLY[@]}}"
    """
    result = subprocess.run(
        ["bash", "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if line]


def test_completion_path_uses_bash_completion_user_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "BASH_COMPLETION_USER_DIR", f"{tmp_path / 'one'}:{tmp_path / 'two'}"
    )

    assert completions.completion_path("tether") == (
        tmp_path / "one" / "completions" / "tether.bash"
    )


def test_completion_path_skips_empty_user_dir_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BASH_COMPLETION_USER_DIR", f":{tmp_path / 'two'}:")

    assert completions.completion_path("tether") == (
        tmp_path / "two" / "completions" / "tether.bash"
    )


def test_completion_path_uses_xdg_data_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BASH_COMPLETION_USER_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))

    assert completions.completion_path("tether") == (
        tmp_path / "data" / "bash-completion" / "completions" / "tether.bash"
    )


def test_completion_path_falls_back_to_local_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BASH_COMPLETION_USER_DIR", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    assert completions.completion_path("tether") == (
        tmp_path
        / ".local"
        / "share"
        / "bash-completion"
        / "completions"
        / "tether.bash"
    )


def test_completion_path_expands_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BASH_COMPLETION_USER_DIR", "~/completions")

    assert completions.completion_path("tether") == (
        tmp_path / "completions" / "completions" / "tether.bash"
    )


def test_completion_path_is_absolute_for_relative_user_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BASH_COMPLETION_USER_DIR", "relative")

    path = completions.completion_path("tether")

    assert path.is_absolute()
    assert path == tmp_path / "relative" / "completions" / "tether.bash"


def test_install_bash_completion_writes_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BASH_COMPLETION_USER_DIR", str(tmp_path))

    path = completions.install_bash_completion(main, "tether", "0.3.0")

    assert path == tmp_path / "completions" / "tether.bash"
    assert path.exists()
    assert path.stat().st_mode & 0o777 == 0o644
    assert path.read_text(encoding="utf-8").startswith(
        "# bash completion for tether 0.3.0"
    )


def test_install_bash_completion_overwrites_and_removes_legacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BASH_COMPLETION_USER_DIR", str(tmp_path))
    path = tmp_path / "completions" / "tether.bash"
    path.parent.mkdir(parents=True)
    path.write_text("old", encoding="utf-8")
    legacy = tmp_path / "completions" / "tether"
    legacy.write_text("legacy", encoding="utf-8")

    completions.install_bash_completion(main, "tether", "0.3.0")

    assert "old" not in path.read_text(encoding="utf-8")
    assert not legacy.exists()


def test_generated_script_is_static() -> None:
    script = completions.generate_bash(main, "tether", "0.3.0")

    assert "_TETHER_COMPLETE" not in script
    assert "python" not in script.lower()
    assert "_tether_complete" in script
    assert (
        "complete -o nosort -o bashdefault -o default "
        "-F _tether_complete tether" in script
    )
    assert "bash completion for tether 0.3.0" in script
    assert "tether.bash" not in script


def test_generated_script_passes_bash_syntax_check(tmp_path: Path) -> None:
    script = _script_for(tmp_path, main)

    result = subprocess.run(
        ["bash", "-n", str(script)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_completes_subcommands(tmp_path: Path) -> None:
    replies = _run_completion(tmp_path, ["tether", ""])

    assert "run" in replies
    assert "build" in replies
    assert "info" in replies
    assert "shell" in replies
    assert "clean" in replies


def test_completes_root_options(tmp_path: Path) -> None:
    replies = _run_completion(tmp_path, ["tether", "-"])

    assert "-h" in replies
    assert "--help" in replies
    assert "--version" in replies
    assert "--config" in replies
    assert "--completions" in replies
    assert "--color" in replies
    assert "--mount" in replies


def test_completes_subcommand_options(tmp_path: Path) -> None:
    replies = _run_completion(tmp_path, ["tether", "run", "-"])

    assert "--agent" in replies
    assert "--workdir" in replies
    assert "-h" in replies
    assert "--help" in replies
    assert "--config" not in replies


def test_completes_choice_values(tmp_path: Path) -> None:
    replies = _run_completion(tmp_path, ["tether", "run", "--agent", ""])

    assert replies == ["opencode", "claude", "antigravity"]


def test_completes_color_choice(tmp_path: Path) -> None:
    replies = _run_completion(tmp_path, ["tether", "--color", ""])

    assert replies == ["auto", "always", "never"]


def test_completes_option_equals_value(tmp_path: Path) -> None:
    replies = _run_completion(tmp_path, ["tether", "run", "--agent=o"])

    assert replies == ["--agent=opencode"]


def test_completes_directory_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")

    replies = _run_completion(tmp_path, ["tether", "run", "--workdir", ""])

    assert "src" in replies
    assert "file.txt" not in replies


def test_completes_extra_mount_directory_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src").mkdir()

    replies = _run_completion(tmp_path, ["tether", "--mount", ""])

    assert "src" in replies


def test_does_not_complete_options_after_double_dash(tmp_path: Path) -> None:
    replies = _run_completion(tmp_path, ["tether", "run", "--", "-"])

    assert replies == []


def test_hidden_commands_and_options_are_excluded() -> None:
    @click.group()
    def root() -> None:
        pass

    @root.command()
    @click.option("--visible")
    @click.option("--hidden-opt", hidden=True)
    def shown(visible: str | None, hidden_opt: str | None) -> None:
        pass

    @root.command(hidden=True)
    def secret() -> None:
        pass

    script = completions.generate_bash(root, "root", "1.0")

    assert "secret" not in script
    assert "--hidden-opt" not in script
    assert "--visible" in script


def test_options_with_multiple_count_and_nargs(tmp_path: Path) -> None:
    @click.group()
    def root() -> None:
        pass

    @root.command()
    @click.option("--tag", multiple=True)
    @click.option("-v", "--verbose", count=True)
    @click.option("--pair", nargs=2, type=(str, int))
    @click.option("--nums", nargs=2, type=int)
    @click.argument("paths", nargs=-1, type=click.Path())
    def cmd(
        tag: tuple[str, ...],
        verbose: int,
        pair: tuple[str, int],
        nums: tuple[int, int],
        paths: tuple[str, ...],
    ) -> None:
        pass

    script = _script_for(tmp_path, root, "root")
    content = script.read_text(encoding="utf-8")
    assert "--tag" in content
    assert "-v" in content
    assert "--pair" in content
    assert _complete(
        script, "_root_complete", "root", ["root", "cmd", "--pai"]
    ) == ["--pair"]
    _complete(
        script,
        "_root_complete",
        "root",
        ["root", "cmd", "--tag", "one", "-v", "--pair", "1", ""],
    )


def test_cli_completions_writes_file_and_uses_streams(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BASH_COMPLETION_USER_DIR", str(tmp_path))
    monkeypatch.setattr(completions.shutil, "which", lambda _name: "/bin/bash")

    result = CliRunner().invoke(main, ["--completions"])

    path = tmp_path / "completions" / "tether.bash"
    assert result.exit_code == 0
    assert path.exists()
    assert result.stdout.strip() == str(path)
    assert "source" in result.stderr
    assert "warning" not in result.stderr


def test_cli_completions_warns_when_bash_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BASH_COMPLETION_USER_DIR", str(tmp_path))
    monkeypatch.setattr(completions.shutil, "which", lambda _name: None)

    result = CliRunner().invoke(main, ["--completions"])

    assert result.exit_code == 0
    assert "bash was not found" in result.stderr
