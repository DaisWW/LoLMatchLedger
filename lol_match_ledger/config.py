"""Defaults < optional TOML file < explicit command-line overrides."""

import math
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

from .errors import LedgerError


@dataclass(frozen=True)
class Settings:
    db: Path = Path("data/ledger.sqlite3")
    credentials: Path = Path(".secrets/tencent.json")
    target: Path = Path("data/tencent-target.json")
    port: int = 8765
    sqlite_timeout: float = 5.0
    tencent_timeout: float = 30.0

    @property
    def sync_state(self) -> Path:
        if self.target.name == "tencent-target.json":
            return self.target.with_name("tencent-sync.json")
        return self.target.with_name(self.target.stem + "-sync.json")


FIELDS = {
    "ledger": {"path": "db", "timeout": "sqlite_timeout"},
    "web": {"port": "port"},
    "tencent": {"credentials": "credentials", "target": "target", "timeout": "tencent_timeout"},
}
PATH_FIELDS = ("db", "credentials", "target")


def load_settings(config: str | Path | None = None, **overrides) -> Settings:
    base = Path.cwd()
    path = Path(config).expanduser() if config is not None else base / "config.toml"
    values = {}
    if config is not None or path.exists():
        try:
            document = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except (tomllib.TOMLDecodeError, UnicodeError):
            raise LedgerError(f"TOML 配置格式无效：{path}") from None
        base = path.resolve().parent
        for section, entries in document.items():
            if section not in FIELDS or not isinstance(entries, dict):
                raise LedgerError(f"未知配置段：{section}")
            for key, value in entries.items():
                if key not in FIELDS[section]:
                    raise LedgerError(f"未知配置项：{section}.{key}")
                values[FIELDS[section][key]] = value

    settings = replace(Settings(), **values)
    updates = {name: _path(getattr(settings, name), base, name) for name in PATH_FIELDS}
    # Explicit paths are relative to the caller, not to the configuration file.
    for name, value in overrides.items():
        if value is not None:
            updates[name] = _path(value, Path.cwd(), name) if name in PATH_FIELDS else value
    settings = replace(settings, **updates)
    if type(settings.port) is not int or not 0 <= settings.port <= 65535:
        raise LedgerError("web.port 必须是 0 到 65535 之间的整数")
    for name in ("sqlite_timeout", "tencent_timeout"):
        value = getattr(settings, name)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise LedgerError(f"{name} 必须是正数秒数")
    return settings


def _path(value, base: Path, field: str) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise LedgerError(f"{field} 必须是非空文件路径")
    path = Path(value).expanduser()
    return (base / path).resolve()
