"""Shared use cases for the CLI and local HTTP entry points."""

import os
import sqlite3
from urllib.parse import urlsplit

from .config import Settings
from .domain import boolean, record, text
from .entry import import_entry, preview_ledger
from .errors import LedgerError, SyncFailed
from .jsonio import load_json, save_json
from .ledger import Ledger
from .reports import entry_context, game_revisions, public_report
from .tencent.auth import authorize, configure_token, read_credentials, refresh
from .tencent.client import TencentClient
from .tencent.mcp import TencentMcpClient
from .tencent.sync import sync
from .tencent.tables import tables


class Application:
    def __init__(self, settings: Settings):
        self.settings = settings

    def execute(self, command: str, document: dict | None = None) -> dict:
        document = {} if document is None else record(document, "请求")
        settings = self.settings
        if command == "auth-token":
            return configure_token(settings.credentials)
        if command == "auth":
            return authorize(settings.credentials, text(document.get("client_id"), "client_id"),
                             text(document.get("redirect_uri"), "redirect_uri"), settings.tencent_timeout)
        if command == "refresh":
            return refresh(settings.credentials, settings.tencent_timeout)
        if command == "tencent-create":
            if settings.target.exists():
                raise LedgerError("目标表格配置已存在，避免重复创建；请执行 sync")
            result = self._client().create_document(text(document.get("title", "LOL 比赛账本"), "title"))
            save_json(settings.target, result)
            return result
        if command == "tencent-sheets":
            return {"sheets": self._client().sheets(self._target()["file_id"])}

        sync_after = boolean(document.get("sync", False), "sync")
        dry_run = command == "entry" and boolean(document.get("dry_run", False), "dry_run")
        if dry_run and sync_after:
            raise LedgerError("--dry-run 不能与 --sync 同时使用")
        store = (preview_ledger(settings.db, settings.sqlite_timeout) if dry_run else
                 Ledger(settings.db, timeout=settings.sqlite_timeout))
        with store as ledger:
            if command == "init":
                result = {"initialized": True}
            elif command == "state":
                report = ledger.report()
                result = {"report": public_report(report), "player_refs": {p["name"]: p["id"] for p in report["players"]},
                          "game_revisions": game_revisions(report),
                          "tencent": self.tencent_status()}
            elif command == "players":
                result = ledger.import_players(document)
            elif command == "series":
                result = ledger.add_series(document)
            elif command == "import":
                result = ledger.import_games(document.get("games"), document.get("replace", False))
            elif command == "entry":
                result = import_entry(ledger, document, dry_run)
            elif command == "positions":
                result = ledger.import_positions(document.get("games"), document.get("replace", False))
            elif command == "reward":
                if "paid" in document:
                    raise LedgerError("奖金只登记金额，不再接收 paid 发放状态")
                reference = document.get("player_id") if "previous_name" in document else document.get("name", document.get("player_id"))
                result = ledger.set_reward(document.get("series_id"), reference, document.get("amount"),
                                           document.get("previous_name"))
            elif command == "delete-game":
                result = ledger.delete_game(document.get("series_id"), document.get("game_number"),
                                            document.get("expected_revision"))
            elif command == "delete-reward":
                reference = document.get("player_id") if "previous_name" in document else document.get("name", document.get("player_id"))
                result = ledger.delete_reward(document.get("series_id"), reference, document.get("previous_name"))
            elif command == "report":
                result = public_report(ledger.report())
                if boolean(document.get("summary", False), "summary"):
                    result = {"players": result["players"], "series": result["series"]}
            elif command == "context":
                series_id = document.get("series_id")
                result = entry_context(ledger.report(), text(series_id, "series_id") if series_id is not None else None)
            elif command == "sync-preview":
                result = {"tables": tables(ledger.report())}
            elif command == "sync":
                result = self._publish(ledger)
            else:
                raise LedgerError(f"未知操作：{command}")
            if sync_after and command in ("import", "positions", "reward", "entry"):
                try:
                    result["sync"] = self._publish(ledger)
                except (LedgerError, OSError, sqlite3.Error) as error:
                    raise SyncFailed(str(error), ["python", "-m", "lol_match_ledger", "--db", str(settings.db),
                                                  "--credentials", str(settings.credentials), "--target", str(settings.target),
                                                  "sync"]) from None
            return result

    def _client(self) -> TencentClient | TencentMcpClient:
        credentials = read_credentials(self.settings.credentials)
        client = TencentMcpClient if "token" in credentials else TencentClient
        return client(credentials, timeout=self.settings.tencent_timeout)

    def _target(self) -> dict:
        if not self.settings.target.is_file():
            raise LedgerError("缺少腾讯目标表格，请先执行 tencent-create")
        target = record(load_json(self.settings.target), "腾讯目标配置")
        target["file_id"] = text(target.get("file_id"), "目标配置 file_id（接口 ID，不是共享链接）")
        return target

    def _publish(self, ledger: Ledger) -> dict:
        return sync(self._client(), self._target()["file_id"], ledger.report, self.settings.sync_state)

    def tencent_status(self) -> dict:
        if not self.settings.target.is_file():
            return {"configured": False, "message": "腾讯尚未接入。可以先录入，接入方法见使用文档。"}
        try:
            target = self._target()
            url = target.get("url", "")
            parsed = urlsplit(url) if isinstance(url, str) else None
            if parsed is None or parsed.scheme != "https" or parsed.hostname != "docs.qq.com":
                url = ""
        except (LedgerError, OSError, ValueError):
            return {"configured": False, "message": "腾讯目标配置无效，请按使用文档检查接入配置。"}
        authorized = self.settings.credentials.is_file() or bool(os.environ.get("TENCENT_DOCS_TOKEN"))
        message = ("腾讯接入文件已配置。录入后点击同步，以同步结果为准。" if authorized
                   else "缺少腾讯授权。可以先录入，接入方法见使用文档。")
        return {"configured": authorized, "message": message, "url": url}
