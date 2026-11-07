"""Argument parsing and JSON output; use cases live in app.py."""

import argparse
import json
import sqlite3
import sys

from .app import Application
from .config import load_settings
from .domain import record
from .errors import LedgerError, error_result
from .jsonio import load_json


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise LedgerError(message)


def parser():
    root = JsonArgumentParser(description="LOL 比赛账本：标准 JSON 录入、统计、腾讯共享表格同步")
    root.add_argument("--config", help="TOML 配置文件，默认读取当前目录 config.toml")
    root.add_argument("--db", help="本地内部账本路径")
    root.add_argument("--credentials", help="腾讯授权文件路径")
    root.add_argument("--target", help="腾讯目标表格配置路径")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="初始化本地内部账本")
    ui = commands.add_parser("ui", help="启动本机人工录入网页")
    ui.add_argument("--port", type=int, help="本机端口，默认 8765")
    ui.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    for name, help_text in (("players", "登记人员与账号"), ("series", "登记 BO3/BO5 比赛"), ("import", "录入一个小局或小局数组"),
                            ("positions", "为已录小局补充截图识别的位置")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("file", help="JSON 文件路径")
        if name in ("import", "positions"):
            command.add_argument("--replace", action="store_true", help="明确更正已有小局")
            command.add_argument("--sync", action="store_true", help="本地录入后同步腾讯表格")
    entry = commands.add_parser("entry", help="归档原图并一次录入比赛、整批小局与胜方每人奖金")
    entry.add_argument("file", help="包含 series、games 和可选 winner_reward 的 JSON 文件")
    entry.add_argument("--dry-run", action="store_true", help="在临时账本副本中预检，不写账本、原图或腾讯")
    entry.add_argument("--sync", action="store_true", help="本地录入后同步腾讯表格")
    delete = commands.add_parser("delete-game", help="撤销误录小局；只能保留连续有效的小局")
    delete.add_argument("series_id")
    delete.add_argument("game_number", type=int, metavar="number")
    reward = commands.add_parser("reward", help="登记或更新整场比赛的个人奖金")
    reward.add_argument("series_id")
    reward.add_argument("name", help="真人姓名 / 群内称呼")
    reward.add_argument("amount", help="个人奖金总额，最多两位小数；不追踪发放状态")
    reward.add_argument("--sync", action="store_true")
    delete_reward = commands.add_parser("delete-reward", help="撤销奖金记录")
    delete_reward.add_argument("series_id")
    delete_reward.add_argument("name", help="真人姓名 / 群内称呼")
    report = commands.add_parser("report", help="查看派生统计 JSON，不生成 Excel")
    report.add_argument("--summary", action="store_true", help="只返回人员和比赛统计")
    context = commands.add_parser("context", help="读取供 AI 录入使用的人员、比赛及已录小局")
    context.add_argument("--series", dest="series_id", help="只查看指定比赛，返回下一局编号及完整已录数据")
    commands.add_parser("auth-token", help="不回显地配置腾讯文档个人 token，或读取 TENCENT_DOCS_TOKEN")
    auth = commands.add_parser("auth", help="腾讯 OAuth 授权，需要已审核的应用")
    auth.add_argument("--client-id", required=True)
    auth.add_argument("--redirect-uri", required=True, help="腾讯平台登记的 HTTPS 回调地址")
    commands.add_parser("refresh", help="刷新腾讯授权令牌")
    commands.add_parser("tencent-sheets", help="查询已配置表格的子表信息")
    create = commands.add_parser("tencent-create", help="创建专用腾讯在线表格，并保存同步目标")
    create.add_argument("--title", default="LOL 比赛账本")
    commands.add_parser("sync", help="同步完整统计，成功时才返回 synced=true")
    commands.add_parser("sync-preview", help="离线预览同步内容，不访问腾讯接口")
    return root


def command_document(args) -> dict:
    if args.command == "entry":
        return {**record(load_json(args.file), "整场录入文件"), "dry_run": args.dry_run, "sync": args.sync}
    if args.command in ("players", "series"):
        return load_json(args.file)
    if args.command in ("import", "positions"):
        document = load_json(args.file)
        return {"games": document if isinstance(document, list) else [document],
                "replace": args.replace, "sync": args.sync}
    return {key: getattr(args, key) for key in ("series_id", "name", "game_number", "amount",
                                               "sync", "summary", "client_id", "redirect_uri", "title")
            if hasattr(args, key)}


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        args = parser().parse_args(argv)
        settings = load_settings(args.config, db=args.db, credentials=args.credentials,
                                 target=args.target, port=getattr(args, "port", None))
        if args.command == "ui":
            from .web.server import serve
            return serve(settings, open_browser=not args.no_browser)
        result = Application(settings).execute(args.command, command_document(args))
        print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))
        return 0
    except (LedgerError, OSError, sqlite3.Error) as error:
        print(json.dumps(error_result(error), ensure_ascii=False), file=sys.stderr)
        return 1
