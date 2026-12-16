# Writing Plain: a guide for AI agents

Plain is a programming language written as plain English sentences. Its idea: **the description of a product is
its code.** When a person asks for an app, write down what the app is (its screens, what each shows, what a tap
does) as Plain sentences, and that description compiles; there is nothing else to generate. The person can read
every sentence and check it against what they asked for. Under the screens is a whole language for the logic.

A program is a `.eng` file. The `plain` command checks it, explains how it was read, and compiles it to a native
program through LLVM (`plain build`), or builds and runs it at once (`plain run`).

The one rule that matters most: **the compiler never guesses.** If a sentence can be read in two
ways, it is an error that lists both readings. You fix it with brackets or by rewriting the
sentence. So a program that compiles means exactly one thing, and you can check what that thing is.

For edition-sensitive changes, run the [conformance samples](conformance/) with both compilers.
Each sample cites the specification rule and carries its expected outputs independently.

For independent type conflicts in simple assignment/display code, `plain check FILE --all-type-errors`
reports separate errors when fresh inference can verify they are unrelated. Add `--json` for the
same exact sentence ranges the LSP uses; see [type diagnostics](TYPE-ERRORS.md).

Release numbers and vocabulary editions are independent; see [the version policy](VERSIONING.md).
Preview an [edition migration](EDITION-MIGRATION.md) before exporting new source.
Leave uncertain names, package versions and saved data unchanged.

## Local function modules

For a local library of prefix functions, use `use export score.` and `use private bonus.` in the defining file. Select the public function with `use "math.eng" only score as points.` and call `points of 41`. Give each function a unique first word. See `examples/module_exports`. Keep ordinary `use` for legacy files and packages.

For `plain check FILE --strict`, guard optional references before reading through
them: `if the courier of sale is something, say the name of the courier of sale.`
Check again after a write through an alias. Ordinary checking keeps legacy behavior.

For package publication rehearsals, use the [explicit local owner registry](registry/README.md#self-service-publication-to-the-local-owner-registry). Do not put publisher credentials in source or locks. The ordinary publish command prepares index JSON without writing.

## Package command templates

Only in a locked package, use `use template "welcome someone" for "greet someone".` to offer an alternate phrase for an ordinary command defined there. Keep parameter names and order. Import the package directly in each file that uses the phrase. Do not modify the global lexicon.

For a trusted Linux console program, `plain profile FILE` gives partial, cooperative main-thread
CPU estimates on stderr. Use the hot lines as leads, not exact timings or inclusive stack costs.

For a trusted Linux app, use the private [local trace capture](LOCAL-TRACING.md) to relate timed
request, database and durable work spans. Do not add request values or authorization headers to the
trace, and do not treat trace context as authentication.

For deployment experiments with native shared PostgreSQL apps, use the private loopback
[scaling rehearsal](LOCAL-SCALEOUT.md), not public traffic. Readiness stops new admissions
to a draining replica; never retry a possibly committed write automatically.

## SQLite operations

To investigate authored SQL, run the built app or reference interpreter with
PLAIN_SLOW_QUERY_MS set to a whole-millisecond threshold. Slow-query events go to stderr
with elapsed time, authored file/line and outcome. Do not use connection URLs, SQL text,
parameters, database error messages or rows as tracing fields.

Use the documented [SQLite backup and restore](SQLITE-BACKUP.md) tool for trusted local
snapshots. Do not copy a live SQLite file directly or restore over the source. Verify a
separate copy, compare migration versions and restart a test app against that copy.

## Versioned app APIs

Use explicit paths such as `/api/v1/order` and `/api/v2/order` and expose different named values
for different wire formats. Declare `the app documents API version "v1".` (once per version)
for a version-specific document at `/api/v1/openapi.json`. Keep older paths and schemas intact
when changing a newer version. This does not change REST methods or account checks.

For explicit local SQLite relationships see
[relational dispatch](examples/web/relational-dispatch.eng). Use a child key,
a composite junction key and schema-level validation and delete-policy triggers.
Do not rely on a separate `PRAGMA foreign_keys=ON` to enforce later raw queries.

## Indexes on kept SQLite models

Use `the app declares an index for "orders" on "number".` for a lookup index, or
`the app declares a unique index for "orders" on "organization" and "number".`
to enforce a complete key. Name the kept list and stored field keys in quotes.
A unique declaration currently requires exactly one automatically kept database list.
Treat an invalid write as a database error; don't use a precheck as a substitute for uniqueness.
See [the orders app](examples/database_indexes/orders.eng) and SPEC 9.8.2.

For an explicit native loopback live text room, see WEBSOCKET-PREVIEW.md.
Do not describe it as a generic Plain callback, WSS, a public deployment
transport, or a replacement for ordinary SSE.

## How to work

1. Write the program.
2. Check it: `plain check program.eng --json`, or the `plain_check` tool of the MCP server
   (`plain mcp`). The answer is one JSON line:
   `{"ok": false, "file": "program.eng", "line": 3, "message": "...", "ambiguous": true}`.
   With several problems, `"errors"` lists every sentence that could not be read (types are checked
   once all sentences read, and the first type problem is given).
3. Fix the problems and check again. Messages say what is wrong in plain words and often how to
   write it instead (a name written almost like one the program has gets "Did you mean …?").
4. When it compiles, look at how each sentence was read: `plain explain program.eng`. Brackets show
   what goes with what: `say (price times 3) and then ((price times 0.15) rounded).` If a reading
   is not what you meant, change the sentence.
5. Run it: `plain run program.eng` (arguments after the file name), or build it once with
   `plain build program.eng -o program`.
6. `plain fmt program.eng` lays the program out the standard way (indentation from its real
   structure). It never changes words or meaning.

MCP server: `plain mcp` (stdio). Tools: `plain_check`, `plain_explain`, `plain_run`
(with input, arguments and a time limit) and `plain_guide` (this file). An editor can use
`plain lsp` (Language Server Protocol): problems appear as you type, and hovering over a
sentence shows how it was read.

## Sentences

- One sentence per line, ending with a period. A long sentence goes on the next line if the line
  ends with a comma or with `and`, `or`, `with`, `of`, `to`, `by`.
- Comments are lines that start with `Note:` or `#`.
- Case does not matter outside quotes. Indentation does not matter.
- `the`, `a`, `an` are dropped before reading, so they can't be names.
- Text goes in quotes: `"Hello, world"`. Inside quotes: `\"`, `\\`, `\n`, `\t`.

```plain
Note: the first program.
say "Hello, world".
set name to "Ana".
say "Hi" and then name and then "!".
```

`and then` glues parts with one space (none before `. , ! ? ; : )`).

## Values and names

```plain
set age to 18.
set price to 2.5.
set ready to age is 18.
set guests to "Ana", "Bob" and "Dana".
set empty guests to an empty list.
set unit price to 4.50 dollars.
add 1 to age.
add "Eve" to guests.
say the number of items in guests.
set code to a new id like "ORD-".
```

- Use `set (constant) limit to 10.` for a new single-word name at the top level. It can hold a whole number, decimal, yes/no or text. The compiler rejects later writes, including changes inside a function and reuse as a loop variable. Assigning its value to another name does not make that name constant. Lists, tables and objects cannot use this form. The word `constant` remains an ordinary name outside this marker.
- Use `set (copy) draft to original.` to give a new single-word name an independent, mutable copy. The source is evaluated once. All reachable lists, tables and objects are copied. Shared references stay shared within the copy, and cycles stay cycles. Functions, jobs, secrets and foreign handles are not copyable, even in nested fields or possible derived kinds. Ordinary assignment still shares references; neither graph is frozen.
- Use `set (snapshot) archive to original.` at the top level for an independent read-only copy of the same supported data. The original stays mutable. Read fields, list items and table entries directly, print them, or read their length. A direct top-level alias such as `set row to item 1 of archive.` is also read-only, even for further aliases and scalar fields. Do not reassign, mutate, capture, return, iterate over or pass a snapshot or alias to a function, or put it in a mutable container. Use `set (copy) draft to archive.` first for these operations; changes to the draft cannot affect the snapshot.
- Types are never written: they come from use. A name holds one type forever; `set age to "x"`
  after `set age to 18` is an error.
- Whole numbers and decimals are different types. A whole number becomes a decimal where a decimal
  is needed. `7 / 2` is 3; `7.0 / 2` is 3.5.
- `a new id` is text never given twice: 16 letters and digits that sort by when they were made
  (`a new id like "ORD-"` puts `ORD-` before them).
- Names may have several words (`unit price`). Command words (`output`, `show`, `double`, `keep`,
  `answer`, …) can be names: `set output to 5.` Then `double output.` doubles it, and a sentence
  that could mean both is an error. Words that hold sentences together (`is`, `of`, `to`, `and`,
  `then`, `joined`, …) can't be names; the compiler says so.
- A name can't start with `item`, `items`, `first`, `last`, `file`, `new`, `every`, `each`.

## Arithmetic and grouping

Word operators of different strength need brackets; symbols follow school rules.

```plain
say (1 plus 2) times 3.
say 1 + 2 * 3.
say 10 minus 3 minus 2.
say the square root of 16.
say 7 mod 3.
say 2 to the power of 10.
say 3.14159 with 2 decimals.
say 1234567 with thousands separators.
say 0.425 as a percent and then (1536 as bytes) and then (2100000 in compact form).
```

`of` takes the nearest value: `the factorial of n minus 1` is `(the factorial of n) minus 1`.
Write `the factorial of (n minus 1)` for the other reading. Endings like `rounded`,
`in uppercase`, `joined with ", "` apply to everything before them.

## Conditions and loops

```plain
set score to 72.
if score is more than 50, say "well done".
otherwise say "try again".

if score is at least 90
  say "excellent".
otherwise, if score is at least 50
  say "good".
otherwise
  say "keep going".
that's all.

for every n from 1 to 5, say n squared.
for every guest in ("Ana" and "Bob"), say "Welcome," and then guest.
set n to 27.
while n is more than 1
  if n mod 2 is 0, set n to n divided by 2.
  otherwise set n to (3 times n) plus 1.
that's all.
repeat 3 times: say "hi"
```

Comparisons: `is`, `is not`, `is more than`, `is less than`, `is at least`, `is at most` (also `is no greater than`),
`contains`, `starts with`, `is empty` (a text, list or table; also `are empty`, `is not empty`). Join conditions with `and`, `or`, `not` (`and` binds tighter).
A group (`if`, `while`, `for every`, `repeat`, `to …`) without a comma is closed by `that's all`.
`stop the loop` and `skip to the next one` work inside loops.

## Lists and tables

```plain
set scores to 72, 45, 90 and 38.
sort scores from highest to lowest.
say item 1 of scores.
say the sum of scores and then the average of scores.
set passed to every s in scores where s is at least 50.
set doubled to s times 2 for every s in scores.
say the largest of scores.

the price of "coffee" is 900.
set the price of "tea" to 600.
for every drink in the price, say drink and then the price of drink.
if the price of "juice" is unknown, say "no juice".
```

A list inside a condition or as a function's value goes in brackets: `the sum of (1, 2 and 3)`.
Lists start at item 1. A comma before the last `and` is fine (`"Ana", "Bob", and "Dana"`), and
`how many items are in guests` is `the number of items in guests`. `the count of x` is a table named
`count` (`add 1 to the count of word` counts words), so it doesn't count a list.

Use `say how many orders are overdue.` as a whole sentence when `orders` is a list and
`overdue` is a defined adjective. See `examples/count_orders.eng`.

For raw bytes use a standalone value: `set data to a byte buffer of size 3.`
Write `set byte 2 of data to 128.` and read `say byte 2 of data.` The positions
are 1-based, slices are inclusive, and invalid positions raise `buffer`.
See `examples/byte_buffer.eng`. This is not Unicode text or a list.

In an editor using `plain lsp`, field completion can fill the prefix in
`set the contact n of delivery to "new".` for a visible record, including a local in a command.
It changes only the field prefix, not the receiver or assigned value.

See [the compatibility matrix](COMPATIBILITY.md) for guarantees for source, CLI, libraries,
saved data, and migrations.

## Your own commands and functions

```plain
to greet someone, say "Hi," and then someone.
greet "Ana".

to find the area of a width and a height, give back the width times the height.
say the area of 3 and 4.

to find the factorial of a number
  if the number is at most 1, give back 1.
  give back the number times the factorial of (the number minus 1).
that's all.
say the factorial of 10.

a number is even if it mod 2 is 0.
say every n in (1, 2, 3 and 4) where n is even.
```

- The parameters are the words after `a`, `an`, `some`, and `someone`/`something`. The other words
  are the fixed part of the phrase; a call is the same phrase with values.
- `to find …` gives back a value with `give back`. A function whose body does not need a certain
  type is generic: each use gets its own copy.
- The first word of a definition must be your own word (`to show …` is not allowed: `show` prints), except a part
  of an app's screens: `to show a shard tile for a shard … that's all.`

## Patterns

```plain
set line to "Order 12 has 3 items, sent 2026-12-01.".
say every match of the pattern "[0-9]+" in line.
say line with every match of the pattern "[0-9]" replaced by "#".
if "2026-12-01" matches the pattern "\\d{4}-\\d{2}-\\d{2}", say "a date".
if line contains a match for the pattern "items?", say "has items".
```

`matches the pattern` needs the whole text; `contains a match for the pattern` needs a part. Patterns have
`. [a-z] [^…] \d \w \s ^ $ * + ? {m,n} ( ) (?: ) |` (lazy with `?` after a repeat). Inside quotes `\` is
written `\\`. A pattern written in the program is checked when compiling.

## Dates and times

```plain
set start to "2026-01-31".
say 1 month after start and then 10 days before start.
say the days between start and "2027-01-01".
set call to "2026-07-01T09:30:00Z".
say call in the time zone "Europe/Lisbon".
say call written in the format "Weekday, DD Month YYYY at hh:mm".
say "5.12.2026" read in the format "DD.MM.YYYY".
```

Dates and times are text in ISO 8601 (`"2026-12-01"`, `"2026-12-01T10:30:00"`, `"…Z"`, `"…+05:00"`); a time of day
written as `9:30` is the text `"09:30"`. Units:
`seconds` … `years`. `the current moment` is the time now in UTC.

## Kinds of things

```plain
an animal has a name and an age (number).
a dog is a kind of animal that has a breed.
a cat is a kind of animal.

to describe an animal, say the name of the animal and then "is an animal.".
to describe a dog, say the name of the dog and then "is a" and then the breed of the dog.

set pets to (a new dog with name "Rex" and breed "beagle") and (a new cat with name "Tom").
for every pet in pets, describe pet.
set rex to item 1 of pets.
if rex is a dog, say the breed of (rex as a dog).
```

Field types come from use; write them in brackets when a field is only read (from JSON, for
example): `number`, `decimal`, `text`, `yes/no`, a kind's name, `a list of …`, `a table of …`.
Versions of one command for different kinds run by the real kind of the thing.

## Nothing, and one of several kinds

```plain
a contact has a name, a phone (text or nothing) and an age (number or nothing).
set bob to a new contact with name "Bob" and age 41.
if the phone of bob is nothing, say "no phone".
say (the age of bob defaulting to 0) plus 1.

a circle has a radius (decimal).
a square has a side (decimal).
a shape is either a circle or a square.
to find the area of a circle, give back 3.14159 times the radius of the circle times the radius of the circle.
to find the area of a square, give back the side of the square times the side of the square.
say the area of (a new square with side 2.0).
```

Only a value whose type says `or nothing` (or a thing of a kind) can be nothing; use it through `defaulting to` or
check `is nothing` / `is something`. A command for a one-of kind needs a version for every choice, or it does not
compile. Kind names are single words. In the default 2026 edition, use a comparison for yes/no: `set ok to 1 is 1.`

## Functions as values

```plain
set doubler to a function that turns x into x times 2.
set adder to a function that takes x and y and gives back x plus y.
say doubler applied to 21.
say adder applied to 2 and 3.
say (a function that turns x into x plus 1) applied to 3.
```

The body runs to the end of the sentence or the closing bracket. Names from outside are copied
when the function is made.

## Errors

```plain
try to say 10 divided by 0, and if that fails, say "failed:" and then the error.

try the following.
  fail with "Card declined" as "payment".
if something goes wrong
  say the error kind and then ":" and then the error.
that's all.
```

`the error kind` is `math`, `list`, `table`, `file`, `network`, `json`, `number`, `money`,
`python`, `database`, … or your own kind from `fail with … as "…"`.

```plain
a card has a name and a stock (number).
set cards to (a new card with name "Moon" and stock 1) and (a new card with name "Sun" and stock 0).
set cart to "Tea" and "Milk".
to buy a card
  do the following as one change.
    add the name of the card to cart.
    if the stock of the card is 0, fail with "Sold out" as "stock".
    set the stock of the card to the stock of the card minus 1.
  that's all.
that's all.
try to buy item 2 of cards, and if that fails, say the error and then cart.
```

If anything in `do the following as one change` fails, every change it made is undone (lists and things in place)
and the error goes on.

## Money

```plain
set price to 1999 euros.
set tax to (price * 0.15) rounded.
say price + tax.
say (19.99 dollars / 3) rounded down.
```

Money is exact. Anything that could give part of a cent must be `rounded`, `rounded up` or
`rounded down` before it is kept, printed or compared; the compiler enforces it. Different
currencies never mix.

## Exact numbers

```plain
if 0.1 exactly + 0.2 exactly is 0.3 exactly, say "exact".
set discount to 1999 * 0.1 exactly.
say discount and then discount rounded.
say 1 exactly / 3.
```

Decimal numbers are fast but binary: `0.1 + 0.2` is not `0.3`. Write `exactly` after a written number
(or text) to make an exact number; it stays exact through `+ - * /`, prints in full (`199.9`) or as a
fraction (`1/3`), and never mixes with decimal numbers. Use money for amounts of money.

## Work at the same time

```plain
to find the steps of a start
  set n to start.
  set count to 0.
  while n is more than 1
    if n mod 2 is 0, set n to n divided by 2.
    otherwise set n to (3 times n) plus 1.
    add 1 to count.
  that's all.
  give back count.
that's all.
set starts to 27, 97 and 871.
say the steps of s for every s in starts, at the same time.
```

Each item is worked out in its own thread; results keep their order. The compiler checks the work
changes nothing outside itself (no printing, no changing shared names), so the result is always
the same as one at a time.

## Work in the background

```plain
set numbers to 1, 2 and 3.
set job to the sum of numbers, in the background.
add 10 to numbers.
say "the program goes on".
say the result of job.
```

`X, in the background` starts working out `X` in its own thread and gives background work at once;
`the result of job` waits and gives the value (`wait for job` only waits). What the work uses from
outside is copied when it starts, so the example says `6`. Like work at the same time, it may only
work out values, and functions it calls may not read shared names: pass in what it needs.

Use `cancel pending job.` only for work that might still be queued. Catch `cancelled` at the wait,
not the cancellation. Running or finished work keeps its result, including errors. Repeating the
request is safe. The eager interpreter has no queue. Keep cancellation outside rollback blocks.

The separate [nested timer cancellation preview](NESTED-CANCEL-PREVIEW.md) is opt-in and native-only. Select propagation explicitly only for the supported private timer child; do not assume ordinary background work can interrupt a running call.

The opt-in [task deadline preview](TASK-DEADLINE-PREVIEW.md) charges queue time and both literal waits against one deadline. It reports timeout distinctly from cancelled and does not interrupt arbitrary blocking code.

The [native background HTTP preview](HTTP-GET-PREVIEW.md) applies only to eligible loopback GET tasks. Foreground fetches and ordinary builds keep their existing behavior.

An opted-in [SQLite kept pair](ATOMIC-KEPT-PREVIEW.md) uses the same explicit change block for two directly referenced kept tables in one file. Keep raw SQL and other irreversible operations outside it.

## Files, JSON, the network

```plain
write "first line" to the file "out.txt".
add "next line" to the file "out.txt".
for every line in the lines of the file "out.txt", say line.
delete the file "out.txt".

a book has a title and a year (number).
set dune to a new book with title "Dune" and year 1965.
set data to dune as json.
set copy to data as a book.
say the title of copy.
```

Write `an order has an address (required text).` to require an explicit address in every `a new order` constructor, including constructors of derived kinds. Only omitted ordinary fields get defaults. This checks presence, not non-nullness; JSON decoding is unchanged.

`fetch "https://…" into page.` reads a page; `send x to "https://…"` posts JSON.
Either can end with `, waiting at most 5 seconds, trying 3 times`.
Send a credential with `, with the header "Authorization" set to the setting "API_KEY"`. Set the variable in
the process environment before running the program. The compiler allows a setting directly in a header,
an equality comparison or a webhook signature check.
Send a notification by email with `send an email to recipient with the subject "Update" saying "It's ready".`
Set `SMTP_URL` and `SMTP_FROM` in the process environment. During development with no `SMTP_URL`, the
message goes to the local `.plain-outbox` folder.

JSON of an unknown shape is read by paths, without declaring a kind (items count from 1):

```plain
set reply to "{\"city\": \"Lisbon\", \"days\": [{\"max\": 4}, {\"max\": -2}]}".
say the text at the path "city" in reply.
say the number at the path "days.2.max" in reply.
for every day in the items at the path "days" in reply, say the number at the path "max" in day.
if the shape at the path "alerts" in reply is "missing", say "no alerts".
```

Also `the decimal / yes or no / json / keys / texts / numbers / decimals at the path …`.

## Other files and packages

`use "helpers.eng".` brings in another file next to this one. `use "https://example.com/lib/geometry.eng".`
brings in a file by its address: run `plain get program.eng` once to download it (and what it uses)
into `plain-packages/` and record its hash in `plain.lock`. Compiling never uses the network and
refuses a downloaded file whose hash is not the one in `plain.lock`. Named packages come from a registry:
`use the package "geometry" version "1.2".` (`plain search WORD` finds them; `plain get` locks the version).
Starter packages: `stats` (median, mode, variance), `geometry`, `validate` (`if x is an email`), `csv`, `calendar`,
`parts` (ready parts for app screens).

## Apps: describe the product

A program with an `on the "…" screen` part is an app. Write it the way the product would be described: what it is
called, how it looks, its screens, what is on them and what a tap does.

```plain
the app is called "Fit".
the app uses a dark theme with the accent color neon green.
the navigation bar has "Today" and "Add".

a workout has a name and calories (number).

when someone opens the app
  set their goal to 2000.
that's all.

on the "Today" screen
  show a heading "Today".
  set burned to the sum of (the calories of w for every w in their workouts).
  show a progress ring of burned out of their goal with the label "kcal burned".
  for every workout in their workouts, show a card with the name of workout and the calories of workout.
that's all.

on the "Add" screen
  show a text box "Workout" as their entry.
  show a number box "Calories" as their burn.
  show a button "Save".
that's all.

when someone taps "Save"
  if their entry is "", show a popup "Name the workout.".
  otherwise
    add a new workout with name their entry and calories their burn to their workouts.
    set their entry to "".
    go to the "Today" screen.
  that's all.
that's all.
```

- Settings: `the app is called "…"`, `the app uses a dark theme` / `a light theme` (`with the accent color blue`, or a
  color like `"#22c55e"`), `the app uses the style "look.css"` (your own CSS), `the navigation bar has "A" and "B"`.
  Looks: `the app uses glass cards` (`outlined`, `flat`), `a compact layout` (`spacious`), `sharp corners`,
  `the font "Inter"` (`a serif font`, `monospace`, `rounded`), `the accent color violet` (26 named colors).
- App text can opt into a served en/ru catalog with the stylesheet properties `--plain-catalog`,
  `--plain-message` and `--plain-format`. See the localized orders example and the specification.
- To separate a button label from the tap name, write `show a button "Save Workout" sending "save".`
- Parts of a screen: `show a heading …`, `show a title …`, `say …` (plain text), `show a card with A, B and C`,
  `show a table of their shards with the columns name, zone and iops as "IOPS"` (sorts by a column, searches),
  `show the state of shard as a badge` (also a card's line or a table's column `state as a badge`; colors from
  `a badge saying "Healthy" is green, "Degraded" is red.`),
  `show a bar chart "IOPS by zone" of the iops of s by the zone of s for every s in their shards` (also `line chart`,
  `pie chart`; the same labels are added up, so `a pie chart of 1 by the state of s …` counts),
  `show a progress ring of X out of Y with the label "…"`, `show a stat "Name" with X`,
  `show a picture "x.png" described as "What it shows"` (or `as decoration`),
  `show a link "Help" to "/help"`, `show a text box "Label" as their name` (also `number box`, `decimal box`),
  `show a choice "Label" of "A", "B" and "C" as their pick`, `show a button "Save"`.
- Boxes check themselves: `show a text box "Code" as their code, required, like "SHD-[0-9]{2}", or say "Like SHD-12.".`
  (also `from 1 to 100` for numbers, `from 3 to 40 letters` for text). A tap checks only the boxes it uses, in the
  browser and again in the program; a wrong box keeps what was typed and shows its message under it.
- `show a file box "Photo" as their photo, at most 5 MB, of the kinds "png" and "jpg".` keeps an optional
  upload for the current visitor. Read its name, size, kind and address. Use
  `show a picture the address of their photo described as "Uploaded photo".` after checking `their photo is something`.
- Tabs: `in the "List" tab … that's all.` written one after another; `in a section "Advanced" that opens and closes …
  that's all.`; `in a dialog "New shard" … that's all.` (a button that opens it). `ask "Delete every shard?" first.`
  at the start of a tap asks before the tap is sent.
- Empty states: `when their shards are empty, say "No shards yet".` (or a group with a title, its icon and a button)
  shows those parts centered in a dashed frame while the list is empty.
- Icons: a heading, title, card, stat, link or button ends with `with the icon "shield"`; a screen in the navigation
  bar too: `the navigation bar has "Home" with the icon "home" and "Add" with the icon "plus".` The 72 names are in
  `SPEC.md`; a wrong one gets "Did you mean …?".
- `when someone taps "Save"`: the boxes of that screen are already in their names. `show a popup "…"` shows a
  message once; `go to the "X" screen` picks the next screen (without it the same screen shows again).
- Accessible by default: the compiler makes the accent's shades readable (4.5 : 1) for links and buttons, and each
  badge's text; a picture needs `described as "…"` or `as decoration`; parts need words, and a link's words say
  where it goes (not "here"). A screen without a heading gets one for screen readers.
- Screens change without loading the page again (a short fade, a loading bar, Back works); nothing to write for it.
  They are live too: when another visitor's tap or work on a schedule changes what the app keeps for everyone, open
  screens come again by themselves (not while someone is typing there).
- `their …` belongs to each visitor. `when someone opens the app` runs once for each visitor.
- `their time zone` is the browser's IANA time zone, with UTC as the default.
  Use `"2026-07-01T12:00:00Z" in their time zone` to show a date in the visitor's local time.
- `the app keeps shards.` is one list every visitor shares (`the shards`), empty at first; sentences outside screens
  and taps run once at the start and can fill it. `their shards` then is an error.
- `the app keeps shards in the database "ops.db".` keeps them in SQLite by themselves (a row for each `shard`, a column
  for each field; no SQL): only changed rows are written, and a new field becomes a new column.
- `the app answers "/api/shards" with the shards as json.` adds a GET endpoint. Use `their shards` for data
  belonging to the visitor with the current cookie. The app lists its endpoints at `/api` and serves their
  OpenAPI schema at `/openapi.json`. See [examples/apps/api.eng](examples/apps/api.eng).
- `the app has accounts with the roles "admin" and "member".` adds the "Sign in" and "Sign up" screens (the first
  account is an admin), `their email`, `their role` and `the accounts`. `only someone signed in can open the "Notes"
  screen.`, `only someone whose role is "admin" can open the "Admin" screen.` and `… can tap "Clear".` guard screens
  and buttons (a guarded button is shown only to those who may tap it). `show a password box "Password" as their
  password` hides what is typed. Built-in sign-ins log their result and temporarily lock an account after
  five attempts in five minutes.
- Layout: a phone gets one column and a bar at the bottom; a computer gets a sidebar (with the app's name) and a wider
  page (`the app uses the full width.` to fill it). Arrange parts with `side by side … that's all.` (a row of tiles)
  and `in two columns … that's all.` (`three`, `four`); a group on one line takes a comma.
- `for every shard in their shards where the state of shard is "Healthy", show a card with …` shows only some.
- One thing at its own address: `on the "Shard" screen for a shard in their shards by its code … that's all.` is
  `/shard/SHD-12`; open it with `show a card with the name of shard, opening the "Shard" screen for shard.`, a table's
  `…, opening the "Shard" screen.`, `show a link "Open" to the "Shard" screen for shard` or `go to the "Shard" screen for
  shard`. On it `show a text box "Name" as the name of the shard` changes the shard when a button is tapped (checked
  first); `remove the shard from their shards.` in a tap deletes it. A missing one is a 404 page.
- Parts of your own: `to show a shard tile for a shard` with parts in it (boxes and buttons too), then on any screen
  `show a shard tile for shard.` Ready ones: `use the package "parts".` (`show a page top with …`,
  `show a number summary of …`, `show a fact list of … and …`, `show a step list of …`, `show a tally of …`).
- Parts are shown only in a screen or in a part of your own; a popup and `go to` only in a tap. Every button needs
  a tap rule and every tap rule a button: the compiler checks.
- Pictures, CSS and fonts: `serve the files in the folder "public".` Keep things between runs:
  `remember everything in "app.json".`
- Work on a schedule, in an app or a site: `every 5 minutes, add 1 to checks.`, `every day at 03:00 … that's all.`,
  `at 9:30 every day, …`, `every monday at 09:00, …` (UTC). It has no visitor, so no `their …` or `reply` in it; it
  changes what the app keeps for everyone, runs alone, and a run that fails is reported and the next one comes.
- Run it with `plain run app.eng` and open `http://localhost:8080`. `plain explain` shows the pages and forms each
  screen became. Examples: `examples/apps/fitness.eng`, `examples/apps/tip.eng`, `examples/apps/stratus.eng`,
  `examples/apps/team.eng` (accounts and roles).

## Sites and databases

```plain
when someone opens "/"
  reply "<h1>Notes</h1>".
that's all.

when someone posts to "/add"
  run the query "insert into notes (text) values (?)" on "notes.db" with the form field "text".
  go to "/".
that's all.
```

A site serves files from a folder with `serve the files in the folder "public".` (pictures, CSS, scripts,
fonts), for any address no rule answers. Rules run at the same time with nothing written for it: a rule that changes
what visitors share runs alone, so no rule sees another's half-done change.

Pages: `reply a page titled "Notes" with a heading saying "Notes" and then a list showing notes and then
(a form sending to "/add" with a text field named "text" and then a button saying "Add").` Every text is
escaped; what follows `with` runs to the end of the sentence or bracket. Sites are installable on phones.

Generated forms include a visitor token. In hand-written HTML, put `the form token` into a hidden field
named `_csrf`. For built-in HTTPS, write
`the app uses HTTPS with the certificate "cert.pem" and the key "key.pem".`
(or `the site uses HTTPS …`). Set `PLAIN_PUBLIC_ORIGIN` to the public HTTPS origin for redirects.

Sites serve `/health` and protected `/metrics`. Set `PLAIN_LOG_FORMAT=json` for structured request
logs and `PLAIN_LOG_LEVEL` to filter them. SIGTERM or SIGINT drains active requests before exiting.
Use `plain deploy app.eng user@host` to build a site and install it as a Linux systemd service over SSH.

For a function or library without screens, write `test "Square": expect the square of 3 to be 9.`
or `test "Zero": expect 1 divided by 0 to raise "Division by zero.".` Run `plain test FILE`.
Each case starts in a fresh process and directory. Use test data, not real services.
From the project root, run `plain test` to find tests in its nested directories.

Set `PLAIN_TEST_WORKERS` to 1–64 to run independent screenless cases concurrently.
Reports stay in source order; app tests stay serial.

To seed every case before setup, use `plain test suite.eng --fixtures '[["state.txt","fresh"]]'`.
Each case gets new copies in its temporary directory, even after a failed assertion.
The JSON array holds up to 16 [filename, text] pairs (32768 UTF-8 bytes total).
Use 1–60 ASCII letters, digits, underscores or hyphens followed by `.txt`.
No paths, reserved device names, case-insensitive duplicates or NULs.
Use synthetic data only, up to 4096 UTF-8 bytes per file.

Run app scenarios with `plain test app.eng`. For example,
`test "The empty entry is refused": tap "Save" with their entry "" and expect the popup "Write an entry.".`
For a multiline test, use `open the "Home" screen`, `fill their entry with "milk"`, `tap "Save"`,
`expect the screen to show "milk"` and `expect their entry to be "milk"`, then `that's all.`

Use `plain debug file.eng` to step through a native program. The debugger understands `break N`, `step`,
`next`, `continue`, `show NAME`, `names`, `where`, `explain` and `quit`.

Accounts: keep `password hashed as a password` (PBKDF2-SHA256, random salt), check with
`if the form field "password" matches the password hash stored, set their user to name.`
(see `examples/web/accounts.eng`). Never store or print the password itself.

Values reach SQL only through `?` and `with …`. `rows as a list of notes` reads the result into
your kind. `x as html` escapes text; `the file "page.html" filled with values` fills `{{name}}`.

Read a webhook with `the body of the request` and `the header "X-Request-Id"`. A signed rule starts with
`when someone posts to "/hooks" verifying the signature in "X-Signature" with the setting "WEBHOOK_KEY"`. The rule checks
the HMAC-SHA256 of the request bytes before running. `reply with status 202.` sets its response status.

## C and Python

```plain
set cube root to the C function "cbrt" from "m" taking a decimal and giving back a decimal.
say cube root applied to 27.0.
set median to the Python function "statistics.median" taking a list of decimals and giving back a decimal.
say median applied to (3.0, 1.0 and 7.0).
```

C takes and gives back numbers, decimals, text and yes/no. Python values travel as JSON; the
answer is checked against the declared type.

## Common mistakes

| You wrote | The problem | Write instead |
|---|---|---|
| `say 1 plus 2 times 3.` | two readings | `say 1 plus (2 times 3).` |
| `set then to 5.` | `then` holds sentences together | another name: `set later to 5.` |
| `set a to 5.` | `a` is dropped before reading | a real word: `set amount to 5.` |
| `say the sum of 1, 2 and 3.` | the list is read as several values | `say the sum of (1, 2 and 3).` |
| `set p to 10 dollars * 0.15.` | money must be rounded | `set p to (10 dollars * 0.15) rounded.` |
| `say f applied to x plus 1.` | compiles, but means `(f applied to x) plus 1` | `say f applied to (x plus 1).` |
| `set n to 3 times n plus 1.` | two readings | `set n to (3 times n) plus 1.` |
| `add a new order with code "A-" and then n, size 2 to orders.` | `and then` joins the whole new order | `… with code ("A-" and then n), size 2 to orders.` |
| `say the count of orders.` | `the count of x` is a table named count | `say the number of items in orders.` |
| `for every x in xs at the same time, say x.` | parallel work can't print | compute the values in parallel, then print |

The full reference is `SPEC.md`; every synonym is in `lexicon.json`.

On Linux with system Clang, `PLAIN_OBJECT_CACHE` opts native CLI builds into a private
application object cache. Only use an explicitly trusted absolute directory with mode
0700 outside the project. Keep normal builds uncached unless opted in. Never cache or
reuse the final executable. The cache is distinct from compiler runtime objects.

For bounded binary copies use `copy file "source" to new file "target" in blocks of 65536 bytes.` Add `up to 10 bytes` before the period for a prefix. Use fresh paths in trusted local directories supporting hard links. See SPEC §5.8.

For the opt-in native typed Int channel unit and its restrictions, see [CHANNEL-PREVIEW.md](CHANNEL-PREVIEW.md). Keep ordinary 2026 jobs unchanged.

For real bounded-worker task snapshots and source-qualified breakpoints, use the [native parallel debugger preview](PARALLEL-DEBUG-PREVIEW.md); sequential debugging remains the default.

Incremental compile preview (`check|build FILE --incremental`):
keep default frontend behavior and ordinary LLVM IR unchanged. Preserve
the closed zero-argument literal/forwarding checker gate; do not substitute
cached solved signatures into contextual inference. The acceptance scripts in
`bench/partition_build_check/` compare both frontends and count checked bodies
and compiled objects rather than timing. This opt-in cannot be combined with
the scalar, nested-cancel, channel, task-deadline, HTTP or parallel-debug previews.

For the opt-in [Linux mixed fixture preview](docs/mixed-fixture-preview.md), keep each case's port, file, SQLite state, and environment separate. Keep reports in source order and do not change ordinary fixture runs.

To check an authored JSON POST before it can write data, declare the path, query and body kinds:
`the app checks "/api/orders/{warehouse}" with path "warehouse" query "delivery" and body "order".`
Match it with `when someone posts to "/api/orders/{warehouse}"`. Give fields explicit number,
text or yes/no types. Read path/query with validated form fields and convert the original body to its
kind inside the handler. Clients send application/json, the visitor cookie and X-Plain-CSRF.
A bad field returns 400 and never runs the handler; /openapi.json publishes the request types.

For a session-scoped untyped JSON object, write the app serves "/api/order" as a resource.
Outside the app, clients must keep the visitor cookie and send X-Plain-CSRF on writes. Add
for "operator" only for a declared account role. Do not treat this declaration as a public
collection, a stored database table, typed request binding, or nested merge patch.

For the [local durable queue preview](DURABLE-QUEUE-PREVIEW.md), keep compiled handlers proposal-only; the fenced queue transaction records the unique invoice receipt.

For old app databases, use migration-preview FILE before exercising the
managed write path. Do not edit the reserved migration journal; failed
writes roll back both their added columns and version receipts.

For a managed column rename, update the app field declaration, preview the
explicit rename, then apply while app writers are stopped. Do not emulate
a rename by adding a field or editing recorded migration receipts.

For PostgreSQL queries and app collections, use a PostgreSQL URI and numbered SQL
parameters bound by `with`. Keep credentials in libpq configuration, not Plain
source. PostgreSQL collections use ordered JSONB rows. See [POSTGRESQL.md](POSTGRESQL.md).

### Offline notes

Use [the local offline-notes example](examples/apps/offline/README.md) only for an expressly
permitted nonsensitive collection. Keep account responses out of service-worker caches; preserve
the operation ID on retry and ask the user to resolve a revision conflict.

### Owner-bound records

To opt in, declare accounts, a shared in-memory list and a rule such as
`the app serves "/api/orders" as owned "orders" keyed by "code" owned by "courier" editing "status" for "courier".`
Seed flat text records with unique ASCII keys and owner emails at startup, then link to
`/owned/orders`. Leave the protected list out of custom handlers, aliases and APIs.
For workspace ownership, follow the Workspace-scoped owned records section of SPEC and the
runnable `examples/workspaces/dispatch.eng`. Require the user's tenant/account invitation proof,
not their self-registered email alone. Close an old EventSource before switching workspaces,
ignore its late callbacks, and use the new server-issued epoch for SSE and PATCH.
For two same-host instances of this example, use a trusted absolute `PLAIN_WORKSPACE_DATABASE`
and a unique `PLAIN_WORKSPACE_NAMESPACE`. Optional local `PLAIN_WORKSPACE_REDIS` never decides
authorization or replaces SQLite revision checks. Do not combine this mode with the shared
PostgreSQL preview, use Redis as the database, or use a namespace from a requester.
The generated card and JSON PATCH edit only the named text field and require CSRF.

### Local Redis

On Linux use `read from redis (endpoint, key, timeout) into memo.`,
`write to redis (endpoint, key, text, ttl, timeout).` and `delete from redis (endpoint, key, timeout).`
Timeout and TTL are whole milliseconds. Read returns text or nothing; use `defaulting to`.
An optional final password can come from the environment. Use an absolute socket path or
`127.0.0.1:PORT`. Errors have kind `redis`; a timeout does not prove that a write was not applied.

For native OIDC preview work, see [the loopback provider test and
deployment settings](docs/oidc-preview.md). Keep provider identities separate
from password accounts and never expose provider credentials in fixtures,
logs, or authored Plain.

For multiple equivalent native Linux instances, use one dedicated PostgreSQL database and the
same literal URI for the kept lists and the memory sentence.
See [the shared app preview](SHARED-POSTGRESQL-APP.md). Do not use it as an arbitrary SQL or external-effect transaction.

For bounded existing-table views use an authored database page (DATABASE-PAGES.md).
Carry the last sort value and unique _id together.
### Account email links

On HTTPS opt in using `the app has accounts with email links.` and configure the trusted
`PLAIN_PUBLIC_ORIGIN`, `SMTP_URL` and `SMTP_FROM`. Use the generated Email links screen.
Confirmation links last 24 hours, reset links 15 minutes, and opening a link only stages it.
The confirmation form chooses the initial password, never the signup requester. This opt-in uses only in-memory accounts; do not mix it with persistence, OIDC, owned/workspace records, or WebSocket rooms.
The CSRF-protected confirmation/password tap consumes the purpose-bound link. Never log bearer
tokens or attach a real mailbox during tests. Keep ordinary accounts unchanged unless opting in.

For native file boxes, the [S3-compatible upload adapter](S3-UPLOAD-PREVIEW.md) preserves the visitor-private URL and existing checks. Local uploads stay the default.

For columns that wrap to their available space instead of the viewport, use
[Courses](examples/apps/courses/courses.eng) and its linked stylesheet. Set
`--plain-tracks`, `--plain-align` and `--plain-gap` on the target grid.
Write filters before results so keyboard and reading order survive resizing.

For the [keyed choice preview](KEYED-COURIER-PREVIEW.md), keep the stable instance key separate from permission checks; verify two instances and keyboard focus in a real browser.

Opt in through an authored stylesheet with `:root { --plain-badge-motion: 1; }` (no new Plain syntax).
A same-screen response that only changes status badges keeps the surrounding DOM and focus.
Do not add unrelated popups or structural changes if a tap is meant to update just its badge.
Reduced-motion users get the final badge without its fade. For presence transitions, use one
optional flat badge directly in the screen form, without simultaneously changing other content.
Interactive or general structural replacements keep the ordinary screen path.

For a sortable record list use `show a roster of their shards with the columns name and zone, opening the "Shard" screen.` See [windowed tables and rosters](WINDOW-TABLES.md); arbitrary card loops are unchanged.

For reorderable cards, use the documented one-board stylesheet contract and an authored
CSRF-protected move rule. Check revision, source key, bounds and authority; keep persistence
in application state. See `examples/apps/reorder/board.eng`.

For [optimistic keyed choices](OPTIMISTIC-PICKER.md), keep one pending save per instance; reconcile real server responses without replacing an adjacent draft or moving focus.
For a local route use show a routemap with comma-separated groups of
label, latitude, longitude, and opening an authored record screen.
Keep the ordered stop links visible: they are the keyboard-accessible
alternative when the schematic cannot be drawn.

Use the [local component adapter contract](examples/apps/calendar/README.md)
to enhance a keyed picker. Only load reviewed local code. Keep server checks,
the native picker fallback, and test disposal on real browser navigation.

For shared screens, use [live fragments](LIVE-FRAGMENTS.md) for small display-only updates. Keep search, forms and interactive components outside live fragments, and give each fragment a stable name unique on its generated screen.

For whole-number sets, FIFO queues, LIFO stacks and min-heaps, use the
[collections package](registry/README.md#collections-100). Do not write to its
backing list directly.

Use `binary integer 2 at 1 from packet "big"` to read a signed binary
field. Replace a buffer using `set packet to binary integer 2 at 1 in packet "big" with 258.`
Use `binary decimal` for 4- or 8-byte IEEE 754 fields. Positions start at
one; checked bounds failures have error kind `buffer`.

For [archive work](ARCHIVES.md), use the reserved worker rather than unbounded extraction. Keep the authored destination new, the output limit explicit, and both native and reference tests.

For XML, YAML or TOML, use the optional [structural format library](standard-formats/README.md) with the existing Python ABI. Treat the document as data, provide a safe diagnostic filename and keep structure separate from output formatting.


For bounded image files, see the optional Pillow-backed functions and strict upload
validation in the specification and `examples/optional/images/image-processing.eng`. Do not pass
visitor-supplied filesystem paths to the Python image functions.

For offline PDF tables, use the [local PDF adapter](extras/pdf/README.md).
Supply a trusted TrueType font with glyphs for all text. Verify pagination,
embedded Unicode fonts and copied text with an independent PDF reader.

For Excel data use the optional [XLSX bridge](stdlib/EXCEL.md) with explicit
cell kinds. Treat identifiers like 0012 and formula-looking text as text.
Represent a blank by omitting the cell, not by writing zero.

For extended directory and file operations, use the optional
[filesystem library](filesystem-tools/README.md) in a dedicated caller-owned
working directory. Its replacement guarantee covers stable caller-controlled
slots and pre-publication failures; ordinary writes are not atomic replacements.

For [typed loopback sockets](LOOPBACK-SOCKETS.md), keep addresses local, distinguish
byte buffers from text, use one bounded deadline per operation, and verify explicit
close and port reuse.

Use the [typed C packet ABI](examples/c_packet/README.md) for a trusted C
library that consumes a tag/scale header and a length-aware buffer. Declare
the matching release symbol; writers must not keep or mutate borrowed input.

For trusted Linux Python integrations, see [worker reuse and typed list batches](PYTHON-WORKER.md).
Do not enable reuse for functions requiring per-call state reset or across separate trust domains.

Build the [static registry catalog](registry/README.md#static-catalog) from
the checked package index. Give each starter package an authored example
and run the exact version-page snippet through the loopback install check.

To test verified registry ownership, use `tools/registry_owners.py` with a disposable loopback database.
An invited verified publisher must accept before publishing, and revocation blocks subsequent releases.
Reserve and assign existing names through the local operator instead of claiming them.

Package versions are solved across the reachable import graph before installing.
Test compatible prefixes, both conflict chains, rejected candidates and unchanged
lock and cache on failure with a loopback registry; compare both CLI lock files.

For [organization-private packages](registry/README.md#organization-private-packages-local-registry),
use the exact registry scope and an independently issued read-only credential. Never put credentials in
URLs, source, lockfiles or logs. Keep private packages' lockfiles and cached source private.

Before treating an additive package version as compatible, use the
[local callable compatibility report](registry/PACKAGE-COMPAT.md) with
known clients. Only opt into running examples when their code is trusted.

## Versioned library documentation

Use `plain docs PACKAGE X.Y.Z` for pinned named packages with explicit prefix function or
ordinary command exports. Document one caller sentence per `Example:` comment. Keep internal
helpers unlisted and preserve the emitted lock with distributed examples.

Use `plain audit FILE --advisories LOCAL.json` to check locked named dependencies
against a trusted local advisory snapshot before explicitly choosing an update.
An incomplete audit is not a clean result.

### Navigate to a definition

Use `plain lsp` and a client's Go to Definition on a checked name, named field
or command reference. Follow the resolved source link, not a text search for
the same words in another module. Save imports before navigating. See the
[editor reproduction](editors/vscode/README.md#go-to-definition).

Use Plain LSP [Find All References](editors/vscode/README.md#find-all-references)
for checked usage locations in one project, not a text search of comments or
quoted values. Deleted files are never indexed.

For an unresolved exported call in an editor, [automatic import](editors/vscode/AUTO-IMPORTS.md)
offers verified source choices. Choose one explicitly; do not replace a user's existing import
or install a package automatically.

Use [LSP Rename Symbol](editors/vscode/README.md#rename-a-project-local-function)
for a checked project-local prefix function. A rejected rename does not edit
files; do not replace lexical lookalikes globally.

For local source reload, use the [development supervisor](examples/dev_reload/README.md)
with a read-only readiness path and compatible remembered state. Verify with
a signed-in browser, a source change, and a deliberately failed candidate.

The stdio DAP reuses the reference sentence debugger in a subprocess.
For debugger changes reproduce imported source stops, locals and caller
frames with the DAP wire test; do not widen it to attach, evaluate or network
transports. The editor's launch UI is a separate integration.

For long-running WASI calculations, use the checked `PLAIN_WASI_MEMORY=regions`
subset only for closed, whole-number scratch work. Do not treat it as general
GC or as authority to use host files. See [WASI memory and host
capabilities](WASI-MEMORY.md) for the exact supported subset and host setup.

For proposals that change syntax or meaning, see the [RFC process](rfcs/README.md).
Selecting the 2027 preview does not change the default edition.

Use the compiler from each [documentation snapshot](site/VERSIONED-DOCS.md) to check its examples.
Mark a missing example as unavailable instead of copying one from another version.
