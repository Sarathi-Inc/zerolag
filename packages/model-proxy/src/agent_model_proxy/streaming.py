"""A chat reply as the model writes it (ADR 0020 §6, #251).

The model answers in JSON (`{"reply": "...", ...}`), so its stream is JSON text arriving
in pieces. `ReplyText` reads those pieces and gives back only the reply's text, decoded,
as it grows: what a person should see appear. It never guesses: a piece that ends inside
an escape (`\\u00e`) waits for the rest. Only a top-level `reply` key counts.
"""

from __future__ import annotations

import json

_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r",
            "t": "\t"}  # fmt: skip


class ReplyText:
    def __init__(self, key: str = "reply") -> None:
        self.key = key
        self.raw = ""  # all of the JSON so far
        self.pos = 0  # how far it's been read
        self.depth = 0
        self.expect_key = False  # at the top level, after `{` or `,`
        self.in_string = False
        self.reading_key = False
        self.key_chars: list[str] = []
        self.after_key = False  # a top-level key read, its `:` not yet
        self.wanted = False  # the key read was the reply's
        self.in_reply = False
        self.done = False
        self.escape = ""

    def feed(self, piece: str) -> str:
        """The reply's new text in `piece` (decoded), or ''."""
        self.raw += piece
        out: list[str] = []
        while self.pos < len(self.raw) and not self.done:
            ch = self.raw[self.pos]
            self.pos += 1
            if self.in_reply:
                if self.escape:
                    self.escape += ch
                    decoded = self._unescape(self.escape)
                    if decoded is not None:
                        out.append(decoded)
                        self.escape = ""
                elif ch == "\\":
                    self.escape = "\\"
                elif ch == '"':
                    self.done = True
                else:
                    out.append(ch)
                continue
            if self.in_string:  # a key, or some other string: skipped, minding escapes
                if self.escape:
                    self.escape = ""
                elif ch == "\\":
                    self.escape = "\\"
                elif ch == '"':
                    self.in_string = False
                    if self.reading_key:
                        self.reading_key, self.after_key = False, True
                elif self.reading_key:
                    self.key_chars.append(ch)
                continue
            if ch.isspace():
                continue
            if self.wanted:  # the reply's value starts here
                self.wanted = False
                if ch == '"':
                    self.in_reply = True
                    continue
            if ch == '"':
                self.in_string = True
                if self.depth == 1 and self.expect_key:
                    self.reading_key, self.expect_key, self.key_chars = True, False, []
            elif ch == ":" and self.after_key:
                self.after_key = False
                self.wanted = "".join(self.key_chars) == self.key
            elif ch in "{[":
                self.depth += 1
                if self.depth == 1 and ch == "{":
                    self.expect_key = True
            elif ch in "}]":
                self.depth -= 1
            elif ch == "," and self.depth == 1:
                self.expect_key = True
        return "".join(out)

    @staticmethod
    def _unescape(seq: str) -> str | None:
        if len(seq) < 2:
            return None
        if seq[1] == "u":
            if len(seq) < 6:
                return None
            try:
                return json.loads(f'"{seq}"')
            except ValueError:
                return ""
        return _ESCAPES.get(seq[1], "")
