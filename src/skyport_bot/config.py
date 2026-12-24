"""Settings from ~/.config/skyport-bot/config.toml and the secret files beside it."""

from __future__ import annotations

import os
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DIR = Path.home() / ".config" / "skyport-bot"
DEFAULT_REACTION = "\N{MEMO}"


class ConfigError(Exception):
    pass


def default_data_dir() -> Path:
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "skyport-bot"


@dataclass(frozen=True)
class Config:
    config_dir: Path = DEFAULT_DIR
    guild_id: int | None = None
    # Role names or ids allowed to use the feedback commands, besides the server owner and administrators.
    # Empty: anyone with Manage Messages, the commands' default_member_permissions.
    feedback_roles: tuple[str, ...] = ()
    github_repo: str | None = None
    data_dir: Path = field(default_factory=default_data_dir)
    reaction: str = DEFAULT_REACTION

    @property
    def token_file(self) -> Path:
        return self.config_dir / "token"

    @property
    def github_token_file(self) -> Path:
        return self.config_dir / "github-token"

    @property
    def issue_repo(self) -> str:
        if self.github_repo is None:
            raise ConfigError(f"{self.config_dir / 'config.toml'}: set github_repo to the repository that gets the issues")
        return self.github_repo

    @property
    def feedback_file(self) -> Path:
        return self.data_dir / "feedback.jsonl"

    @property
    def drafts_file(self) -> Path:
        return self.data_dir / "drafts.json"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def export_dir(self) -> Path:
        return self.data_dir / "exports"


def load_config(path: Path | None = None) -> Config:
    """Reads config.toml; a missing file gives the defaults."""
    if path is None:
        env = os.environ.get("SKYPORT_BOT_CONFIG")
        path = Path(env) if env else DEFAULT_DIR / "config.toml"
    if not path.exists():
        return Config(config_dir=path.parent)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from e

    known = {"guild_id", "feedback_roles", "github_repo", "data_dir", "reaction"}
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"{path}: unknown keys {sorted(unknown)}")

    guild_id = raw.get("guild_id")
    if guild_id is not None and not isinstance(guild_id, int):
        guild_id = _parse_int(guild_id, path, "guild_id")
    roles = raw.get("feedback_roles", [])
    if not isinstance(roles, list):
        raise ConfigError(f"{path}: feedback_roles must be a list of role names or ids")
    repo = raw.get("github_repo")
    if repo is not None and repo.count("/") != 1:
        raise ConfigError(f"{path}: github_repo must look like owner/name")
    data_dir = Path(os.path.expanduser(raw["data_dir"])) if "data_dir" in raw else default_data_dir()
    return Config(
        config_dir=path.parent,
        guild_id=guild_id,
        feedback_roles=tuple(str(r) for r in roles),
        github_repo=repo,
        data_dir=data_dir,
        reaction=raw.get("reaction", DEFAULT_REACTION),
    )


def _parse_int(value: object, path: Path, key: str) -> int:
    try:
        return int(str(value))
    except ValueError as e:
        raise ConfigError(f"{path}: {key} must be a number") from e


def read_secret(path: Path, what: str) -> str:
    """Reads a one-line secret, refusing a file that others can read. Never logs the value."""
    try:
        st = path.stat()
    except FileNotFoundError as e:
        raise ConfigError(f"{what} missing: {path} (see SETUP.md)") from e
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ConfigError(f"{what} {path} is readable by others; run: chmod 600 {path}")
    value = path.read_text(encoding="utf-8").strip()
    if not value or "\n" in value:
        raise ConfigError(f"{what} {path} must hold exactly one line")
    return value
