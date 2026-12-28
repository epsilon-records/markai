# Review MarkAI documents offline

Run these opt-in commands from the checkout with Python 3.11 or newer and
`PYTHONPATH=tools`, or use the installed package. The reviewer reads explicit
UTF-8 files. It never processes instructions, loads plugins, follows includes,
contacts services or writes an index. Ordinary v1 processing is unchanged.

## Compare reader behavior

Save this example as `before.ma` in a private working directory.

```text
@ai:def /update_docs sec="normal"
@ai:end
@ai: /update_docs paths="README.md" purpose="Check examples"
@ai: /update_docs paths="guide.md" purpose="Check setup"
```

```sh
export PYTHONPATH=tools
python -m ma.review preview before.ma
python -m ma.review edit before.ma 1 sec ring0 --scope definition
python -m ma.review edit before.ma 1 sec ring0 --scope definition --out after.ma
python -m ma.review preview before.ma after.ma
```

The definition edit changes calls on lines 3 and 4. Both go from crawler
candidates to refusals requiring human review. The built-in core would log
both, and neither supplies Knowledge metadata. Preview displays source order,
effective attributes and priority. A warning indicates a v1 parser diagnostic.
The comparison covers interpreted changes only. Use the edit diff for spelling
and spacing changes.

- Core models the built-in timestamp write or logging, without user hooks.
- Knowledge shows string fields from the first setup with a knowledge object.
  Pass the Markdown body after front matter. The reviewer does not resolve
  YAML fallback, ownership or access rights.
- The crawler uses its real single-call validator with the supported command
  list. A candidate still needs repository policy, permitted files, review
  and budget. Includes remain unresolved. No repository is scanned.

## Edit and reverse one value

```sh
python -m ma.review edit before.ma 3 purpose "Check links" --scope call --out copy.ma
python -m ma.review edit copy.ma 3 purpose "Check examples" --scope call --out restored.ma
cmp before.ma restored.ma
```

Select a one-based header or call line, an existing key and its new value.
Without `--out` there is only a preview. With it, the tool creates a fresh
file and refuses to replace anything. Retain the original for rollback,
especially if you set a lock. Review output and command history can contain
private text. Avoid secret values and use trusted local paths.

Only the selected value changes. The diff displays normalized line endings
while the output retains the original UTF-8 bytes elsewhere. Invalid documents
with warnings, affected locks, shadowed call attributes including aliases,
embedded quotes or line breaks, missing keys and non-slash directives are
refused. The tool does not add attributes or edit JSON blocks.

## Find a cited passage

```sh
python -m ma.review search "does locked stop the crawler" tools/markai_crawler/README.md MARKAI_V*.md
python -m ma.review search "sync" tools/ma/README.md --history MARKAI_V1.0.md --limit 1
```

Each hit gives the source class, path, one-based line and exact trimmed text.
Matching current sources precede history. The filename prefixes `MARKAI_V`
followed by a digit and `RFC_MARKAI` designate history. Repeat `--history`
for other historical files. All other paths are treated as current by caller
choice. This classification does not verify publication dates or trust.

Search scans the supplied files in memory. It scores term coverage in the line
and preceding heading, then direct matches, effect words, phrase matches and
brevity. Small English synonym groups connect terms such as sync and timestamp.
At least half the query concepts must match, with one on the line. It skips
standalone directive lines but can return examples or partial sentences. Check
the citation in context. Results are limited to one passage per file. Exit
codes are 0 for success, 1 for no hits and 2 for invalid input or I/O errors.

## Python API

```python
from pathlib import Path
from ma.review import compare, edit, preview, search

raw = Path("before.ma").read_bytes()
print(*preview(raw.decode()), sep="\n")
change = edit(raw, 1, "sec", "ring0", scope="definition")
assert change.affected == (3, 4)
print(change.diff)
print(compare(raw.decode(), change.changed.decode()))
assert change.undo(change.changed) == raw  # rejects a later, different edit
for hit in search("sync", [Path("tools/ma/README.md")]):
    print(hit.path, hit.line, hit.excerpt)
```

## Local checks and limits

Run `PYTHONPATH=tools python -m pytest -q tools/ma/tests/test_reader_pilot.py`
with the [test dependencies](README.md#python-api-and-testing). The tests cover
mixed endings, tabs, non-ASCII text, no final newline, protected source,
inert previews, refusal cases and historical ranking.

Using the e1694cb corpus on Python 3.13.5, the ma and markai_crawler READMEs plus
MARKAI_V1.0.md and MARKAI_V1.1.md totaled 31,940 bytes. The current guide
ranked first for sync, locked, include and ring0. Across 101 in-process
searches for “does locked stop the crawler”, including file reads, median
time was 4.8 ms and the 96th sorted observation was 80 ms on a shared Linux
host. This small smoke test measures neither cold CLI startup nor general
relevance. Use small trusted inputs. The reviewer retains full documents in
memory and does not provide a sandbox.
