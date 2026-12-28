"""Opt-in local inspection. Never call core, plugins, include loaders or crawler services."""

import argparse
import difflib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from ma.parser import _ALIASES, _ATTRIBUTE
from markai_crawler.config import SUPPORTED_COMMANDS
from markai_crawler.instructions import Instruction, parse_text, plan, split_lines


def preview(source: str) -> list[str]:
    """Explain v1 built-ins, Knowledge metadata and standalone crawler eligibility."""
    located, warnings = parse_text(source)
    rows = [f"warning: {message}" for message in warnings]
    if source.startswith(("---\n", "---\r")):
        rows.append("warning: Knowledge removes valid front matter first. Preview body separately.")
    seen = False
    for kind, item, line, end in located:
        name, attrs = item["command"], item["attributes"]
        label = f"L{line}-{end} {kind} {name}"
        if kind == "definition":
            rows.append(f"{label} defaults={json.dumps(attrs, sort_keys=True)}")
            continue
        core = "timestamp write .markai/LAST_SYNC.txt" if name == "/sync" else "log only"
        knowledge = "no metadata"
        data = item.get("data", {}).get("knowledge")
        if name == "setup" and isinstance(data, dict) and not seen:
            seen = True
            keys = ("owner", "author", "date", "status")
            fields = {k: data[k] for k in keys if isinstance(data.get(k), str) and data[k]}
            knowledge = f"first setup fields={json.dumps(fields)}"
        if name == "include":
            crawler = "unresolved include (never followed)"
        else:
            instruction = Instruction(name, attrs, "preview.ma", line, "local")
            update, reason = plan(instruction, SimpleNamespace(allowed_commands=SUPPORTED_COMMANDS))
            crawler = f"refused: {reason}"
            if update:
                crawler = f"candidate paths={update.paths!r} protected={instruction.locked}"
        priority = attrs.get("preempt", attrs.get("prio")) == "true"
        rows.append(
            f"{label} effective={json.dumps(attrs, sort_keys=True)} priority={priority}\n"
            f"  core: {core}\n  knowledge: {knowledge}\n  crawler: {crawler}"
        )
    return rows or ["No active directives"]


def compare(before: str, after: str) -> str:
    """Compare interpretations without processing either document."""
    left, right = ("\n".join(preview(s)).splitlines() for s in (before, after))
    return "\n".join(difflib.unified_diff(left, right, "before", "after", lineterm="")) or (
        "No reader changes"
    )


@dataclass(frozen=True)
class Edit:
    original: bytes
    changed: bytes
    scope: str
    affected: tuple[int, ...]
    diff: str

    def undo(self, current: bytes) -> bytes:
        if current != self.changed:
            raise ValueError("edited bytes have changed")
        return self.original


def edit(raw: bytes, line: int, key: str, value: str, *, scope: str) -> Edit:
    """Splice one existing attribute. Refuse ambiguous, locked or shadowed edits."""
    source = raw.decode("utf-8")
    located, warnings = parse_text(source)
    if warnings:
        raise ValueError("resolve parser warnings before editing")
    if any(c in value for c in '"\r\n\x00'):
        raise ValueError("expected a single quoted attribute value without quotes or newlines")
    target = next((entry for entry in located if entry[2] == line), None)
    if not target or not target[1]["command"].startswith("/"):
        raise ValueError("select an accepted slash call or definition header")
    kind, item, _, _ = target
    expected = "definition" if kind == "definition" else "call"
    if scope != expected:
        raise ValueError(f"expected --scope {expected}")
    name = item["command"]
    definition = next(i for k, i, _, _ in located if k == "definition" and i["command"] == name)
    if scope == "call" and any(
        _ALIASES.get(k, k) == _ALIASES.get(key, key) for k in definition["attributes"]
    ):
        raise ValueError("shadowed by definition, select its header instead")
    affected = tuple(
        n
        for k, i, n, _ in located
        if k == "instruction" and i["command"] == name and (scope == "definition" or n == line)
    )
    selected = {line, *affected}
    for _, i, n, _ in located:
        if n in selected:
            attrs = i["attributes"]
            if attrs.get("locked", attrs.get("lock")) == "true":
                raise ValueError(f"locked at line {n}")
    parts = re.split(r"(\r\n|\r|\n)", source)
    index = 2 * (line - 1)
    old = parts[index]
    match = next((m for m in _ATTRIBUTE.finditer(old) if m[1] == key), None)
    if not match:
        raise ValueError("attribute is absent on the selected source line")
    parts[index] = old[: match.start(2)] + value + old[match.end(2) :]
    changed = "".join(parts)
    updated, warnings = parse_text(changed)
    if warnings or [(k, i["command"], a, b) for k, i, a, b in updated] != [
        (k, i["command"], a, b) for k, i, a, b in located
    ]:
        raise ValueError("edit changes directive structure")
    diff = "\n".join(
        difflib.unified_diff(
            split_lines(source), split_lines(changed), "original", "edited", lineterm=""
        )
    )
    return Edit(raw, changed.encode(), scope, affected, diff or "No source changes")


# Each group expresses one intent. Count it once even when many synonyms occur.
_GROUPS = (
    "sync timestamp last_sync",
    "lock locked immutable",
    "ring0 restricted",
    "include includes",
    "retry recover recovery requeue",
    "failure failures failed",
    "inspect inspectable diagnose",
    "schedule scheduling scheduled",
    "build builds",
    "reminder reminders",
    "write writes writing",
    "stop stops cancel",
    "artifacts artifact",
    "errors error",
    "limits limit",
    "update_docs",
)
_TERMS = {word: group.split()[0] for group in _GROUPS for word in group.split()}
_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "can",
        "do",
        "does",
        "for",
        "how",
        "i",
        "in",
        "is",
        "it",
        "of",
        "on",
        "the",
        "to",
        "what",
        "where",
        "with",
    ]
)
_EFFECTS = {"write", "retry", "stop", "runs", "reports", "refuses", "logs", "reads", "pulls"}


def _terms(text):
    words = re.findall(r"\w+", text.casefold())
    return {_TERMS.get(w, w) for w in words if w not in _STOP}


@dataclass(frozen=True)
class Hit:
    path: Path
    line: int
    historical: bool
    excerpt: str

    def __str__(self):
        version = "history" if self.historical else "current"
        return f"[{version}] {self.path}:{self.line}  {self.excerpt}"


def search(query: str, paths, *, history=(), limit=5) -> list[Hit]:
    """Rank one cited passage per explicit local document. Never follow includes."""
    wanted = _terms(query)
    if not wanted or limit < 1:
        raise ValueError("use a meaningful query and positive result limit")
    results = []
    history = set(history)
    for path in sorted(set(paths) | history):
        historical = path in history or bool(re.match(r"(?i)^(MARKAI_V\d|RFC_MARKAI)", path.name))
        lines = split_lines(_read(path).decode())
        best = None
        heading = set()
        for number, line in enumerate(lines, 1):
            if line.startswith("#"):
                heading = _terms(line)
            if not line.strip() or line.lstrip().startswith("@ai:"):
                continue
            terms = _terms(line)
            direct = len(wanted & terms)
            context = len(wanted & (terms | heading))
            if not direct or context * 2 < len(wanted):
                continue
            score = (
                context,
                direct,
                bool(terms & _EFFECTS),
                query.casefold() in line.casefold(),
                -len(line),
                -number,
            )
            if best is None or score > best[0]:
                best = score, Hit(path, number, historical, line.strip())
        if best:
            score, hit = best
            results.append(((historical, *(-v for v in score[:-1]), str(path)), hit))
    return [hit for _, hit in sorted(results)[:limit]]


def _read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"expected regular file: {path}")
    return path.read_bytes()


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    show = commands.add_parser("preview", help="inspect one document or compare two")
    show.add_argument("file", type=Path)
    show.add_argument("after", type=Path, nargs="?")
    patch = commands.add_parser("edit", help="preview a splice or save a new copy")
    patch.add_argument("file", type=Path)
    patch.add_argument("line", type=int)
    patch.add_argument("key")
    patch.add_argument("value")
    patch.add_argument("--scope", required=True, choices=["call", "definition"])
    patch.add_argument("--out", type=Path, help="exclusive new file, never overwrite")
    find = commands.add_parser("search", help="search local documents")
    find.add_argument("query")
    find.add_argument("paths", nargs="+", type=Path)
    find.add_argument("--history", action="append", default=[], type=Path)
    find.add_argument("--limit", type=int, default=5)
    args = cli.parse_args(argv)
    try:
        if args.action == "search":
            hits = search(args.query, args.paths, history=args.history, limit=args.limit)
            if not hits:
                print("No matching passages")
                return 1
            for hit in hits:
                print(hit)
        elif args.action == "preview":
            source = _read(args.file).decode()
            if args.after:
                print(compare(source, _read(args.after).decode()))
            else:
                print("\n".join(preview(source)))
        else:
            change = edit(_read(args.file), args.line, args.key, args.value, scope=args.scope)
            print(f"Scope: {change.scope}. Affected calls: {list(change.affected)}")
            print(change.diff)
            print(compare(change.original.decode(), change.changed.decode()))
            if args.out:
                with os.fdopen(
                    os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
                ) as stream:
                    stream.write(change.changed)
        return 0
    except (ValueError, OSError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
