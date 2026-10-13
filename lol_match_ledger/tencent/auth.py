"""Personal tokens and interactive OAuth; credentials never appear in results."""

import getpass
import os
import secrets
import time
import urllib.parse
import webbrowser
from pathlib import Path

from ..domain import record, text
from ..errors import LedgerError
from ..jsonio import load_json, save_json
from .client import API_ROOT, _request


def read_credentials(path):
    if not Path(path).is_file():
        token = os.environ.get("TENCENT_DOCS_TOKEN")
        if token:
            return {"token": text(token, "腾讯 token")}
        raise LedgerError("缺少腾讯授权，请先执行 auth-token 或 auth，详见使用文档")
    credentials = record(load_json(path), "腾讯授权文件")
    if "token" in credentials:
        return {"token": text(credentials["token"], "腾讯 token")}
    for key in ("client_id", "open_id", "access_token"):
        text(credentials.get(key), key)
    expires_at = credentials.get("expires_at", float("inf"))
    if type(expires_at) not in (int, float):
        raise LedgerError("腾讯授权文件 expires_at 必须是时间戳")
    if expires_at <= time.time() + 60:
        raise LedgerError("腾讯授权令牌已过期，请执行 refresh")
    return credentials


def configure_token(path):
    token = os.environ.get("TENCENT_DOCS_TOKEN") or getpass.getpass("腾讯文档 token（不回显）: ")
    save_json(path, {"token": text(token, "腾讯 token")})
    return {"configured": True, "method": "token"}


def _store_tokens(path, client_id, result, previous=None):
    previous = previous or {}
    try:
        expires_in = int(result.get("expires_in"))
        if expires_in <= 0:
            raise ValueError()
    except (TypeError, ValueError):
        raise LedgerError("腾讯授权响应 expires_in 必须是正整数秒数") from None
    value = {"client_id": client_id,
             "open_id": text(result.get("user_id", previous.get("open_id")), "open_id"),
             "access_token": text(result.get("access_token"), "access_token"),
             "refresh_token": result.get("refresh_token", previous.get("refresh_token")),
             "expires_at": time.time() + expires_in}
    save_json(path, value)


def authorize(path, client_id, redirect_uri, timeout=30.0):
    redirect = urllib.parse.urlsplit(redirect_uri)
    if redirect.scheme != "https" or not redirect.netloc or redirect.query or redirect.fragment:
        raise LedgerError("回调地址必须为已在腾讯平台登记的 HTTPS 地址，且不带查询参数")
    client_secret = os.environ.get("TENCENT_CLIENT_SECRET") or getpass.getpass("腾讯 Client Secret（不回显）: ")
    text(client_secret, "Client Secret")
    state = secrets.token_urlsafe(24)
    url = API_ROOT + "/oauth/v2/authorize?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "new_login": "1",
        "response_type": "code", "scope": "all", "state": state})
    print("请在浏览器扫码授权；完成后复制跳转后的完整地址。\n" + url)
    webbrowser.open(url)
    callback = urllib.parse.urlsplit(getpass.getpass("授权完成后的地址（不回显）: ").strip())
    if (callback.scheme, callback.netloc, callback.path) != (redirect.scheme, redirect.netloc, redirect.path):
        raise LedgerError("回调地址与登记地址不一致")
    parameters = urllib.parse.parse_qs(callback.query)
    if parameters.get("state") != [state] or len(parameters.get("code", [])) != 1:
        raise LedgerError("授权回调缺少 code 或 state 不匹配，请重新授权")
    result = _request("/oauth/v2/token?" + urllib.parse.urlencode({
        "client_id": client_id, "client_secret": client_secret, "redirect_uri": redirect_uri,
        "grant_type": "authorization_code", "code": parameters["code"][0]}), timeout=timeout)
    _store_tokens(path, client_id, result)
    return {"authorized": True}


def refresh(path, timeout=30.0):
    if not Path(path).is_file():
        raise LedgerError("缺少腾讯授权，请先执行 auth")
    previous = record(load_json(path), "腾讯授权文件")
    if "token" in previous:
        raise LedgerError("个人 token 不使用 OAuth 刷新；请获取新 token 后执行 auth-token")
    client_secret = os.environ.get("TENCENT_CLIENT_SECRET") or getpass.getpass("腾讯 Client Secret（不回显）: ")
    token = text(previous.get("refresh_token"), "refresh_token")
    result = _request("/oauth/v2/token?" + urllib.parse.urlencode({
        "client_id": text(previous.get("client_id"), "client_id"), "client_secret": text(client_secret, "Client Secret"),
        "grant_type": "refresh_token", "refresh_token": token}), timeout=timeout)
    _store_tokens(path, previous["client_id"], result, previous)
    return {"refreshed": True}
