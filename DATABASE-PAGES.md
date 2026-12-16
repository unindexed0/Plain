# Read-only SQLite pages

Use a bounded read of an existing managed SQLite table without declaring
an eager kept collection just to display its rows:

    run the page "orders" on "orders.db" by "priority" ascending with "status", wanted and remember the rows as rows.
    run the page "orders" on "orders.db" by "priority" ascending with "status", wanted, previous, key and remember the rows as rows.

The continuation is exclusive. Pass the last row's original sort value and
integer _id, with the same filter and ordering. The filter is text, sort
cursor is number/decimal/text, and table/sort/filter identifiers are literal
ASCII identifiers. Descending reverses both order terms. The table needs
one INTEGER PRIMARY KEY named _id. Only finite numeric or text sort values with integer keys participate; NULL,
BLOB and non-finite numeric sort values are excluded. At most 50 JSON rows are returned. An empty page ends
the traversal; a full page does not promise another row. Results are stable
on unchanged data; requests do not share a snapshot.

One read-only SQLite connection and transaction span the tie-key seek and,
if necessary, the later-sort seek. Each receives only the remaining budget.
An index on (filter column, sort column, _id) permits efficient deep seeks;
without it SQLite may scan internally, but the app gets only its page.
No automatic database or index creation. PostgreSQL and workspace-scoped
(workspace) storage are not admitted; an atomic kept change still excludes
all database reads, including this statement. No arbitrary filters, sort
expressions, custom page sizes, totals, or offset support.

The authored examples/web/order-pages.eng serves /orders?status=Assigned
and /recent?status=Assigned from orders.db. Set priority and key to the last
row's values for the next page. Ordinary kept collections and ordinary
run-the-query statements are unchanged.
