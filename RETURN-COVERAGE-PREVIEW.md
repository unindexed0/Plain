# Authored return coverage preview

Run one screenless test file:

```sh
plain test FILE --return-coverage-preview
python3 engc.py test FILE --return-coverage-preview
```

The native compiler supports this preview on Linux. The reference compiler
uses its interpreter. Use the option by itself and leave
`PLAIN_UNIT_COVERAGE` unset. Existing branch coverage reports are unchanged.

Test results and missed source locations go to stdout. The separate JSON
report on stderr has `version: 2` and `format: "plain-return-coverage-preview"`.
Each point has a path relative to the entry directory, a start and
end-exclusive source span, `kind: "statement"`, `statement: "return"` and
a boolean `hit`. Line and column numbers are one-based. The report combines
hits from all successful worker executions, including completed executions
with failed assertions. A worker that exits early makes the report
incomplete, discards partial points and causes a nonzero exit.

This preview covers explicitly written returns in the entry file and its
local modules, not generated statements, app tests, or other statements.

Use `--statement-coverage-preview` to also report authored `say`/print,
simple `set NAME to VALUE`, explicit field writes such as
`set the FIELD of NAME to VALUE`, direct `add ... to ...` on a list,
single-variable `double NAME`, explicit list or table removal, direct list
`sort` (with or without a key), direct list `reverse`, and explicit
loop commands such as `stop the loop` and `skip this one`, direct
`fail with`, block `try the following` openers, file overwrites
(`say ... to file ...`), file appends (`add ... to file ...`), and text-file reads
(`read the file ... into ...`).
Inline try and transaction phrases are not covered by the block-TRY point. Supported loop
headers include counted `repeat`, collection traversal and numeric ranges
written with `for every`, explicit `repeat until`, and direct `while`
(including `as long as`). The report marks a header on entry, even when
the body never runs. A caught failure can count as a hit; an uncaught
failure that stops the worker still makes the report incomplete.

This option uses the same single-file and incomplete-run rules. Its format
is `plain-statement-coverage-preview`. The `statement` values are `print`,
`assign`, `remove`, `fail`, `repeat`, `for_each`, `for_range`, `until`, `while`,
`write_file`, `read_file`, `add`, `double`, `break`, `continue`, `sort`,
`reverse`, `try`, `set_field`, `append_file`, `copy_file`, and `return`. Numeric or text additions, other numeric
updates (such as `halve`),
special assignment forms, implicit file reads, file removal, program
exit, and other loop headers and statement types are not covered. The
return-only flag keeps its previous output.

To see both explicitly authored `if` arms and the same selected statements
in one screenless report, use `--source-coverage-preview`. Its version-2
format is `plain-source-coverage-preview`: branch points have
`kind: "branch"` and an `arm` of `then` or `else`; statement points keep
the fields described above. This option follows the same incomplete-run
rules and does not change any of the earlier reports.
