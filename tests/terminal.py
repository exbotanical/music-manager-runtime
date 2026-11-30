import re

# Text, a carriage return, a line feed, or a CSI sequence.
TOKEN = re.compile(r"\x1b\[(\??)([\d;]*)([A-Za-z])|\r|\n|[^\x1b\r\n]+")


class Screen:
    """The lines a terminal shows after a stream with rich's live display sequences."""

    def __init__(self, stream: str) -> None:
        self._lines: list[str] = [""]
        self._row: int = 0
        self._column: int = 0
        for token in TOKEN.finditer(stream):
            self._apply(token)

    def lines(self) -> list[str]:
        lines = [line.rstrip() for line in self._lines]
        while lines and not lines[-1]:
            _ = lines.pop()
        return lines

    def _apply(self, token: re.Match[str]) -> None:
        text = token.group(0)
        if text == "\r":
            self._column = 0
        elif text == "\n":
            self._row += 1
            self._column = 0
            if self._row == len(self._lines):
                self._lines.append("")
        elif token.group(3) is not None:
            self._control(token.group(1), token.group(2), token.group(3))
        else:
            line = self._lines[self._row].ljust(self._column)
            end = self._column + len(text)
            self._lines[self._row] = line[: self._column] + text + line[end:]
            self._column = end

    def _control(self, private: str, number: str, final: str) -> None:
        if final == "K" and number == "2":
            self._lines[self._row] = ""
        elif final == "A":
            self._row = max(0, self._row - int(number or "1"))
        elif not (final == "m" or (private and final in "hl")):
            message = f"unexpected sequence {private}{number}{final}"
            raise ValueError(message)
