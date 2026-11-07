"""Reusable screenshot entry and isolated previews; recognition stays with the AI."""

import hashlib
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path

from .domain import integer, normalize_series, record, text
from .errors import LedgerError
from .ledger import Ledger
from .tencent.images import read_png


@contextmanager
def preview_ledger(path, timeout):
    with tempfile.TemporaryDirectory(prefix="lol-ledger-preview-") as directory:
        snapshot = Path(directory) / "ledger.sqlite3"
        path = Path(path).resolve()
        if path.exists():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=timeout)) as source:
                with closing(sqlite3.connect(snapshot)) as destination:
                    source.backup(destination)
        with Ledger(snapshot, timeout=timeout) as ledger:
            yield ledger


def import_entry(ledger, document, dry_run):
    extra = document.keys() - {"series", "games", "winner_reward", "dry_run", "sync"}
    if extra:
        raise LedgerError(f"未知整场录入字段：{', '.join(sorted(extra))}")
    document = deepcopy(document)
    series = normalize_series(document.get("series"))
    games = document.get("games")
    if not isinstance(games, list) or not games:
        raise LedgerError("整场录入 games 必须包含至少一局")
    images = {}
    for game in games:
        record(game, "小局")
        number = integer(game.get("game_number"), "game_number", 1)
        data, _, _ = read_png(text(game.get("source"), "source 截图来源"))
        digest = hashlib.sha256(data).hexdigest()
        path = Path("screenshots") / series["played_on"] / f"game-{number}-{digest}.png"
        if any(part.casefold() == ".secrets" for part in path.resolve().parts):
            raise LedgerError("截图路径不能指向 .secrets 目录")
        if path.exists() and path.read_bytes() != data:
            raise LedgerError(f"归档原图内容冲突：{path}")
        images[path] = data
        game["source"] = path.as_posix()
    if not dry_run:
        for path, data in images.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with path.open("xb") as output:
                    output.write(data)
            except FileExistsError:
                if path.read_bytes() != data:
                    raise LedgerError(f"归档原图内容冲突：{path}") from None
    result = ledger.import_entry(document)
    result.update(dry_run=dry_run, local_saved=not dry_run,
                  screenshots=[{"source": path.as_posix(), "sha256": hashlib.sha256(data).hexdigest()}
                               for path, data in images.items()])
    return result
