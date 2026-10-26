"""Full-snapshot publication with local exclusion and retryable extent tracking."""

import errno
import hashlib
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from ..domain import integer, record, text
from ..errors import LedgerError
from ..jsonio import load_json, save_json
from .client import MAX_BATCH, MAX_CELLS, MAX_COLUMNS, MAX_ROWS, MAX_SHEET_ROWS
from .images import IMAGE_WIDTH, prepare_images
from .tables import tables


@contextmanager
def _sync_lock(file_id):
    # OS locks are shared by local processes and released even if a process exits.
    key = hashlib.sha256(file_id.encode("utf-8")).hexdigest()
    path = Path(tempfile.gettempdir()) / f"lol-ledger-sync-{key}.lock"
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            if not path.stat().st_size:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
        else:
            import fcntl
        try:
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            raise LedgerError("该腾讯表格正在同步，请稍后重试 sync") from None
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def sync(client, file_id, report, state_path):
    file_id = text(file_id, "腾讯 file_id")
    with _sync_lock(file_id):
        snapshot = report() if callable(report) else report
        return _sync_tables(client, file_id, snapshot, state_path)


def _metadata(client, file_id):
    metadata = {}
    for sheet in client.sheets(file_id):
        record(sheet, "腾讯子表")
        title = text(sheet.get("title"), "腾讯子表 title")
        text(sheet.get("sheetId"), "腾讯子表 sheetId")
        for key in ("rowCount", "columnCount", "rowTotal", "columnTotal"):
            if key in sheet:
                integer(sheet[key], f"腾讯子表 {key}")
        metadata[title] = sheet
    return metadata


def _sync_tables(client, file_id, report, state_path):
    # Publish complete derived tables, so retries and corrections cannot add totals twice.
    content = tables(report)
    state_path = Path(state_path)
    state = record(load_json(state_path), "腾讯同步状态") if state_path.exists() else {}
    if state.get("file_id") != file_id:
        state = {"file_id": file_id, "sheets": {}}
    record(state.get("sheets"), "腾讯同步状态 sheets")
    for previous in state["sheets"].values():
        record(previous, "腾讯同步范围")
        for key in ("rows", "columns"):
            integer(previous.get(key, 0), f"腾讯同步范围 {key}")
    state["complete"] = False
    save_json(state_path, state)
    images = prepare_images(content, client)
    metadata = _metadata(client, file_id)
    for title, rows in content.items():
        previous = state["sheets"].get(title, {})
        meta = metadata.get(title, {})
        row_count = max(len(rows), previous.get("rows", 0), meta.get("rowCount", 0))
        col_count = max(len(rows[0]), previous.get("columns", 0), meta.get("columnCount", 0))
        if row_count > MAX_SHEET_ROWS or col_count > MAX_COLUMNS:
            raise LedgerError(f"{title} 超出腾讯表格当前接口容量，请按赛季拆分账本")
        if not meta:
            initial_rows = min(max(row_count, 200), MAX_CELLS // col_count)
            client.update(file_id, [{"addSheetRequest": {"title": title, "rowCount": initial_rows, "columnCount": col_count}}])
            metadata = _metadata(client, file_id)
            meta = metadata.get(title)
            if not meta:
                raise LedgerError(f"腾讯接口未返回新建子表：{title}")
        if row_count > meta.get("rowTotal", row_count) or col_count > meta.get("columnTotal", col_count):
            raise LedgerError(f"请在腾讯表格中扩展 {title} 至至少 {row_count} 行、{col_count} 列后重新同步")
        # Save the largest touched extent before uploading, including failed attempts.
        state["sheets"][title] = {"rows": row_count, "columns": col_count}
        state["complete"] = False
        save_json(state_path, state)
        if title == "小局明细" and client.supports_images and row_count > 1:
            client.clear_image_cells(file_id, meta["sheetId"], row_count - 1, col_count - 1)
        requests = []
        chunk_size = min(MAX_ROWS, MAX_CELLS // col_count)
        for start in range(0, row_count, chunk_size):
            grid_rows = []
            for index in range(start, min(start + chunk_size, row_count)):
                row = rows[index] if index < len(rows) else []
                cells = []
                for column in range(col_count):
                    value = row[column] if column < len(row) else ""
                    if isinstance(value, dict) and "image" in value:
                        value = ""
                    cell = {"cellValue": {"number": value} if isinstance(value, (int, float)) else {"text": str(value)}}
                    if index == 0:
                        cell["cellFormat"] = {"textFormat": {"bold": True}}
                    cells.append(cell)
                grid_rows.append({"values": cells})
            requests.append({"updateRangeRequest": {"sheetId": meta["sheetId"],
                            "gridData": {"startRow": start, "startColumn": 0, "rows": grid_rows}}})
            if len(requests) == MAX_BATCH:
                client.update(file_id, requests)
                requests = []
        if requests:
            client.update(file_id, requests)
        if title == "小局明细" and client.supports_images:
            dimensions = [{"dimension_type": "col", "index": column, "size": width}
                          for column, width in enumerate([120] + [IMAGE_WIDTH] * 5)]
            dimensions += [{"dimension_type": "col", "index": column, "is_clear": True}
                           for column in range(len(rows[0]), col_count)]
            heights = {}
            for (image_title, row, column), image in images.items():
                if image_title == title:
                    heights[row] = max(heights.get(row, 0), image["height"])
            dimensions += [{"dimension_type": "row", "index": row, "size": heights[row]}
                           if row in heights else {"dimension_type": "row", "index": row, "is_clear": True}
                           for row in range(row_count)]
            for start in range(0, len(dimensions), MAX_ROWS):
                client.set_dimensions(file_id, meta["sheetId"], dimensions[start:start + MAX_ROWS])
            for (image_title, row, column), image in images.items():
                if image_title == title:
                    client.insert_image(file_id, meta["sheetId"], row, column, image["content"])
        if client.supports_freeze:
            client.freeze_headers(file_id, meta["sheetId"])
        state["sheets"][title] = {"rows": len(rows), "columns": len(rows[0])}
        save_json(state_path, state)
    for title in ("奖金明细", "工作表1"):
        meta = metadata.get(title)
        if meta and (title == "奖金明细" or _empty_sheet(client, file_id, meta)):
            client.delete_sheet(file_id, meta["sheetId"])
        if title not in content:
            state["sheets"].pop(title, None)
    state["complete"] = True
    save_json(state_path, state)
    return {"synced": True, "file_id": file_id, "rows": {k: len(v) - 1 for k, v in content.items()}}


def _empty_sheet(client, file_id, meta):
    if client.has_sheet_objects(file_id, meta["sheetId"]):
        return False
    rows, columns = meta.get("rowCount", 0), meta.get("columnCount", 0)
    if not rows or not columns:
        return True
    if rows > MAX_ROWS or columns > MAX_COLUMNS or rows * columns > MAX_CELLS:
        return False
    result = client.read_cells(file_id, meta["sheetId"], rows - 1, columns - 1)
    cells = result.get("cells")
    if not isinstance(cells, list):
        raise LedgerError("腾讯空白分页检查缺少单元格结果")
    return all(cell.get("value_type", "STRING") in ("", "STRING") and not cell.get("string_value")
               and not cell.get("formula") and not cell.get("rich_string")
               and not cell.get("hyperlinks") for cell in cells)
