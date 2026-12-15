# Authored screenless coverage previews

Run one screenless test file and use one preview flag by itself, with
`PLAIN_UNIT_COVERAGE` unset. Native preview reports are supported on Linux;
the reference compiler uses its interpreter.

| Flag | Points included | JSON `format` |
| --- | --- | --- |
| `--return-coverage-preview` | The historical set of explicitly authored RETURN points | `plain-return-coverage-preview` |
| `--statement-coverage-preview` | The selected authored statements listed below | `plain-statement-coverage-preview` |
| `--source-coverage-preview` | The same selected statements plus captured authored IF arms | `plain-source-coverage-preview` |

For example, use `plain test FILE --source-coverage-preview` or
`python3 engc.py test FILE --source-coverage-preview`. None of these flags
changes the separate app or legacy `PLAIN_UNIT_COVERAGE` reports.

## Reading the report

The terminal summary and missed source locations go to stdout. A produced
preview report is JSON on stderr with `version: 2`, its `format`, `complete`
and `points`. Each point includes a path relative to the entry directory
and an end-exclusive `span` of four one-based line and Unicode-scalar column
numbers. A statement has `kind: "statement"` and a `statement` label; an IF
arm has `kind: "branch"` and `arm: "then"` or `"else"`. Both have a boolean
`hit`. Matching physical points in the entry file and local imports combine across
test cases and specializations.

A statement hit means **entry**, not successful completion of the action.
A zero-trip loop enters its header, not its body. A caught error can leave
reached points in a complete report. An assertion mismatch can leave a
complete report but still fail the command. If a worker fails to provide a
usable trace, the report is incomplete with an empty point list and the
command fails. Compile and option errors can be plain diagnostics rather
than preview JSON.

In CI, retain the command's exit status separately from its coverage artifact:

```sh
unset PLAIN_UNIT_COVERAGE
status=0
plain test FILE --source-coverage-preview 2>coverage.json || status=$?
# Publish coverage.json only if it validates as a version-2 report.
# Keep a valid report even when an assertion failed.
exit "$status"
```

## Statement inventory

| `statement` label | Selected authored operation |
| --- | --- |
| `return`, `print` | Supported explicit RETURN sites; direct PRINT, not generated repeated-print steps |
| `assign`, `set_field` | Simple `set NAME to VALUE`; explicit SET of a selected record field |
| `double`, `halve` | Selected direct scalar variable DOUBLE and HALVE |
| `add`, `add_number` | Selected list ADD; selected numeric ADD to a scalar variable |
| `remove`, `sort`, `reverse` | Collection REMOVE (value, index, or table key), direct list SORT and REVERSE |
| `repeat`, `for_each`, `for_range`, `until`, `while` | Explicit counted REPEAT, collection and numeric FOR, explicit UNTIL, and direct WHILE (including `as long as`) |
| `break`, `continue` | Explicit loop transfers |
| `fail`, `try` | Direct textual FAIL and the opener of an explicit block TRY |
| `write_file`, `append_file`, `read_file`, `copy_file`, `delete_file` | Direct overwrite, append, text read, block copy, and file delete |
| `call`, `wait`, `cancel_pending` | Selected standalone command call, timed WAIT, and built-in CANCEL PENDING |

The preview records supported physical children in tracked IF and direct
WHILE bodies, and in inline counted REPEAT, explicit UNTIL, collection
FOR EACH, TRY_TO, and ON_ERROR bodies. Inline actions of numeric FOR
RANGE and OTHERWISE, and comma-inline definition bodies, do not yet
supply child points. Numeric FOR RANGE still has a header point. Newly
tracked inline children do not add wrapper, generated, or legacy IF
or RETURN points.

This is a selected preview, not an inventory of all Plain source operations.
It excludes generated dispatch, test probes, synthetic handler bindings,
expression suboperations (including implicit file reads and value calls),
repeated PRINT as a distinct action, typed-payload FAIL, text addition,
index/key SET, other numeric updates, WAIT FOR job results, program EXIT,
and app scenarios. Inline TRY and transaction wrappers have no block-TRY
point. Unretained definitions are not necessarily represented as misses.
