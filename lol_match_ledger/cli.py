import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .ledger import Ledger, LedgerError
from .tencent import TencentClient, authorize, read_credentials, refresh, save_json, sync


def load_document(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def parser():
    root = argparse.ArgumentParser(description="LOL 比赛账本：标准 JSON 录入、统计、腾讯共享表格同步")
    root.add_argument("--db", default="data/ledger.sqlite3", help="本地内部账本路径")
    root.add_argument("--credentials", default=".secrets/tencent.json", help="腾讯授权文件路径")
    root.add_argument("--target", default="data/tencent-target.json", help="腾讯目标表格配置路径")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="初始化本地内部账本")
    ui = commands.add_parser("ui", help="启动本机人工录入网页")
    ui.add_argument("--port", type=int, default=8765, help="本机端口，默认 8765")
    ui.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    for name, help_text in (("players", "登记人员与账号"), ("series", "登记 BO3/BO5 比赛"), ("import", "录入一个小局或小局数组")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("file", help="JSON 文件路径")
        if name == "import":
            command.add_argument("--replace", action="store_true", help="明确更正已有小局")
            command.add_argument("--sync", action="store_true", help="本地录入后同步腾讯表格")
    delete = commands.add_parser("delete-game", help="撤销误录小局；只能保留连续有效的小局")
    delete.add_argument("series_id")
    delete.add_argument("number", type=int)
    reward = commands.add_parser("reward", help="登记或更新整场比赛的个人奖金")
    reward.add_argument("series_id")
    reward.add_argument("player_id")
    reward.add_argument("amount", help="应得金额，最多两位小数")
    reward.add_argument("--paid", default="0", help="已发金额；每次设置完整金额")
    reward.add_argument("--sync", action="store_true")
    delete_reward = commands.add_parser("delete-reward", help="撤销奖金记录")
    delete_reward.add_argument("series_id")
    delete_reward.add_argument("player_id")
    report = commands.add_parser("report", help="查看派生统计 JSON，不生成 Excel")
    report.add_argument("--summary", action="store_true", help="只返回人员和比赛统计")
    auth = commands.add_parser("auth", help="交互式腾讯账号授权，需要已审核的应用")
    auth.add_argument("--client-id", required=True)
    auth.add_argument("--redirect-uri", required=True, help="腾讯平台登记的 HTTPS 回调地址")
    commands.add_parser("refresh", help="刷新腾讯授权令牌")
    commands.add_parser("tencent-sheets", help="查询已配置表格的子表信息")
    create = commands.add_parser("tencent-create", help="创建专用腾讯在线表格，并保存同步目标")
    create.add_argument("--title", default="LOL 比赛账本")
    commands.add_parser("sync", help="同步完整统计，成功时才返回 synced=true")
    commands.add_parser("sync-preview", help="离线预览同步内容，不访问腾讯接口")
    return root


def target_file(args):
    if not Path(args.target).is_file():
        raise LedgerError("缺少腾讯目标表格，请先执行 tencent-create")
    target = load_document(args.target)
    if not target.get("file_id"):
        raise LedgerError("目标配置缺少 file_id（接口 ID，不是共享链接）")
    return target["file_id"]


def publish(args, ledger):
    client = TencentClient(read_credentials(args.credentials))
    state_path = Path(args.target).with_name("tencent-sync.json")
    return sync(client, target_file(args), ledger.report(), state_path)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    ledger = None
    local_saved = False
    try:
        if args.command == "ui":
            from .ui import serve
            return serve(args)
        elif args.command == "auth":
            result = authorize(args.credentials, args.client_id, args.redirect_uri)
        elif args.command == "refresh":
            result = refresh(args.credentials)
        elif args.command == "tencent-create":
            if Path(args.target).exists():
                raise LedgerError("目标表格配置已存在，避免重复创建；请执行 sync")
            client = TencentClient(read_credentials(args.credentials))
            result = client.create_document(args.title)
            save_json(args.target, result)
        elif args.command == "tencent-sheets":
            result = {"sheets": TencentClient(read_credentials(args.credentials)).sheets(target_file(args))}
        else:
            ledger = Ledger(args.db)
            if args.command == "init":
                result = {"initialized": True}
            elif args.command == "players":
                result = ledger.import_players(load_document(args.file))
            elif args.command == "series":
                result = ledger.add_series(load_document(args.file))
            elif args.command == "import":
                document = load_document(args.file)
                result = ledger.import_games(document if isinstance(document, list) else [document], args.replace)
                local_saved = True
            elif args.command == "delete-game":
                result = ledger.delete_game(args.series_id, args.number)
            elif args.command == "reward":
                result = ledger.set_reward(args.series_id, args.player_id, args.amount, args.paid)
                local_saved = True
            elif args.command == "delete-reward":
                result = ledger.delete_reward(args.series_id, args.player_id)
            elif args.command == "report":
                result = ledger.report()
                if args.summary:
                    result = {"players": result["players"], "series": result["series"]}
            elif args.command == "sync-preview":
                from .tencent import tables
                result = {"tables": tables(ledger.report())}
            elif args.command == "sync":
                result = publish(args, ledger)
            if getattr(args, "sync", False):
                result["sync"] = publish(args, ledger)
        print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))
        return 0
    except (LedgerError, OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
        result = {"ok": False, "error": str(error)}
        if local_saved:
            result.update({"local_saved": True, "synced": False, "retry": "python -m lol_match_ledger sync"})
        print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        if ledger is not None:
            ledger.close()
