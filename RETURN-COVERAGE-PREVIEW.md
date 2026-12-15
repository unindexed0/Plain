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

Use `--statement-coverage-preview` for these authored statements as well
as returns:

- `say`, simple `set NAME to VALUE`, field assignment, and `double NAME`;
- list addition, list or table removal, sorting, and reversal;
- counted `repeat`, collection and numeric `for every`, `repeat until`,
  direct `while` (including `as long as`), and explicit loop transfers;
- `fail with` and the opening sentence of a `try the following` block;
- direct file overwrites, appends, text reads, copies, and deletions.

A loop header counts on entry even if the body never runs. An I/O statement
counts on entry even if it raises an error. A caught failure can count as
a hit; an uncaught failure that stops a worker makes the report incomplete.
Inline try and transaction phrases do not get a block-TRY point.

The format is `plain-statement-coverage-preview`. Its `statement` values are
`print`, `assign`, `set_field`, `double`, `add`, `remove`, `sort`, `reverse`,
`repeat`, `for_each`, `for_range`, `until`, `while`, `break`, `continue`,
`fail`, `try`, `write_file`, `append_file`, `read_file`, `copy_file`,
`delete_file`, and `return`. This preview still excludes numeric and text
additions, other numeric updates, implicit file reads, and program exit.
The return-only flag keeps its previous output.

To see both explicitly authored `if` arms and the same selected statements
in one screenless report, use `--source-coverage-preview`. Its version-2
format is `plain-source-coverage-preview`: branch points have
`kind: "branch"` and an `arm` of `then` or `else`; statement points keep
the fields described above. This option follows the same incomplete-run
rules and does not change any of the earlier reports.
