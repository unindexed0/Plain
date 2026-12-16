# Windowed tables of records

Run `plain run examples/apps/window.eng`. Focus the scroll area and use the arrow keys to select
a record; Enter on its link opens it. Scroll away, then sort by Iops twice. The selected link
should return both times. Search for a missing word and clear the search to see it again.

Tables of up to 100 records retain the existing markup. With JavaScript, larger tables use
an inert data block rather than mounting all server-rendered rows. The browser renders 52px
rows with four extra rows on either side. Two empty spacer rows preserve scroll extent.
The bound is ceil(scroll area's client height / 52) + 11 rows including spacers.
Search and sort still operate on the complete list. The record link is the selection key;
without links the original ordinal is stable within the current screen only.
Use `show a roster of ... with the columns ...` for an explicit semantic list rather than
a table. For an example, run `plain run examples/apps/window-list.eng`.
It shares the same sort, search, keyboard navigation and selection behavior. Without JavaScript,
tables and lists render ordinary working links without sort or search.
This does not paginate server data, virtualize arbitrary card loops or save selection across navigation.

Build the example as ./window, then run `python tests/window_browser.py ./window`
with Playwright installed (optionally set CHROMIUM to the Chromium executable).

Set RECORD_LIST=1 when running the browser test against the roster example.
