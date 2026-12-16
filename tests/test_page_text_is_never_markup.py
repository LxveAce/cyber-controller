"""Names from devices, files and the network can contain markup. Trace values in page scripts and
templates through local assignments and helper returns. Only reform.js supplies the trusted esc
function. In unquoted attributes even escaped text is unsafe because esc leaves spaces and
equals signs intact. Only numbers pass there.

Check URLs separately, require literal code and keep escaped text out of textContent to avoid
displaying entities. Template exceptions and page-owned expressions are limited to the cases
below. Stale entries in page_text_frozen.json fail too.

For a reviewed expression the scanner cannot prove safe, explain why in at least 20
characters. In tests/rows/page_text_is_never_markup/report.json use, for example
    [{"table":"FROZEN","file":"src/ui/web/static/report.js","function":"show",
      "piece":"width","reason":"The caller supplies only a bounded numeric width."}]
This cannot exempt a use that is never allowed.

Review argument passing, computed property names, destructuring and attributes split across
statements by hand. This check cannot follow them.
"""
from __future__ import annotations

import bisect
import functools
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from reform_views import scripts

from tests.rows_loader import Rows

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "src" / "ui" / "web"
FROZEN = Path(__file__).with_name("page_text_frozen.json")
ROWS = Rows(__file__, FROZEN="file function piece reason")

REFORM = "src/ui/web/static/reform.js"
VIEWS = "src/ui/web/static/views/"
HUNT = VIEWS + "hunt.js"
CAPTURES = VIEWS + "crack.js"
NUMBER_CALLS = {"parseInt", "Number"}
URL_CHECKERS = {"releaseURL", "encodeURIComponent"}
URL_ATTRS = {"href", "src", "action", "formaction", "srcdoc", "style"}
#: What a piece that does not pass is, by what it is used as.
RULES = {"markup": "markup from a value", "url": "an address or a style from a value",
         "code": "code from a value", "bare": "a value in a tag without quotes"}
#: The objects ``location`` is read from as the page's address.
WINDOWS = {"window", "document", "self", "top", "parent"}
ASSIGN_OPS = {"=", "+=", "-=", "*=", "/=", "%=", "**=", "<<=", ">>=", ">>>=", "&=", "|=", "^=",
              "&&=", "||=", "??="}
#: Assignments whose value is the right side as it is; any other makes a number.
TEXT_ASSIGN = {"=", "+=", "||=", "??=", "&&="}
PUNCT = sorted(""">>>= ... === !== **= <<= >>= >>> &&= ||= ??= => == != <= >= && || ?? ?. ++ --
    += -= *= /= %= &= |= ^= ** << >> { } ( ) [ ] ; , < > + - * / % & | ^ ! ~ ? : = . @ #""".split(),
               key=len, reverse=True)
BEFORE_REGEX = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void",
                "throw", "instanceof", "yield", "await"}
CONTROL = {"if", "for", "while", "switch", "catch", "with", "function", "return", "typeof"}
BINARY = {"??": 1, "||": 2, "&&": 3, "|": 4, "^": 5, "&": 6, "==": 7, "!=": 7, "===": 7,
          "!==": 7, "<": 8, ">": 8, "<=": 8, ">=": 8, "instanceof": 8, "in": 8, "<<": 9,
          ">>": 9, ">>>": 9, "+": 10, "-": 10, "*": 11, "/": 11, "%": 11, "**": 12}
NUMBER = re.compile(r"0[xXbBoO][\da-fA-F_]+n?|[\d_]*\.?[\d_]+(?:[eE][+-]?\d+)?n?")
NAME = re.compile(r"[\w$]+")
FLAGS = re.compile(r"[a-z]*")
ATTR_NAME = re.compile(r"([^\s\"'>/=]*)\s*(=\s*)?")
UNQUOTED = re.compile(r"[^\s>]*")


def _open_tag(shape: str) -> tuple[str, str] | None:
    """Where markup that ends in *shape* stands inside a tag: the attribute whose value is open
    and its quote (``""`` when the value has none, or between attributes), or None outside a tag.
    """
    i, n, in_tag = 0, len(shape), False
    while i < n:
        if not in_tag:
            i = shape.find("<", i) + 1
            if i == 0:
                return None
            in_tag = i < n and (shape[i].isalpha() or shape[i] in "/!")
            continue
        if shape[i] == ">":
            in_tag, i = False, i + 1
            continue
        m = ATTR_NAME.match(shape, i)
        if m.end() == i:
            i += 1
            continue
        name, i = m.group(1), m.end()
        if not m.group(2):
            continue
        if i < n and shape[i] in "\"'":
            close = shape.find(shape[i], i + 1)
            if close < 0:
                return name, shape[i]
            i = close + 1
        else:
            i = UNQUOTED.match(shape, i).end()
            if i == n:
                return name, ""
    return ("", "") if in_tag else None


@dataclass(frozen=True)
class Tok:
    kind: str           # name, num, str, tmpl, regex, punct
    text: str
    start: int
    end: int
    inner: tuple = ()   # a template literal's ${...} parts, each a tuple of tokens


def _tokens(src: str, i: int, end: int, in_brace: bool = False) -> tuple[list[Tok], int]:
    out: list[Tok] = []
    depth = 0
    while i < end:
        c = src[i]
        if c.isspace():
            i += 1
        elif src.startswith("//", i):
            j = src.find("\n", i)
            i = end if j < 0 else j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = end if j < 0 else j + 2
        elif c in "\"'":
            j = i + 1
            while j < end and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            out.append(Tok("str", src[i:j + 1], i, j + 1))
            i = j + 1
        elif c == "`":
            j, parts = i + 1, []
            while j < end and src[j] != "`":
                if src[j] == "\\":
                    j += 2
                elif src.startswith("${", j):
                    inner, j = _tokens(src, j + 2, end, in_brace=True)
                    parts.append(tuple(inner))
                    j += 1
                else:
                    j += 1
            out.append(Tok("tmpl", src[i:j + 1], i, j + 1, tuple(parts)))
            i = j + 1
        elif c.isdigit() or (c == "." and i + 1 < end and src[i + 1].isdigit()):
            m = NUMBER.match(src, i)
            out.append(Tok("num", m.group(0), i, m.end()))
            i = m.end()
        elif c.isalpha() or c in "_$":
            m = NAME.match(src, i)
            out.append(Tok("name", m.group(0), i, m.end()))
            i = m.end()
        elif c == "/" and _regex_may_start(out):
            j, in_class = i + 1, False
            while j < end and src[j] != "\n":
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "[":
                    in_class = True
                elif src[j] == "]":
                    in_class = False
                elif src[j] == "/" and not in_class:
                    break
                j += 1
            m = FLAGS.match(src, j + 1)
            out.append(Tok("regex", src[i:m.end()], i, m.end()))
            i = m.end()
        else:
            p = next((p for p in PUNCT if src.startswith(p, i)), c)
            if in_brace and p == "{":
                depth += 1
            elif in_brace and p == "}":
                if depth == 0:
                    return out, i
                depth -= 1
            out.append(Tok("punct", p, i, i + len(p)))
            i += len(p)
    return out, i


def _regex_may_start(out: list[Tok]) -> bool:
    if not out:
        return True
    last = out[-1]
    if last.kind in ("num", "str", "tmpl", "regex"):
        return False
    if last.kind == "name":
        return last.text in BEFORE_REGEX
    return last.text not in (")", "]", "}", "++", "--")


def _matches(toks: list[Tok]) -> dict[int, int]:
    match, stack = {}, []
    for i, t in enumerate(toks):
        if t.kind != "punct":
            continue
        if t.text in "([{":
            stack.append(i)
        elif t.text in ")]}" and stack:
            match[stack.pop()] = i
    return match


@dataclass
class Node:
    kind: str
    start: int
    end: int
    op: str = ""
    kids: list = field(default_factory=list)
    body: tuple | None = None   # a function's (first, last) token of its body, or None
    parser: Parser | None = None


class Parser:
    def __init__(self, toks: list[Tok]):
        self.toks, self.match = toks, _matches(toks)
        self.opening = {v: k for k, v in self.match.items()}

    def text(self, i: int) -> str:
        return self.toks[i].text if 0 <= i < len(self.toks) else ""

    def node(self, kind: str, lo: int, hi: int, op: str = "", kids=None, body=None) -> Node:
        return Node(kind, self.toks[lo].start, self.toks[hi - 1].end, op, kids or [], body, self)

    def expression(self, i: int) -> tuple[Node, int]:
        first = i
        node, i = self.assign(i)
        while self.text(i) == ",":
            node, i = self.assign(i + 1)
            node = self.node("seq", first, i, kids=[node])
        return node, i

    def assign(self, i: int) -> tuple[Node, int]:
        t = self.toks[i]
        if t.kind == "name" and t.text == "async" and self.text(i + 1) in ("(", "function") or \
                t.kind == "name" and self.text(i + 1) == "=>":
            if t.text == "async":
                return self.assign(i + 1)
            return self.arrow(i, i + 2)
        if t.text == "(" and i in self.match and self.text(self.match[i] + 1) == "=>":
            return self.arrow(i, self.match[i] + 2)
        left, j = self.conditional(i)
        if self.text(j) in ASSIGN_OPS:
            right, k = self.assign(j + 1)
            return self.node("assign", i, k, self.text(j), [left, right]), k
        return left, j

    def arrow(self, lo: int, i: int) -> tuple[Node, int]:
        if self.text(i) == "{":
            end = self.match[i]
            return self.node("func", lo, end + 1, body=(i, end)), end + 1
        expr, j = self.assign(i)
        return self.node("func", lo, j, kids=[expr]), j

    def conditional(self, i: int) -> tuple[Node, int]:
        test, j = self.binary(i, 0)
        if self.text(j) != "?":
            return test, j
        yes, k = self.assign(j + 1)
        no, m = self.assign(k + 1)
        return self.node("cond", i, m, kids=[test, yes, no]), m

    def binary(self, i: int, floor: int) -> tuple[Node, int]:
        left, j = self.unary(i)
        while BINARY.get(self.text(j), 0) > floor and self.toks[j].kind in ("punct", "name"):
            op = self.text(j)
            right, k = self.binary(j + 1, BINARY[op] - (op == "**"))
            left = self.node("logical" if op in ("||", "&&", "??") else "binary", i, k, op,
                             [left, right])
            j = k
        return left, j

    def unary(self, i: int) -> tuple[Node, int]:
        if self.text(i) in ("!", "~", "+", "-", "typeof", "void", "delete", "await", "++", "--"):
            inner, j = self.unary(i + 1)
            return self.node("unary", i, j, self.text(i), [inner]), j
        return self.postfix(i)

    def postfix(self, i: int) -> tuple[Node, int]:
        node, j = self.primary(i)
        while j < len(self.toks):
            t = self.text(j)
            if t in (".", "?.") and self.toks[j + 1].kind == "name":
                node = self.node("member", i, j + 2, self.text(j + 1), [node])
                j += 2
            elif t == "?." and self.text(j + 1) in ("(", "["):
                j += 1
            elif t == "[":
                end = self.match[j]
                index, _ = self.expression(j + 1) if end > j + 1 else (None, 0)
                node = self.node("index", i, end + 1, kids=[node, index])
                j = end + 1
            elif t == "(":
                end = self.match[j]
                node = self.node("call", i, end + 1, kids=[node] + self.arguments(j + 1, end))
                j = end + 1
            elif self.toks[j].kind == "tmpl":
                node = self.node("call", i, j + 1, kids=[node])
                j += 1
            elif t in ("++", "--"):
                node = self.node("unary", i, j + 1, t, [node])
                j += 1
            else:
                break
        return node, j

    def arguments(self, i: int, end: int) -> list[Node]:
        args = []
        while i < end:
            if self.text(i) == "...":
                i += 1
            arg, i = self.assign(i)
            args.append(arg)
            if self.text(i) == ",":
                i += 1
        return args

    def primary(self, i: int) -> tuple[Node, int]:
        t = self.toks[i]
        if t.kind in ("str", "num", "regex"):
            return self.node(t.kind, i, i + 1), i + 1
        if t.kind == "tmpl":
            parts = [Parser(list(p)).expression(0)[0] for p in t.inner if p]
            return self.node("tmpl", i, i + 1, kids=parts), i + 1
        if t.text == "function":
            j = i + 1
            while self.text(j) != "(":
                j += 1
            body = self.match[j] + 1
            return self.node("func", i, self.match[body] + 1, body=(body, self.match[body])), \
                self.match[body] + 1
        if t.text == "new":
            callee, j = self.primary(i + 1)
            while self.text(j) == "." and self.toks[j + 1].kind == "name":
                j += 2
            if self.text(j) == "(":
                j = self.match[j] + 1
            return self.node("new", i, j, kids=[callee]), j
        if t.text == "(":
            inner, _ = self.expression(i + 1)
            return self.node("paren", i, self.match[i] + 1, kids=[inner]), self.match[i] + 1
        if t.text == "[":
            end = self.match[i]
            return self.node("array", i, end + 1, kids=self.arguments(i + 1, end)), end + 1
        if t.text == "{":
            return self.node("object", i, self.match[i] + 1), self.match[i] + 1
        if t.kind == "name":
            return self.node("name", i, i + 1, t.text), i + 1
        return self.node("other", i, i + 1), i + 1


@dataclass
class Scope:
    name: str
    lo: int             # first token of the body, or of an arrow's expression
    hi: int             # last token of the body
    params: set
    parent: Scope | None = None
    path: str = ""
    binds: bool = False  # its name is a variable of the function around it, so a call reaches it


@dataclass(frozen=True)
class Failure:
    file: str
    function: str
    piece: str
    line: int
    rule: str

    def key(self) -> tuple[str, str, str]:
        return self.file, self.function, self.piece

    def __str__(self) -> str:
        return f"{self.file}:{self.line} ({self.function}) {self.rule}: {self.piece}"


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _unquote(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text[1:-1])


class Script:
    def __init__(self, rel: str, src: str, spans: list[tuple[int, int]]):
        self.rel, self.src = rel, src
        self.toks: list[Tok] = []
        for lo, hi in spans:
            self.toks += _tokens(src, lo, hi)[0]
        self.parser = Parser(self.toks)
        self.lines = [m.start() for m in re.finditer("\n", src)]
        self.starts = [t.start for t in self.toks]
        self.scopes = self._scopes()
        self.scope_of = [self.scopes[0]] * len(self.toks)
        for s in sorted(self.scopes[1:], key=lambda s: s.hi - s.lo, reverse=True):
            self.scope_of[s.lo:s.hi + 1] = [s] * (s.hi + 1 - s.lo)
        self.places: dict[str, list[int]] = {}
        self.declared: dict[int, set] = {}
        for i, t in enumerate(self.toks):
            if t.kind != "name":
                continue
            self.places.setdefault(t.text, []).append(i)
            before = self.parser.text(i - 1)
            if before in ("var", "let", "const", "function") or \
                    before == "," and self._in_declaration(i - 1):
                self.declared.setdefault(id(self.scope_of[i]), set()).add(t.text)
        # Only the top-level esc in reform.js is trusted.
        escapes = [s for s in self.scopes if s.path == "esc" and s.binds] if rel == REFORM else []
        self.esc = escapes[0] if len(escapes) == 1 else None
        # Only the factory's immutable binding to the bootstrap escape is shared.
        self.shared_escape = None
        if rel.startswith(VIEWS) and len(self.scopes) > 1:
            factory = self.scopes[1]
            if factory.params == {"ctx"} and re.match(
                r'\{\s*"use strict";\s*const esc = ctx\.esc;', src[self.toks[factory.lo].start:]
            ):
                self.shared_escape = factory
        self.failures: dict[Failure, None] = {}
        self.hard: list[Failure] = []

    def _scopes(self) -> list[Scope]:
        toks, match, text = self.toks, self.parser.match, self.parser.text
        found = [Scope("", 0, len(toks), set())]
        for i, t in enumerate(toks):
            if t.text == "function" and t.kind == "name":
                j = i + 1
                named = toks[j].kind == "name"
                name = toks[j].text if named else self._named_by(i)
                while text(j) != "(":
                    j += 1
                body = match[j] + 1
                found.append(Scope(name, body, match[body], self._names(j, match[j]),
                                   binds=named or self._bound_by(i)))
            elif t.text == "=>":
                if text(i - 1) == ")":
                    opening = self.parser.opening[i - 1]
                    params, lo = self._names(opening, i - 1), opening
                else:
                    params, lo = {text(i - 1)}, i - 1
                hi = match[i + 1] if text(i + 1) == "{" else self.parser.assign(i + 1)[1] - 1
                found.append(Scope(self._named_by(lo), i + 1, hi, params, binds=self._bound_by(lo)))
            elif t.kind == "name" and t.text not in CONTROL and text(i + 1) == "(" and \
                    text(i - 1) in ("{", ",", ";", "}", "async", "get", "set", "static") and \
                    text(match.get(i + 1, i) + 1) == "{" and text(i - 1) != "function":
                body = match[i + 1] + 1
                found.append(Scope(t.text, body, match[body], self._names(i + 1, match[i + 1])))
        found.sort(key=lambda s: (s.lo, -s.hi))
        stack: list[Scope] = []
        for s in found:
            while stack and not (stack[-1].lo <= s.lo and s.hi <= stack[-1].hi):
                stack.pop()
            s.parent = stack[-1] if stack else None
            names = [p.name for p in stack if p.name] + ([s.name] if s.name else [])
            s.path = ".".join(names) or "(top)"
            stack.append(s)
        return found

    def _named_by(self, i: int) -> str:
        text = self.parser.text
        if i >= 2 and text(i - 1) in ("=", ":") and self.toks[i - 2].kind in ("name", "str"):
            name = self.toks[i - 2].text
            return _unquote(name) if self.toks[i - 2].kind == "str" else name
        return ""

    def _bound_by(self, i: int) -> bool:
        """Whether the function that starts at token *i* is the value of ``var name =``."""
        return self.parser.text(i - 1) == "=" and self.parser.text(i - 3) in ("var", "let", "const")

    def function_called(self, call: Node) -> Scope | None:
        """The function of this script that *call* reaches by its name, or None."""
        name = call.kids[0].op
        scope = self.scope_at(self.tok_at(call.start))
        while scope is not None and not self._declares(scope, name):
            scope = scope.parent
        if name == "esc" and scope is self.shared_escape:
            return self.shared_escape
        return next((s for s in self.scopes if s.parent is scope and s.name == name and s.binds),
                    None) if scope is not None else None

    def _names(self, lo: int, hi: int) -> set:
        return {t.text for t in self.toks[lo + 1:hi] if t.kind == "name"}

    def scope_at(self, tok: int) -> Scope:
        return self.scope_of[tok]

    def tok_at(self, offset: int) -> int:
        return bisect.bisect_right(self.starts, offset) - 1

    def line(self, offset: int) -> int:
        return bisect.bisect_right(self.lines, offset) + 1

    def piece(self, node: Node) -> str:
        return _squash(self.src[node.start:node.end])

    def fail(self, node: Node, rule: str, hard: bool = False) -> None:
        path = self.scope_at(self.tok_at(node.start)).path
        failure = Failure(self.rel, path, self.piece(node), self.line(node.start), rule)
        if hard:
            self.hard.append(failure)
        else:   # a function's returns are judged once for each place that uses them
            self.failures[failure] = None

    def flatten(self, node: Node) -> list:
        """The pieces a value is made of, in order: a literal's text, or a node to judge."""
        k = node.kind
        if k == "str":
            return [_unquote(self.src[node.start:node.end])]
        if k in ("num", "regex"):
            return ["0"]
        if k == "tmpl":
            out: list = ["`"]
            for part in node.kids:
                out += self.flatten(part) + ["`"]
            return out
        if k == "binary" and node.op == "+":
            return self.flatten(node.kids[0]) + self.flatten(node.kids[1])
        if k in ("binary", "unary"):
            return ["0"]
        if k == "paren":
            return self.flatten(node.kids[0])
        if k == "seq":
            return self.flatten(node.kids[-1])
        if k == "cond":
            return self.flatten(node.kids[1]) + self.flatten(node.kids[2])
        if k == "logical":   # only a falsy left side is ever shown from a && b
            left = [] if node.op == "&&" else self.flatten(node.kids[0])
            return left + self.flatten(node.kids[1])
        if k == "assign":
            return self.flatten(node.kids[1])
        if k == "array":
            return sum((self.flatten(e) for e in node.kids), [])
        if k == "name" and node.op in ("true", "false", "null", "undefined", "NaN", "Infinity"):
            return ["0"]
        if k == "call" and self._method(node) == "join":
            joined = node.kids[0].kids[0]
            separator = sum((self.flatten(a) for a in node.kids[1:]), [])
            if joined.kind in ("array", "name"):
                return self.flatten(joined) + separator
            if joined.kind == "call" and self._method(joined) == "map" and len(joined.kids) > 1 \
                    and joined.kids[1].kind == "func":
                return sum((self.flatten(r) for r in self.returns(joined.kids[1])), []) + separator
        return [node]

    @staticmethod
    def _method(node: Node) -> str:
        callee = node.kids[0]
        return callee.op if node.kind == "call" and callee.kind == "member" else ""

    def returns(self, func: Node) -> list[Node]:
        if func.body is None:
            return func.kids
        return self._returns(func.parser, *func.body)

    def scope_returns(self, scope: Scope) -> list[Node]:
        if self.parser.text(scope.lo) != "{":   # an arrow that gives an expression
            return [self.parser.assign(scope.lo)[0]]
        return self._returns(self.parser, scope.lo, scope.hi)

    def _returns(self, parser: Parser, lo: int, hi: int) -> list[Node]:
        """The value of every ``return`` between the braces at *lo* and *hi*, not in a function
        inside."""
        out = []
        inner = [s for s in self.scopes if lo < s.lo and s.hi < hi] if parser is self.parser else []
        for i in range(lo + 1, hi):
            if parser.toks[i].text == "return" and parser.toks[i].kind == "name" and \
                    parser.text(i + 1) not in (";", "}") and \
                    not any(s.lo <= i <= s.hi for s in inner):
                out.append(parser.expression(i + 1)[0])
        return out

    def judge(self, node: Node, mode: str, seen: frozenset = frozenset(), shape: str = "") -> None:
        """Record every piece of *node* that does not pass in *mode*: markup, url or code.

        *shape* is the markup before *node*, its values replaced by ``x``: it says whether a piece
        stands in text, in a quoted attribute or in a tag without quotes.
        """
        for piece in self.flatten(node):
            if isinstance(piece, str):
                shape += piece
                continue
            self.judge_piece(piece, mode, seen, shape)
            shape += "x"

    def judge_piece(self, node: Node, mode: str, seen: frozenset, shape: str) -> None:
        tag = _open_tag(shape) if mode == "markup" else None
        where = mode if tag is None else "bare" if not tag[1] else \
            "url" if tag[0].lower() in URL_ATTRS else mode
        callee = node.kids[0] if node.kind == "call" else None
        name = callee.op if callee is not None and callee.kind == "name" else ""
        if where == "url" and (name in URL_CHECKERS or callee is not None and
                               self.piece(callee).endswith("URL.createObjectURL")):
            return None
        called = self.function_called(node) if name else None
        if called is not None and (called is self.esc or called is self.shared_escape):
            if where == "url" and len(node.kids) > 1:
                return self.judge(node.kids[1], "url", seen)
            if where == "markup":
                return None
        elif called is not None:
            if (id(called), where) not in seen:
                for value in self.scope_returns(called):
                    self.judge(value, mode, seen | {(id(called), where)}, shape)
            return None
        if where in ("markup", "bare") and (name in NUMBER_CALLS or self._number(node)):
            return None
        if node.kind == "name":
            return self.judge_variable(node, mode, where, seen, shape)
        self.fail(node, RULES[where])

    def _number(self, node: Node) -> bool:
        if node.kind != "call":
            return False
        callee = node.kids[0]
        return callee.kind == "member" and (
            callee.op == "toFixed" or callee.kids[0].kind == "name" and callee.kids[0].op == "Math")

    def judge_variable(self, node: Node, mode: str, where: str, seen: frozenset,
                       shape: str) -> None:
        if (node.op, where) in seen:
            return
        values = self.values_of(node)
        if values is None:
            return self.fail(node, RULES[where])
        for value in values:
            self.judge(value, mode, seen | {(node.op, where)}, shape)

    def values_of(self, node: Node) -> list[Node] | None:
        """Every value the function that declares *node* gives it, or None when one is not seen."""
        name = node.op
        scope = self.scope_at(self.tok_at(node.start))
        while scope is not None and not self._declares(scope, name):
            scope = scope.parent
        if scope is None or name in scope.params:
            return None
        hidden = [s for s in self.scopes if scope.lo < s.lo and s.hi <= scope.hi and
                  self._declares(s, name)]
        text, values = self.parser.text, []
        for i in self.places.get(name, []):
            if not scope.lo <= i <= scope.hi or text(i - 1) in (".", "?.") or \
                    any(s.lo <= i <= s.hi for s in hidden):
                continue
            after = text(i + 1)
            if after in ASSIGN_OPS:
                if after in TEXT_ASSIGN:
                    values.append(self.parser.assign(i + 2)[0])
            elif after in ("of", "in") and text(i - 1) in ("var", "let", "const", "("):
                return None
            elif after == "." and text(i + 2) in ("push", "unshift") and text(i + 3) == "(":
                values += self.parser.arguments(i + 4, self.parser.match[i + 3])
            elif after == "[" and text(self.parser.match[i + 1] + 1) in TEXT_ASSIGN:
                values.append(self.parser.assign(self.parser.match[i + 1] + 2)[0])
        return values

    def _declares(self, scope: Scope, name: str) -> bool:
        return name in scope.params or name in self.declared.get(id(scope), ())

    def _in_declaration(self, comma: int) -> bool:
        depth, i = 0, comma
        while i > 0:
            i -= 1
            t = self.parser.text(i)
            if t in (")", "]", "}"):
                depth += 1
            elif t in ("(", "[", "{"):
                if depth == 0:
                    return False
                depth -= 1
            elif depth == 0 and t == ";":
                return False
            elif depth == 0 and t in ("var", "let", "const"):
                return True
        return False

    def check(self) -> None:
        toks, text, match = self.toks, self.parser.text, self.parser.match
        for i, t in enumerate(toks):
            prop = t.text if t.kind == "name" and text(i - 1) in (".", "?.") else ""
            op = text(i + 1)
            if prop in ("innerHTML", "outerHTML") and op in ("=", "+="):
                self.judge(self.parser.assign(i + 2)[0], "markup")
            elif prop == "insertAdjacentHTML" and op == "(":
                args = self.parser.arguments(i + 2, match[i + 1])
                for arg in args[1:]:
                    self.judge(arg, "markup")
            elif prop in ("write", "writeln") and text(i - 2) == "document" and op == "(":
                for arg in self.parser.arguments(i + 2, match[i + 1]):
                    self.judge(arg, "markup")
            elif prop in ("createContextualFragment", "parseFromString") and op == "(":
                args = self.parser.arguments(i + 2, match[i + 1])
                if args:
                    self.judge(args[0], "markup")
            elif prop.lower() in URL_ATTRS and op == "=" or \
                    prop == "cssText" and text(i - 2) == "style" and op == "=" or \
                    t.text == "location" and t.kind == "name" and op == "=" and \
                    (not prop or text(i - 2) in WINDOWS):
                self.judge(self.parser.assign(i + 2)[0], "url")
            elif op == "(" and (prop == "open" and text(i - 2) == "window" or
                                prop in ("assign", "replace") and text(i - 2) == "location"):
                args = self.parser.arguments(i + 2, match[i + 1])
                if args:
                    self.judge(args[0], "url")
            elif t.kind == "name" and t.text in ("eval", "Function") and op == "(" and \
                    text(i - 1) not in (".", "?.", "function"):
                for arg in self.parser.arguments(i + 2, match[i + 1]):
                    self.judge(arg, "code")
            elif prop == "setAttribute" and op == "(":
                args = self.parser.arguments(i + 2, match[i + 1])
                if args and args[0].kind != "str":
                    self.fail(self.parser.node("call", i - 2, match[i + 1] + 1),
                              "an attribute named by a value")
                elif len(args) > 1 and _unquote(toks[i + 2].text).lower() in URL_ATTRS:
                    self.judge(args[1], "url")
            elif prop == "textContent" and op in ("=", "+="):
                self.judge_text(self.parser.assign(i + 2)[0])
            elif t.kind in ("name", "str") and op == ":" and text(i - 1) in ("{", ",") and \
                    (_unquote(t.text) if t.kind == "str" else t.text).lower() in URL_ATTRS:
                value, _ = self.parser.assign(i + 2)
                if value.kind != "func":
                    self.judge(value, "url")

    def judge_text(self, node: Node, seen: frozenset = frozenset()) -> None:
        for piece in self.flatten(node):
            if isinstance(piece, str):
                continue
            callee = piece.kids[0] if piece.kind == "call" else None
            if callee is not None and callee.kind == "name" and callee.op == "esc":
                self.fail(piece, "textContent set from esc()", hard=True)
            elif piece.kind == "name" and piece.op not in seen:
                for value in self.values_of(piece) or []:
                    self.judge_text(value, seen | {piece.op})


def template_failures(rel: str, src: str) -> list[Failure]:
    out = []

    def line(offset: int) -> int:
        return src.count("\n", 0, offset) + 1

    for block in re.finditer(r"\{\{(.*?)\}\}", src, re.S):
        for m in re.finditer(r"\|\s*safe\b", block.group(1)):
            before = block.group(1)[:m.start()].rstrip()
            if not re.search(r"(\"[^\"]*\"|'[^']*'|(?<![\w.])tree_json)$", before):
                out.append(Failure(rel, "(template)", _squash(block.group(0)),
                                   line(block.start()), "|safe on a value"))
    for m in re.finditer(r"Markup\(|(?i:\{%-?\s*autoescape\s+false|\{%-?\s*filter\s+safe)", src):
        out.append(Failure(rel, "(template)", m.group(0), line(m.start()),
                           "markup taken as it is"))
    return out


def page_sources() -> dict[str, str]:
    files = sorted((WEB / "static").glob("*.js")) + sorted((WEB / "templates").glob("*.html"))
    files += sorted((WEB / "templates/views").glob("*.html"))
    files += sorted((WEB / "static/views").glob("*.js"))
    for name, source in scripts().items():
        if name == "vendor/socket.io.min.js":
            # Pin the third-party transport separately from the app's markup expressions.
            assert hashlib.sha256(source.encode()).hexdigest() == (
                "ad52fc540680945fe7549c0f1b1126b54029dd7eb25f8ce2b079a6242c807011")
        else:
            files.append(WEB / "static" / name)
    return {f.relative_to(ROOT).as_posix(): f.read_text(encoding="utf-8") for f in files}


@functools.lru_cache(maxsize=None)
def file_failures(rel: str, src: str) -> tuple[tuple[Failure, ...], tuple[Failure, ...]]:
    """The pieces of one file that fail, and those that are never allowed."""
    hard = []
    if rel.endswith(".html"):
        spans = [(m.start(1), m.end(1)) for m in
                 re.finditer(r"<script\b[^>]*>(.*?)</script>", src, re.S | re.I)]
        hard += template_failures(rel, src)
    else:
        spans = [(0, len(src))]
    script = Script(rel, src, spans)
    script.check()
    return tuple(script.failures), tuple(hard + script.hard)


def check_page(sources: dict[str, str], frozen: list[dict]) -> list[str]:
    """What is wrong with *sources* held against *frozen*: one line for each fault."""
    failures, hard = [], []
    for rel, src in sources.items():
        found, never = file_failures(rel, src)
        failures += found
        hard += never
    listed = {(e["file"], e["function"], e["piece"]) for e in frozen}
    found = {f.key() for f in failures}
    faults = [f"never allowed: {f}" for f in hard]
    for failure in failures:
        if failure.key() not in listed:
            faults.append(
                f"not on the frozen list: {failure}\n"
                "Can untrusted text reach this expression? Fix unsafe uses. Only for a safe "
                "expression the scan cannot prove, explain why in at least 20 characters.\n"
                + ROWS.hint(failure.file, "FROZEN", file=failure.file, function=failure.function,
                            piece=failure.piece, reason="<explain>"))
    faults += [f"on the frozen list but no longer in the page: {file} ({function}) {piece}"
               for file, function, piece in sorted(listed - found)]
    return faults


def frozen_list() -> list[dict]:
    entries = json.loads(FROZEN.read_text(encoding="utf-8"))
    keys = [(e["file"], e["function"], e["piece"]) for e in entries]
    extra = ROWS.additions("FROZEN", keys, "file", "function", "piece")
    for where, row in ROWS.tables["FROZEN"]:
        assert len(row["reason"].strip()) >= 20, where
    return entries + list(extra.values())


TEMPLATE ="src/ui/web/templates/reform.html"


def _changed(path: str, old: str, new: str) -> dict[str, str]:
    sources = page_sources()
    assert sources[path].count(old) == 1, old
    sources[path] = sources[path].replace(old, new)
    return sources


def _with_function(body: str) -> list[str]:
    """The faults of the page with a function ``shown(el, name)`` of *body* added beside tile()."""
    sources = _changed(HUNT, "  function tile(cls, n, label) {",
                       "  function shown(el, name) {\n" + body
                       + "\n  }\n  function tile(cls, n, label) {")
    return check_page(sources, frozen_list())


def _with_template(text: str) -> list[str]:
    sources = page_sources()
    sources[TEMPLATE] += "\n" + text + "\n"
    return check_page(sources, frozen_list())


def test_the_page_builds_markup_and_addresses_only_from_passing_pieces():
    faults = check_page(page_sources(), frozen_list())
    assert not faults, "\n".join(faults)


def test_every_frozen_entry_says_why_and_is_there_once():
    entries = frozen_list()
    keys = [(e["file"], e["function"], e["piece"]) for e in entries]
    assert len(keys) == len(set(keys))
    assert all(len(e["reason"].strip()) >= 20 for e in entries)


def test_a_capture_field_without_esc_fails():
    sources = _changed(CAPTURES, 'esc(c.bssid || "—")', '(c.bssid || "—")')
    line = sources[CAPTURES][:sources[CAPTURES].index("(c.bssid")].count("\n") + 1
    expected = f"{CAPTURES}:{line} (initCaptures.render) markup from a value: c.bssid"
    fault, = check_page(sources, frozen_list())
    assert fault.splitlines()[0] == "not on the frozen list: " + expected


def test_a_password_cell_without_esc_fails_in_the_function_that_builds_it():
    sources = _changed(CAPTURES, "'<td class=\"con mono\">' + esc(c.password) + \"</td>\"",
                       "'<td class=\"con mono\">' + c.password + \"</td>\"")
    line = sources[CAPTURES][:sources[CAPTURES].index("+ c.password +")].count("\n") + 1
    expected = f"{CAPTURES}:{line} (initCaptures.pwCell) markup from a value: c.password"
    fault, = check_page(sources, frozen_list())
    assert fault.splitlines()[0] == "not on the frozen list: " + expected


def test_a_tile_whose_class_is_not_escaped_fails():
    sources = _changed(HUNT, "'<div class=\"tile ' + esc(cls) + '\">",
                       "'<div class=\"tile ' + cls + '\">")
    faults = check_page(sources, frozen_list())
    assert len(faults) == 1 and "(tile) markup from a value: cls" in faults[0], faults


def test_an_esc_of_another_script_is_judged_by_what_it_gives():
    sources = page_sources()
    sources["src/ui/web/static/shown.js"] = (
        "function esc(s) { return s; }\nfunction shown(el, name) { el.innerHTML = esc(name); }\n")
    fault, = check_page(sources, frozen_list())
    assert fault.splitlines()[0] == ("not on the frozen list: src/ui/web/static/shown.js:1 (esc) "
                                     "markup from a value: s")
    assert "tests/rows/page_text_is_never_markup/shown.json" in fault
    assert json.loads(fault.splitlines()[-1])[0]["piece"] == "s"


def test_a_new_markup_assignment_from_a_name_fails():
    faults = _with_function("el.innerHTML = name;")
    assert len(faults) == 1 and "(shown) markup from a value: name" in faults[0], faults


def test_a_new_address_from_a_value_fails():
    faults = _with_function("el.href = name;")
    assert len(faults) == 1 and "(shown) an address or a style from a value: name" in faults[0], \
        faults


def test_safe_on_a_value_in_a_template_fails():
    faults = _with_template("<p>{{ name|safe }}</p>")
    assert len(faults) == 1 and "|safe on a value: {{ name|safe }}" in faults[0], faults


def test_textcontent_set_from_esc_fails():
    sources = _changed(VIEWS + "drive-share.js", '"✓ " + ((r && r.message) || "uploaded")',
                       '"✓ " + esc((r && r.message) || "uploaded")')
    faults = check_page(sources, frozen_list())
    assert len(faults) == 1 and "textContent set from esc()" in faults[0], faults


def test_an_entry_that_no_longer_matches_fails():
    entries = frozen_list() + [{"file": CAPTURES, "function": "initCaptures.render",
                                "piece": "c.nothing", "reason": "a piece the page does not hold"}]
    assert check_page(page_sources(), entries) == [
        f"on the frozen list but no longer in the page: {CAPTURES} (initCaptures.render) c.nothing"]


@pytest.mark.parametrize("body, piece", [
    ("el.outerHTML = '<b>' + name + '</b>';", "markup from a value: name"),
    ("el.innerHTML += `<b>${name}</b>`;", "markup from a value: name"),
    ("el.insertAdjacentHTML('beforeend', '<i>' + name.label);", "markup from a value: name.label"),
    ("document.write(name);", "markup from a value: name"),
    ("var html = ''; html += '<td>' + name + '</td>'; el.innerHTML = html;",
     "markup from a value: name"),
    ("var rows = []; rows.push(name); el.innerHTML = rows.join('');", "markup from a value: name"),
    ("el.innerHTML = [1, 2].map(function (n) { return '<li>' + name + esc(n); }).join('');",
     "markup from a value: name"),
    ("el.innerHTML = name.length ? 'x' : name.size;", "markup from a value: name.size"),
    ("el.innerHTML = '<a href=\"' + esc(name) + '\">x</a>';",
     "an address or a style from a value: name"),
    ("el.innerHTML = '<div style=\"' + esc(name) + '\">x</div>';",
     "an address or a style from a value: name"),
    ("el.innerHTML = '<b title=' + esc(name) + '>x</b>';",
     "a value in a tag without quotes: esc(name)"),
    ("el.innerHTML = '<a class=x href=/a' + esc(name) + ' title=\"y\">x</a>';",
     "a value in a tag without quotes: esc(name)"),
    ("el.innerHTML = '<div ' + esc(name) + '>x</div>';",
     "a value in a tag without quotes: esc(name)"),
    ("el.innerHTML = name.render();","markup from a value: name.render()"),
    ("el.src = '/api/x/' + name;", "an address or a style from a value: name"),
    ("el.setAttribute('HREF', name);", "an address or a style from a value: name"),
    ("el.setAttribute(name, 'x');", "an attribute named by a value: el.setAttribute(name, 'x')"),
    ("el.style.cssText = 'color:' + name;", "an address or a style from a value: name"),
    ("el.formAction = name;", "an address or a style from a value: name"),
    ("make('a', { href: name, text: 'x' });", "an address or a style from a value: name"),
    ("el.textContent = 'n ' + esc(name);", "textContent set from esc(): esc(name)"),
    ("window.open(name);", "an address or a style from a value: name"),
    ("window.open('/reform#' + name, 'cc_x', 'width=9');",
     "an address or a style from a value: name"),
    ("location.assign(name);", "an address or a style from a value: name"),
    ("window.location.replace('/x?' + name);", "an address or a style from a value: name"),
    ("location = name;", "an address or a style from a value: name"),
    ("window.location = name;", "an address or a style from a value: name"),
    ("document.location.href = name;", "an address or a style from a value: name"),
    ("var f = document.createRange().createContextualFragment('<b>' + name);",
     "markup from a value: name"),
    ("var d = new DOMParser().parseFromString(name, 'text/html');", "markup from a value: name"),
    ("eval(name);", "code from a value: name"),
    ("var f = new Function('a', 'return a' + name);", "code from a value: name"),
    ("var f = Function(esc(name));", "code from a value: esc(name)"),
])
def test_each_way_of_making_markup_or_an_address_is_read(body, piece):
    faults = _with_function(body)
    assert len(faults) == 1 and f"(shown) {piece}" in faults[0], faults


@pytest.mark.parametrize("body, fault", [
    ("function row(x) { return '<td>' + x + '</td>'; } el.innerHTML = row(name);",
     "(shown.row) markup from a value: x"),
    ("var row = function (x) { return x ? '<b>' + esc(x) + '</b>' : x.y; }; "
     "el.innerHTML = row(name);", "(shown.row) markup from a value: x.y"),
    ("var row = (x) => '<i>' + x; el.innerHTML = row(name);", "(shown.row) markup from a value: x"),
    ("function link(x) { return '/api/' + x; } el.href = link(name);",
     "(shown.link) an address or a style from a value: x"),
    ("function esc(s) { return s; } el.innerHTML = esc(name);",
     "(shown.esc) markup from a value: s"),
    ("function cls(x) { return x; } el.innerHTML = '<b class=' + cls('a') + '>';",
     "(shown.cls) a value in a tag without quotes: x"),
])
def test_a_function_that_returns_markup_is_judged_by_what_it_returns(body, fault):
    faults = _with_function(body)
    assert len(faults) == 1 and fault in faults[0], faults


@pytest.mark.parametrize("body", [
    "el.innerHTML = '<b>' + esc(name) + '</b>' + tile('g', 1, name) + tile(name, name, name);",
    "function row(x) { return '<td>' + esc(x) + '</td>'; } "
    "el.innerHTML = row(name) + row(name.y);",
    "function n(x) { return x ? (x / 1e9).toFixed(1) : '0'; } "
    "el.innerHTML = '<b class=n' + n(name) + '>';",
    "el.innerHTML = (name.x * 2).toFixed(1) + Math.round(name.y) + parseInt(name.z, 10);",
    "var html = ''; html += '<td>' + esc(name) + '</td>'; el.innerHTML = html;",
    "var st = []; if (name) st.push('cursor:pointer'); "
    "el.innerHTML = '<tr style=\"' + st.join(';') + '\">';",
    "el.innerHTML = name && '<b>x</b>';",
    "el.href = '/api/x?name=' + encodeURIComponent(name);",
    "el.href = URL.createObjectURL(name);",
    "el.textContent = name + ' & <b>';",
    "var u = URL.createObjectURL(name); window.open(u, '_blank');",
    "location.replace('/reform'); location.reload(); name.replace(/a/g, name);",
    "var f = document.createRange().createContextualFragment('<b>' + esc(name) + '</b>');",
])
def test_what_the_page_builds_from_passing_pieces_passes(body):
    assert _with_function(body) == []


@pytest.mark.parametrize("text, rule", [
    ("<p>{{ d.name or 'none'|e|safe }}</p>", "|safe on a value"),
    ("<p>{{ Markup(name) }}</p>", "markup taken as it is: Markup("),
    ("{% autoescape false %}{{ name }}{% endautoescape %}", "markup taken as it is"),
])
def test_a_template_that_takes_a_value_as_markup_fails(text, rule):
    faults = _with_template(text)
    assert len(faults) == 1 and rule in faults[0], faults


def test_safe_on_a_literal_or_the_escaped_tree_passes():
    assert _with_template("<p>{{ name or '&#8212;'|safe }} {{ tree_json|safe }}</p>") == []


