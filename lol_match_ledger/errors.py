"""Errors that can be shown to the operator without a traceback."""


class LedgerError(ValueError):
    pass


class SyncFailed(LedgerError):
    """Local changes committed, but publishing failed."""

    def __init__(self, message: str, retry_args: list[str]):
        super().__init__(message)
        self.retry_args = retry_args


def error_result(error: Exception) -> dict:
    result = {"ok": False, "error": str(error)}
    if isinstance(error, SyncFailed):
        result.update(local_saved=True, synced=False, retry="使用相同配置执行 sync", retry_args=error.retry_args)
    return result
