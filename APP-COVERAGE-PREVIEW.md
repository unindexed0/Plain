Linux preview: run `plain test FILE --app-coverage` or
`python3 engc.py test FILE --app-coverage` with PLAIN_UNIT_COVERAGE unset.
Use one local app with screens and scenarios, no additional flags.
Normal test output stays on stdout. Read the final stderr line as JSON
only after a scenario run. Compilation and usage errors may have no report.

Format plain-app-branches-preview is separate from screenless coverage v1 and
the [screenless statement and source previews](RETURN-COVERAGE-PREVIEW.md).
Cases follow declaration order. Each point records file, source span,
then/else arm and a per-case hit boolean. File names are relative to
the physical entry directory. Branches outside that tree (including
symlink targets) are out of scope and omitted. Keep reports local. Failed or prematurely terminated
scenarios have null points, not misses. An incomplete report returns nonzero.
This measures observed branches up to teardown, not pending background work.
