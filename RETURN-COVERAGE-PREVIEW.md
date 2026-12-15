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

To also report authored `say`/print statements, simple single-target
`set NAME to VALUE` assignments, explicit list or table removals, direct
`fail with` statements, counted `repeat N times` headers, and direct collection `for every` headers, use
`--statement-coverage-preview` instead.
It follows the same single-file and incomplete-run rules. Its format is
`plain-statement-coverage-preview`, and its `statement` values are `print`,
`assign`, `remove`, `fail`, `repeat`, `for_each`, and `return`. An authored
loop of either supported kind is marked on header entry, even if its body
runs zero times. A caught failure may count as
a hit; an uncaught failure that stops a worker still makes the report
incomplete. The return-only flag keeps its previous output. This does not
cover numeric updates (such as `double`), special assignment forms, file
removal, other loop headers or other statement types.

To see both explicitly authored `if` arms and the same selected statements
in one screenless report, use `--source-coverage-preview`. Its version-2
format is `plain-source-coverage-preview`: branch points have
`kind: "branch"` and an `arm` of `then` or `else`; statement points keep
the fields described above. This option follows the same incomplete-run
rules and does not change any of the earlier reports.
