"""Loading and resolving the tether configuration file."""

from __future__ import annotations

import os
import tomllib
import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from platformdirs import user_config_dir

from tether.harnesses import DEFAULT_AGENT, HARNESSES
from tether.util import (
    container_path_for,
    container_path_for_extra_mount,
    expand_host_path,
    looks_like_file,
)

APP_NAME = "tether"
KNOWN_TOP_LEVEL = {"default", "deafault", "docker", *HARNESSES}
KNOWN_SECTION_KEYS = {"args", "mount"}
KNOWN_DOCKER_KEYS = {"extra_args"}


def config_path() -> Path:
    """Return the platform's default config file path."""
    return Path(user_config_dir(APP_NAME)) / "config.toml"


CONFIG_TEMPLATE = """\
# tether configuration
#
# `default` selects the harness used by `tether run` when --agent is omitted.
# Each section lists host paths bind-mounted into the container so that
# settings, prompts and history survive between sessions. `~` and environment
# variables are expanded. Missing directories are created on first run; missing
# files are skipped.
#
# `args` sets the arguments passed to the harness when it starts. Omit it to
# use the harness defaults. tether always adds --standalone to opencode so each
# container runs its own private server.

default = "opencode"

[docker]
# Extra arguments passed to `docker run` before the image name, for every
# harness. For example, make the host reachable from the container so it can
# use a host-run Ollama server:
# extra_args = ["--add-host=host.docker.internal:host-gateway"]
extra_args = []

[opencode]
args = ["--auto"]
mount = [
    "~/.config/opencode",
    "~/.local/share/opencode",
    "~/.local/state/opencode",
    "~/.cache/opencode",
]

[claude]
mount = [
    "~/.claude",
    "~/.claude.json",
    "~/.config/claude",
]

[antigravity]
mount = [
    "~/.gemini/antigravity-cli",
    "~/.antigravity",
]
"""


class ConfigError(RuntimeError):
    """Raised when the configuration file is malformed."""


@dataclass
class Config:
    path: Path
    default_agent: str
    mounts: dict[str, list[str]]
    args: dict[str, list[str]] = field(default_factory=dict)
    docker_args: list[str] = field(default_factory=list)

    def raw_mounts_for(self, agent: str) -> list[str]:
        return list(self.mounts.get(agent, HARNESSES[agent].default_mounts))

    def args_for(self, agent: str) -> list[str]:
        return list(self.args.get(agent, HARNESSES[agent].default_args))


def load_config(path: Path | None = None, *, create: bool = True) -> Config:
    """Load the config file, creating it with defaults if it does not exist."""
    target = Path(path) if path is not None else config_path()

    if target.exists():
        try:
            with target.open("rb") as handle:
                data = tomllib.load(handle)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"Invalid TOML in {target}: {exc}") from exc
    else:
        if create:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(CONFIG_TEMPLATE, encoding="utf-8")
            target.chmod(0o600)
        data = tomllib.loads(CONFIG_TEMPLATE)

    _warn_unknown_keys(data, target)

    default_agent = data.get("default") or data.get("deafault") or DEFAULT_AGENT
    if not isinstance(default_agent, str):
        raise ConfigError("[default] must be a string.")
    if default_agent not in HARNESSES:
        warnings.warn(
            f"Unknown default harness {default_agent!r}; falling back to "
            f"{DEFAULT_AGENT!r}.",
            stacklevel=2,
        )
        default_agent = DEFAULT_AGENT

    mounts: dict[str, list[str]] = {}
    args: dict[str, list[str]] = {}
    for name, harness in HARNESSES.items():
        section = data.get(name)
        if section is None:
            mounts[name] = list(harness.default_mounts)
            continue
        if not isinstance(section, dict):
            raise ConfigError(f"Section [{name}] must be a table.")
        mounts[name] = _string_list(
            section.get("mount"), harness.default_mounts, name, "mount"
        )
        raw_args = section.get("args")
        if raw_args is not None:
            args[name] = _string_list(
                raw_args, harness.default_args, name, "args"
            )

    docker_section = data.get("docker", {})
    if not isinstance(docker_section, dict):
        raise ConfigError("[docker] must be a table.")
    docker_args = _string_list(
        docker_section.get("extra_args"), (), "docker", "extra_args"
    )

    return Config(
        path=target,
        default_agent=default_agent,
        mounts=mounts,
        args=args,
        docker_args=docker_args,
    )


def _warn_unknown_keys(data: dict[str, object], path: Path) -> None:
    for key in data:
        if key not in KNOWN_TOP_LEVEL:
            warnings.warn(
                f"Unknown key {key!r} in {path}; ignoring it.",
                stacklevel=3,
            )
    for name in HARNESSES:
        section = data.get(name)
        if not isinstance(section, dict):
            continue
        for key in section:
            if key not in KNOWN_SECTION_KEYS:
                warnings.warn(
                    f"Unknown key {key!r} in [{name}] in {path}; ignoring it.",
                    stacklevel=3,
                )
    docker_section = data.get("docker")
    if isinstance(docker_section, dict):
        for key in docker_section:
            if key not in KNOWN_DOCKER_KEYS:
                warnings.warn(
                    f"Unknown key {key!r} in [docker] in {path}; ignoring it.",
                    stacklevel=3,
                )


def _string_list(
    value: object, default: tuple[str, ...], agent: str, key: str
) -> list[str]:
    if value is None:
        return list(default)
    if not isinstance(value, list) or not all(
        isinstance(item, str) for item in value
    ):
        raise ConfigError(f"[{agent}].{key} must be a list of strings.")
    return list(value)


def resolve_mounts(
    config: Config,
    agent: str,
    *,
    create_missing: bool = True,
    extra_mounts: Sequence[Path] = (),
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Resolve host mount paths for ``agent``.

    Returns ``(mounts, skipped)`` where ``mounts`` is a list of
    ``(host_path, container_path)`` pairs and ``skipped`` records paths that
    could not be mounted with a reason.

    ``extra_mounts`` are additional directories for the current invocation,
    such as those supplied with ``tether --mount``. They must already exist;
    unlike configured mounts they are never created. They are mounted under
    :data:`tether.util.CONTAINER_MOUNT_ROOT` at their absolute host path, so
    they cannot shadow existing container directories.

    The bind source is resolved (following symlinks) while the container path is
    derived from the logical path, so a symlinked mount directory still lands
    where the harness looks for it.

    For configured mounts, top-level symlinks that point *outside* the directory
    are also mounted at the path they resolve to inside the container (Docker
    does not follow symlinks within a bind-mounted tree). Extra mounts do not
    follow outward symlinks, so they cannot create mounts outside their
    dedicated container root.
    """
    mounts: list[tuple[str, str]] = []
    skipped: list[tuple[str, str]] = []
    seen_hosts: set[str] = set()
    seen_containers: set[str] = set()
    base = config.path.parent

    def add(host: Path, container: str) -> None:
        host_str = str(host)
        if host_str in seen_hosts or container in seen_containers:
            return
        seen_hosts.add(host_str)
        seen_containers.add(container)
        mounts.append((host_str, container))

    def resolve(
        raw: str,
        mount_base: Path,
        *,
        create: bool,
        container_for: Callable[[Path], str] = container_path_for,
        follow_symlinks: bool = True,
    ) -> None:
        logical = expand_host_path(raw, mount_base)

        if logical.is_symlink() and not logical.exists():
            skipped.append((raw, "broken symlink"))
            return

        if not logical.exists():
            if looks_like_file(logical):
                skipped.append((raw, "file does not exist"))
                return
            if create:
                logical.mkdir(parents=True, exist_ok=True)
            else:
                skipped.append((raw, "does not exist"))
                return

        container = container_for(logical)
        source = logical.resolve()
        add(source, container)

        if source.is_dir():
            _add_symlink_mounts(
                source,
                container,
                add,
                skipped,
                follow_outward=follow_symlinks,
            )

    for raw in config.raw_mounts_for(agent):
        resolve(raw, base, create=create_missing)
    for extra in extra_mounts:
        resolve(
            str(extra),
            Path.cwd(),
            create=False,
            container_for=container_path_for_extra_mount,
            follow_symlinks=False,
        )

    return mounts, skipped


def _add_symlink_mounts(
    host_dir: Path,
    container_dir: str,
    add: Callable[[Path, str], None],
    skipped: list[tuple[str, str]],
    *,
    follow_outward: bool = True,
) -> None:
    """Bind-mount top-level symlinks inside ``host_dir`` so they resolve.

    Docker copies symlinks in a bind-mounted tree verbatim, so a link pointing
    outside the tree dangles in the container. Each such link gets one extra
    mount of its resolved target at the path the link resolves to *inside* the
    container. With ``follow_outward=False`` those targets are reported instead
    of mounted, keeping the mount confined to its container root.
    """
    try:
        entries = sorted(host_dir.iterdir())
    except OSError as exc:
        skipped.append((str(host_dir), f"cannot scan directory: {exc}"))
        return

    for entry in entries:
        if not entry.is_symlink():
            continue

        target = Path(os.path.realpath(entry))
        if not target.exists():
            skipped.append((str(entry), "broken symlink"))
            continue

        try:
            target.relative_to(host_dir)
        except ValueError:
            pass
        else:
            continue  # stays inside the mounted tree, so it already resolves

        if not follow_outward:
            skipped.append((str(entry), "symlink target is outside the mount"))
            continue

        link = os.readlink(entry)
        if os.path.isabs(link):
            destination = os.path.normpath(link)
        else:
            container_entry = Path(container_dir) / entry.name
            destination = os.path.normpath(
                os.path.join(container_entry.parent, link)
            )

        add(target, destination)
