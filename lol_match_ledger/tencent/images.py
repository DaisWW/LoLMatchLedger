"""Read archived PNGs without resizing or third-party image libraries."""

import base64
import struct
import zlib
from pathlib import Path

from ..errors import LedgerError

MAX_IMAGE_BYTES = 10 * 1024 * 1024
IMAGE_WIDTH = 720


def prepare_images(content, client):
    images = {}
    for title, rows in content.items():
        for row_index, row in enumerate(rows):
            for column, value in enumerate(row):
                if not isinstance(value, dict) or "image" not in value:
                    continue
                if not client.supports_images:
                    raise LedgerError("原图上传需要腾讯个人 token，请执行 auth-token 后重新同步")
                path = Path(value["image"])
                if any(part.casefold() == ".secrets" for part in path.resolve().parts):
                    raise LedgerError("截图路径不能指向 .secrets 目录")
                try:
                    if path.stat().st_size > MAX_IMAGE_BYTES:
                        raise LedgerError(f"截图超过腾讯单图 10 MB 限制：{path}")
                    data = path.read_bytes()
                except OSError:
                    raise LedgerError(f"无法读取原始截图：{path}；请恢复归档文件后重新同步") from None
                if len(data) > MAX_IMAGE_BYTES:
                    raise LedgerError(f"截图超过腾讯单图 10 MB 限制：{path}")
                width, height = _png_size(data, path)
                images[title, row_index, column] = {
                    "content": base64.b64encode(data).decode("ascii"),
                    "height": IMAGE_WIDTH * height / width * 0.75,
                }
    return images


def _png_size(data, path):
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[8:16] != b"\0\0\0\rIHDR":
        raise LedgerError(f"原图同步目前支持 PNG，请提供 PNG 归档：{path}")
    offset, has_pixels = 8, False
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        end = offset + length + 12
        if end > len(data):
            break
        kind = data[offset + 4:offset + 8]
        checksum = struct.unpack(">I", data[end - 4:end])[0]
        if zlib.crc32(data[offset + 4:end - 4]) != checksum:
            break
        has_pixels = has_pixels or (kind == b"IDAT" and length > 0)
        if kind == b"IEND":
            if length == 0 and end == len(data) and has_pixels:
                width, height = struct.unpack(">II", data[16:24])
                if width and height:
                    return width, height
            break
        offset = end
    raise LedgerError(f"PNG 截图不完整或校验失败：{path}；请恢复原始文件")
