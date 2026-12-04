"""Database-neutral Boolean search strings: parsing and rendering.

Grammar (operators must be written in capitals)::

    expr     := and_expr ( OR and_expr )*
    and_expr := atom ( (AND | AND NOT | NOT) atom )*
    atom     := word | "a phrase" | ( expr )

A word may contain ``*`` (any number of characters, usually at the end:
``simulat*``) and ``?`` (exactly one character). The parser accepts a wildcard
anywhere in a word; what a database does with it differs, and each adapter
says so in its warnings.

Each database adapter renders the parsed tree into its own syntax, always
with explicit brackets, so operator precedence never differs between
databases.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator, Union


class QueryError(ValueError):
    """The search string could not be understood."""


@dataclass(frozen=True)
class Term:
    text: str

    @property
    def wildcard(self) -> bool:
        return "*" in self.text or "?" in self.text


@dataclass(frozen=True)
class Phrase:
    text: str

    @property
    def wildcard(self) -> bool:
        return "*" in self.text or "?" in self.text


@dataclass(frozen=True)
class And:
    items: tuple


@dataclass(frozen=True)
class Or:
    items: tuple


@dataclass(frozen=True)
class AndNot:
    left: object
    right: object


Node = Union[Term, Phrase, And, Or, AndNot]

_QUOTES = str.maketrans(
    {
        "“": '"',
        "”": '"',
        "„": '"',
        "«": '"',
        "»": '"',
        "‘": "'",
        "’": "'",
    }
)
_TOKEN = re.compile(r'\(|\)|"[^"]*"|[^\s()"]+')
_WORD_OK = re.compile(r"^[\w\-'./+#&*?]+$", re.UNICODE)
_OPERATORS = {"AND", "OR", "NOT"}


def _tokenize(text: str) -> list[tuple[str, str]]:
    text = text.translate(_QUOTES)
    tokens: list[tuple[str, str]] = []
    pos = 0
    for match in _TOKEN.finditer(text):
        if text[pos : match.start()].strip():
            raise QueryError("A quotation mark is opened but never closed.")
        pos = match.end()
        tok = match.group(0)
        if tok in "()":
            tokens.append((tok, tok))
        elif tok.startswith('"'):
            phrase = " ".join(tok[1:-1].split())
            if not phrase:
                raise QueryError("Empty quotation marks: put the phrase between them.")
            if not any(ch.isalnum() for ch in phrase):
                raise QueryError(f'The phrase "{phrase}" has no letter or digit to search for.')
            tokens.append(("PHRASE", phrase))
        elif tok in _OPERATORS:
            tokens.append(("OP", tok))
        elif tok.upper() in _OPERATORS:
            raise QueryError(
                f'Write operators in capitals: {tok.upper()} instead of "{tok}". '
                "To search for the word itself, put it in quotes."
            )
        else:
            if not _WORD_OK.match(tok):
                raise QueryError(
                    f'"{tok}" contains a character this tool cannot translate. '
                    "Put the term in quotes, or pass a native query for the database."
                )
            if not tok.strip("*?"):
                raise QueryError("A wildcard needs letters next to it.")
            if not any(ch.isalnum() for ch in tok):
                raise QueryError(f'"{tok}" has no letter or digit to search for.')
            tokens.append(("TERM", tok))
    if text[pos:].strip():
        raise QueryError("A quotation mark is opened but never closed.")
    return tokens


def _flat(cls, parts: list) -> Node:
    items: list = []
    for part in parts:
        if isinstance(part, cls):
            items.extend(part.items)
        else:
            items.append(part)
    return cls(tuple(items))


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]):
        self.toks = tokens
        self.i = 0
        self.warnings: list[str] = []

    def peek(self) -> tuple[str, str] | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self) -> tuple[str, str]:
        tok = self.toks[self.i]
        self.i += 1
        return tok

    def parse(self) -> Node:
        if not self.toks:
            raise QueryError("The search string is empty.")
        node = self.or_expr()
        if self.peek() is not None:
            raise QueryError("There is a closing bracket without an opening one.")
        return node

    def or_expr(self) -> Node:
        node, mixed = self.and_expr()
        parts = [node]
        while self.peek() == ("OP", "OR"):
            self.take()
            node, used_and = self.and_expr()
            parts.append(node)
            mixed = mixed or used_and
        if len(parts) == 1:
            return parts[0]
        if mixed:
            self.warnings.append(
                "AND and OR are mixed without brackets; AND was applied first. "
                "Add brackets to make the grouping explicit."
            )
        return _flat(Or, parts)

    def and_expr(self) -> tuple[Node, bool]:
        left = self.atom()
        used = False
        while True:
            tok = self.peek()
            if tok == ("OP", "AND"):
                self.take()
                used = True
                if self.peek() == ("OP", "NOT"):
                    self.take()
                    left = AndNot(left, self.atom())
                else:
                    left = _flat(And, [left, self.atom()])
            elif tok == ("OP", "NOT"):
                self.take()
                used = True
                left = AndNot(left, self.atom())
            elif tok is not None and tok[0] in ("TERM", "PHRASE", "("):
                shown = tok[1] if tok[0] != "(" else "("
                raise QueryError(
                    f'Two search terms stand next to each other near "{shown}" without AND or OR '
                    "between them. Add an operator, or put a multi-word phrase in quotes."
                )
            else:
                return left, used

    def atom(self) -> Node:
        tok = self.peek()
        if tok is None:
            raise QueryError("The search string ends where a term was expected.")
        kind, value = self.take()
        if kind == "TERM":
            return Term(value)
        if kind == "PHRASE":
            return Phrase(value)
        if kind == "(":
            node = self.or_expr()
            nxt = self.peek()
            if nxt is None or nxt[0] != ")":
                raise QueryError("A bracket is opened but never closed.")
            self.take()
            return node
        if kind == "OP":
            hint = ""
            if value == "NOT":
                hint = (
                    " NOT only takes records away from what stands before it, so it cannot open "
                    "a search or a bracket, or follow OR. Write it as: wanted NOT unwanted."
                )
            raise QueryError(f"{value} stands where a search term was expected.{hint}")
        raise QueryError("There is a closing bracket where a term was expected.")


def parse(text: str) -> tuple[Node, list[str]]:
    """Parse a neutral search string. Returns the tree and any warnings."""
    parser = _Parser(_tokenize(text or ""))
    node = parser.parse()
    return node, parser.warnings


def leaves(node: Node) -> Iterator[Union[Term, Phrase]]:
    if isinstance(node, (Term, Phrase)):
        yield node
    elif isinstance(node, (And, Or)):
        for item in node.items:
            yield from leaves(item)
    elif isinstance(node, AndNot):
        yield from leaves(node.left)
        yield from leaves(node.right)


class Renderer:
    """Turns a parsed tree back into text. Adapters override the pieces."""

    and_op = " AND "
    or_op = " OR "
    not_op = " AND NOT "

    def term(self, node: Term) -> str:
        return node.text

    def phrase(self, node: Phrase) -> str:
        return f'"{node.text}"'

    def group(self, text: str) -> str:
        return f"({text})"

    def render(self, node: Node, top: bool = True) -> str:
        if isinstance(node, Term):
            return self.term(node)
        if isinstance(node, Phrase):
            return self.phrase(node)
        if isinstance(node, And):
            text = self.and_op.join(self.render(item, False) for item in node.items)
        elif isinstance(node, Or):
            text = self.or_op.join(self.render(item, False) for item in node.items)
        elif isinstance(node, AndNot):
            text = self.render(node.left, False) + self.not_op + self.render(node.right, False)
        else:  # pragma: no cover - guarded by the parser
            raise QueryError(f"Unknown query node: {node!r}")
        return text if top else self.group(text)


def canonical(node: Node) -> str:
    """The neutral form with every grouping made explicit."""
    return Renderer().render(node)
