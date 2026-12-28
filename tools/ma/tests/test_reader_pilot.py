"""Offline behavior and source fidelity of the opt-in reviewer."""

import logging
import socket
from pathlib import Path

import pytest

from ma import core
from ma.parser import Diagnostic, locate_directives
from ma.review import compare, edit, main, preview, search

ROOT = Path(__file__).resolve().parents[3]
DOC = (
    '@ai:define /sync prio="false"\n'
    "opaque\n@endai\n"
    '@ai: /sync preempt="true" label = "old"\n'
    '@ai: /sync label="two"'
)


def test_preview_is_inert(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected side effect")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(core, "process_instructions", forbidden)
    monkeypatch.setattr(core, "execute_instruction", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)
    source = DOC + '\n@ai: include="missing.ma"\n@ai: /undefined'
    rows = "\n".join(preview(source))
    assert "priority=False" in rows and "timestamp write" in rows
    assert "unresolved include" in rows and "undefined command" in rows
    assert "command is not on the allowlist" in rows
    assert not list(tmp_path.iterdir())
    assert compare(source, source) == "No reader changes"


def test_structured_diagnostics_preserve_v1_results_and_warnings(caplog):
    lines = [
        "@ai:def bad",
        "@ai:end",
        "@ai:def /x",
        "@ai:end",
        "@ai:def /x",
        "@ai:end",
        "@ai: /x",
        "@ai: /undefined",
        "@ai:end",
        "@ai:setup",
        "invalid",
        "@ai:end",
        "@ai:cmd",
        "[]",
        "@ai:end",
        "@ai:def /unfinished",
    ]
    diagnostics = []
    result = locate_directives(lines, diagnostics=diagnostics)
    assert not caplog.records
    assert diagnostics == [
        Diagnostic(1, "invalid definition"),
        Diagnostic(5, "duplicate definition for /x"),
        Diagnostic(8, "undefined command /undefined"),
        Diagnostic(9, "malformed or unmatched directive"),
        Diagnostic(10, "invalid JSON"),
        Diagnostic(13, "expected cmd object"),
        Diagnostic(16, "missing @ai:end"),
    ]
    assert locate_directives(lines) == result
    assert caplog.messages == [str(d) for d in diagnostics]


@pytest.mark.parametrize("mode", ["default", "error", "disabled"])
def test_diagnostics_do_not_depend_on_logging(mode):
    root = logging.getLogger()
    level, disabled = root.level, root.manager.disable
    try:
        root.setLevel(logging.ERROR if mode == "error" else logging.WARNING)
        logging.disable(logging.CRITICAL if mode == "disabled" else logging.NOTSET)
        settings = root.level, root.manager.disable, tuple(root.filters)
        invalid = DOC + "\n@ai: /undefined"
        assert preview(invalid) == ["warning: Line 6: undefined command /undefined", *preview(DOC)]
        with pytest.raises(ValueError, match="resolve parser warnings"):
            edit(invalid.encode(), 4, "label", "new", scope="call")
        valid = edit(DOC.encode(), 4, "label", "new", scope="call")
        assert valid.changed == DOC.replace("old", "new").encode()
        assert (root.level, root.manager.disable, tuple(root.filters)) == settings
    finally:
        root.setLevel(level)
        logging.disable(disabled)


def test_readers_disagree():
    source = (
        '@ai:def /update_docs locked="true"\n@ai:end\n'
        '@ai: /update_docs paths="docs/**" purpose="proofread"\n'
        '@ai:setup\n{"knowledge":{"owner":"Oracle"}}\n@ai:end\n'
        '@ai:setup\n{"knowledge":{"owner":"Other"}}\n@ai:end'
    )
    rows = "\n".join(preview(source))
    assert "Oracle" in rows and "Other" not in rows
    assert "protected=True" in rows and "core: log only" in rows
    diff = compare(source, source.replace('locked="true"', 'sec="ring0"'))
    assert "-  crawler: candidate" in diff and "+  crawler: refused" in diff
    assert "needs a person" in diff


@pytest.mark.parametrize("ending", ["\n", "\r", "\r\n"])
def test_reversible(ending):
    raw = ("\ufeffTitle\r\n" + DOC.replace("\n", ending)).encode()
    change = edit(raw, 5, "label", "café\t日本", scope="call")
    assert change.changed == raw.replace(b"old", "café\t日本".encode())
    assert change.affected == (5,)
    assert change.undo(change.changed) == raw
    with pytest.raises(ValueError, match="changed"):
        change.undo(change.changed + b"\n")
    assert edit(raw, 5, "label", "old", scope="call").changed == raw
    change = edit(raw, 2, "prio", "true", scope="definition")
    assert change.affected == (5, 6)
    assert '+@ai:define /sync prio="true"' in change.diff
    assert edit(change.changed, 2, "prio", "false", scope="definition").changed == raw


@pytest.mark.parametrize(
    ("line", "key", "value", "scope", "reason"),
    [
        (4, "preempt", "true", "call", "shadowed"),
        (1, "prio", "true", "call", "scope"),
        (2, "prio", "true", "definition", "accepted"),
        (5, "absent", "true", "call", "absent"),
        (4, "label", 'bad"quote', "call", "quotes"),
        (4, "label", "two\nlines", "call", "newlines"),
    ],
)
def test_refuse(line, key, value, scope, reason):
    with pytest.raises(ValueError, match=reason):
        edit(DOC.encode(), line, key, value, scope=scope)


def test_opaque_locked_and_invalid():
    for source in (
        "~~~\n" + DOC + "\n~~~",
        "<!--ai-ignore\n" + DOC + "\nai-ignore-->",
        DOC + ' lock="true"',
        DOC + "\n@ai: /oops",
    ):
        with pytest.raises(ValueError):
            edit(source.encode(), 1, "prio", "true", scope="definition")


def test_cli_exclusive_copy(tmp_path, capsys):
    source, dest = tmp_path / "in.ma", tmp_path / "out.ma"
    source.write_bytes(DOC.encode())
    args = ["edit", str(source), "4", "label", "new", "--scope", "call"]
    assert main(args) == 0
    assert list(tmp_path.iterdir()) == [source]
    assert "Affected calls: [4]" in capsys.readouterr().out
    assert main([*args, "--out", str(dest)]) == 0
    assert main(["preview", str(source), str(dest)]) == 0
    assert "effective=" in capsys.readouterr().out
    for target in (dest, source):
        with pytest.raises(SystemExit):
            main([*args, "--out", str(target)])
    assert source.read_bytes() == DOC.encode()
    assert dest.read_bytes() == DOC.encode().replace(b"old", b"new")


@pytest.mark.parametrize(
    ("query", "reader"),
    [
        ("sync", "ma"),
        ("locked", "markai_crawler"),
        ("ring0", "markai_crawler"),
        ("include", "markai_crawler"),
    ],
)
def test_runtime_beats_history(query, reader):
    paths = [ROOT / "tools" / name / "README.md" for name in ("ma", "markai_crawler")]
    paths.extend(ROOT.glob("MARKAI_V*.md"))
    hits = search(query, paths)
    assert hits[0].path.parent.name == reader and not hits[0].historical
    assert hits[-1].historical
    assert hits[0].excerpt == hits[0].path.read_text().splitlines()[hits[0].line - 1].strip()


def test_offline_rank_and_citations(tmp_path, capsys, monkeypatch):
    current = tmp_path / "guide.ma"
    current.write_text('# Recovery\nRetry the failed job.\n@ai: include="missing.ma"')
    old = tmp_path / "proposal.md"
    old.write_text("Recover failed reminder")
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("network"))
    assert main(["search", "recover failed reminder", str(current), "--history", str(old)]) == 0
    assert capsys.readouterr().out.startswith(f"[current] {current}:2  Retry")
    assert main(["search", "unmatched", str(current)]) == 1
    link = tmp_path / "link"
    link.symlink_to(current)
    with pytest.raises(ValueError):
        search("retry", [link])
