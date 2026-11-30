import logging
from logging.handlers import QueueHandler, QueueListener
from queue import SimpleQueue
from typing import TYPE_CHECKING, Protocol, Self, override

from concurrent_log_handler import ConcurrentRotatingFileHandler

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path
    from types import TracebackType

REDACTED = "REDACTED"
FILE_FORMAT = (
    "%(asctime)s %(process)d %(threadName)s %(levelname)s %(name)s: %(message)s"
)


class RedactingFilter(logging.Filter):
    """Replaces every registered secret in a record's message and traceback."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets: set[str] = set()
        self.add(secrets)

    def add(self, secrets: Iterable[str]) -> None:
        self._secrets.update(secret for secret in secrets if secret)

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        record.msg = self._redact(record.getMessage())
        record.args = None
        if record.exc_info is not None:
            text = record.exc_text or logging.Formatter().formatException(
                record.exc_info
            )
            record.exc_text = self._redact(text)
        return True

    def _redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, REDACTED)
        return text


class NoticeHandler(logging.Handler):
    """Writes one line per warning or error record: its level, logger, and first line.

    The full record, with its traceback, goes to the log file only.
    """

    def __init__(self, notify: Callable[[str], None], log_file: Path) -> None:
        super().__init__(logging.WARNING)
        self._notify: Callable[[str], None] = notify
        self._log_file: Path = log_file

    @override
    def emit(self, record: logging.LogRecord) -> None:
        first, more, _ = record.getMessage().partition("\n")
        line = f"{record.levelname.lower()} from {record.name}: {first}"
        if more or record.exc_info is not None:
            line += f"; the rest is in {self._log_file}"
        self._notify(line)


class LoggingSettings(Protocol):
    @property
    def level(self) -> str: ...
    @property
    def max_bytes(self) -> int: ...
    @property
    def backup_count(self) -> int: ...


class LoggingSession:
    """Routes records from every thread through one queue to the rotating log file.

    With ``echo``, each warning and error also reaches ``echo`` as one line.
    """

    def __init__(
        self,
        settings: LoggingSettings,
        log_file: Path,
        redactor: RedactingFilter,
        echo: Callable[[str], None] | None = None,
    ) -> None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = ConcurrentRotatingFileHandler(
            str(log_file),
            maxBytes=settings.max_bytes,
            backupCount=settings.backup_count,
        )
        file_handler.setFormatter(logging.Formatter(FILE_FORMAT))
        file_handler.addFilter(redactor)
        queue: SimpleQueue[logging.LogRecord] = SimpleQueue()
        self._queue_handler: QueueHandler = QueueHandler(queue)
        self._queue_handler.addFilter(redactor)
        self._listener: QueueListener = QueueListener(queue, file_handler)
        self._file_handler: ConcurrentRotatingFileHandler = file_handler
        self._level: str = settings.level
        self._handlers: list[logging.Handler] = [self._queue_handler]
        if echo is not None:
            notices = NoticeHandler(echo, log_file)
            notices.addFilter(redactor)
            self._handlers.append(notices)

    def __enter__(self) -> Self:
        self._listener.start()
        root = logging.getLogger()
        root.setLevel(self._level)
        for handler in self._handlers:
            root.addHandler(handler)
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        root = logging.getLogger()
        for handler in self._handlers:
            root.removeHandler(handler)
        self._listener.stop()
        self._file_handler.close()
