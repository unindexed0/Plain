# Plain: a programming language for the age of AI, written in English

Files end in `.eng`; the compiler is `plain` (in Rust) with the reference `engc.py` (in Python).
Vocabulary edition: 2026.

## Part 1. The language as a person sees it

This is all someone writing programs needs to know. The other parts describe the inside of the
compiler, which users never see. The full reference is [SPEC.md](SPEC.md); the guide for AI agents is
[AGENTS.md](AGENTS.md).

```text
say hello five times.

set age to 18.
the user's score is 100.
add 5 to the user's score.
say "your score is" and then the user's score.

if the user's score is more than 50, say "well done".
otherwise say "try again".

do the following three times.
  say "still here".
  add one to the counter.
that's all.

keep doubling the number until it is bigger than 100.
say "yay" twice, but only if the user is happy.
```

The rules:

- One sentence does one thing. A sentence ends with a period or a line break.
- Letter case does not matter: `Say`, `say` and `SAY` mean the same.
- A group of actions starts with words like `do the following …` and ends with `that's all` or
  `done`. Indentation is for the eye; the compiler ignores it (`plain fmt` lays it out).
- Text of several words goes in quotes, like speech. A single word can go without quotes: if there is
  no name like it, it is just text (`say hello` prints `hello`).
- Numbers can be digits or words: `five`, `twenty-one`, `one hundred and five`, `twice`.
- Types are never written. A name gets its value from the first `set …`, `… is …` or `add … to …`
  (a counter starts at zero). A name holds one type of value: if `age` was a number, it can't become
  text, and the compiler says so.
- `it` means the last name that was set.
- The compiler drops `a`, `an` and `the`, so a name can't be `a`.
- Arithmetic can be written in words (`plus`, `minus`, `times`, `divided by`) or symbols (`+ - * /`).
  Symbols follow the rules from school; words are read like speech (more in part 4).

The compiler writes its errors in plain English:

```text
I don't know the word "prnit". Did you mean "print"?

This sentence can mean 2 different things:
  1) say 1 plus (2 times 3)
  2) say (1 plus 2) times 3
Please add brackets or rewrite it so that only one reading is possible.

"age" holds a whole number, so it can't become text.
```

### Where the project stands

Free English does not work as a programming language, because its ambiguity can't be removed. A
controlled natural language does: a closed vocabulary, fixed patterns of phrases, and written rules
for what every word attaches to. The most successful example of this is Inform 7, which has compiled
English prose into playable games since 2006. Close relatives: Attempto Controlled English,
AppleScript, HyperTalk, COBOL.

Plain takes their idea but differs in one point. An ambiguous sentence is never run on a guess: the
compiler finds every reading and, if there is more than one, stops and shows them. The feeling of
"writing as I speak" comes from a wide map of synonyms and free word order; determinism is kept
because every accepted sentence has exactly one meaning.

Why this is a language for AI. More and more code is written by models, while people answer for it
by reading it. In Plain the text of a program is its description, so checking it is reading it. A
model needs not "natural language in general" but a language where each sentence means one thing and
where the compiler says at once what is wrong: an ambiguity is an error that lists the readings,
`plain explain` shows how each sentence was read, `check --json` and the MCP server give this straight
to an agent, and `AGENTS.md` teaches a model the language (its examples are tests). Words are frozen
by edition, so a program a model writes today means the same thing years from now.

---

## Part 1.5. What the language can do

Kinds of things with fields and kinds of kinds, versions of commands by the real kind, generic
functions, functions as values, your own adjectives, command words as names, work at the same time
and in the background (both checked to be safe), exact money that must be rounded explicitly, exact
numbers, errors with kinds, files, JSON straight into your kinds, HTTP, sites with forms, pages built
from sentences, accounts with password hashes and SQLite, calling C and Python, modules, packages by
address and a registry with versions and a lock file, builds for WebAssembly and Windows, and tools:
`explain`, `fmt`, `check --json`, a debugger, a language server, an MCP server and a VS Code extension.

---

## Part 2. Grammar and the map of synonyms (inside the compiler)

### 2.1 Stages of the front end

```
text
 → sentences (period, colon, line break; quotes are never cut)
 → tokens (words, numbers, text in quotes, symbols)
 → normalization
 → the vocabulary: synonyms become canonical keywords
 → a parser that returns EVERY parse
 → the check that there is one meaning
 → Core IR
```

Normalization is purely mechanical and does not depend on context:

| What | Example |
|---|---|
| contractions | `that's` → `that is`, `it's` → `it is`, `isn't` → `is not` |
| number words | `five` → 5, `twenty-one` → 21, `one hundred and five` → 105, `twice` → `2 times` |
| possessives | `the user's score` → one name `user.score` |
| articles and polite words | `the`, `a`, `an`, `please`, `just` are dropped |
| label words | `the word 'Hello'`, `the number 5` → `'Hello'`, `5` (only when a value follows the label) |

### 2.2 The map of synonyms

It lives in `lexicon.json`: data, not code. The vocabulary is frozen within an edition: a program that
compiles today gives the same tree in five years. Within an edition phrases can only be added, and
only when no existing program reads differently; `editions/2026.json` is the snapshot a test checks.

| Keyword | Forms in the text |
|---|---|
| `PRINT` | print, show, say, display, output, write, tell, echo, announce (and their -s/-ing forms) |
| `REPEAT` | repeat, do the following, repeat the following, do this |
| `SET` / `TO` | set, let, make / to, be |
| `IS` | is, are, equals, is equal to, will be, becomes |
| `ADD` `SUB` `INC` `DEC` | add … to, subtract … from, increase … by, decrease … by |
| `DOUBLE` `HALVE` | double, doubling, halve, halving |
| `KEEP` + `UNTIL`/`WHILE` | keep … until …, keep … while/as long as … |
| `IF` | if, when, only if, but only if, but if, provided that |
| `OTHERWISE` | otherwise, else, or else |
| `GT` `LT` `GE` `LE` `NE` | is more/greater/bigger/larger/higher than, is above, exceeds; is less/smaller/lower than, is below; is at least; is at most; is not |
| `PLUS` `MINUS` `MUL` `DIV` | plus, minus, times / multiplied by, divided by, and `+ - * /` |
| `CONCAT` | and then, followed by |
| `END` | that's all, that's it, done, end |

Matching takes the longest phrase: `is greater than or equal to` is recognised whole before
`is greater than`, and `and then` before `and`.

### 2.3 The grammar

It is written over the canonical keywords. It is ambiguous on purpose, so the parser must be able to
return every parse. LALR generators (Bison, lalrpop) don't fit: they settle conflicts silently, and for
Plain finding those conflicts is the main job of the front end.

```ebnf
sentence   = simple [ guard ]
           | IF cond ( "," | THEN ) sentence          (* if x, say hi *)
           | IF cond                                   (* opens a group *)
           | OTHERWISE [ sentence ]
           | REPEAT expr TIMES [ sentence ]            (* without a body it opens a group *)
           | KEEP simple ( UNTIL | WHILE ) cond
           | END ;
guard      = [ "," ] IF cond ;                         (* a trailing "but only if" *)

simple     = PRINT args [ expr TIMES ]                 (* say hi 5 times *)
           | SET name TO expr
           | name IS expr                              (* the user's score is 100 *)
           | ADD expr TO name | SUB expr FROM name
           | INC name [ BY expr ] | DEC name [ BY expr ]
           | DOUBLE name | HALVE name ;
args       = expr { CONCAT expr } ;

cond       = cond OR cond | cond AND cond | NOT cond | expr cmp expr ;
expr       = expr op expr | NUM | STR | name | IT | "(" expr ")" ;
op         = PLUS | MINUS | MUL | TIMES | DIV ;
```

`expr = expr op expr` is written without precedence on purpose. Precedence is applied by a filter
after parsing (section 4.1), and only where the text itself implies it.

### 2.4 Three phrases, one tree

```
"Print the word 'Hello' 5 times"
   normalization → print 'Hello' 5 times
   tokens        → PRINT STR(Hello) NUM(5) TIMES
   rule          → simple = PRINT args expr TIMES

"Repeat 5 times: show 'Hello'"
   the colon splits the header from the body on the same line
   tokens        → REPEAT NUM(5) TIMES | PRINT STR(Hello)
   rule          → sentence = REPEAT expr TIMES, body = one sentence

"Say 'Hello' five times"
   normalization → say 'Hello' 5 times
   tokens        → PRINT STR(Hello) NUM(5) TIMES
```

After desugaring (a trailing repetition becomes an outer loop) all three give:

```
Repeat(Int(5))
  Print(Text("Hello"))
```

`engc.py core` on the four files `examples/hello_*.eng` prints the same thing, and the tests check it.

### 2.5 Core IR

Small, and it knows nothing about natural language (`plainc/core.py`, `compiler-rs/src/core.rs`):

```
expressions: Int Dec Text Truth Var Bin Cmp Logic Concat ListLit EmptyMap Index Slice Lookup
             Random OneOf RandomItem Call Builtin(name, args) New Field Nothing FromJson IsKind
             ErrorText Comprehension BestBy Lambda Apply Parallel Background Await ToMoney Foreign
             Msg Name MsgNum IsNum
statements:  Assign AddTo Print WriteFile Reply Repeat While ForEach ForRange If
             Break Continue Exit Return RemoveValue RemoveAt RemoveKey DeleteFile
             Sort Reverse Eval Try Fail Ask CallStmt Persist Handler FuncDef
```

Built-in functions (`length`, `sum`, `upper`, `split`, `file_text`, `to_exact`, `ui_page` and others)
are one node, `Builtin`, with a name. A new built-in function needs a line in the vocabulary, a branch
in the parser, a type rule, a branch in the interpreter and a runtime call; the grammar and back ends
don't grow more complex.

### 2.6 Types without declarations

Type inference (`plainc/types.py`) is unification in the style of Hindley–Milner without
polymorphism, plus copies of generic functions:

- every value has a type variable, and sentences add equations between them;
- decisions that depend on a type not yet known wait: `add X to Y` becomes addition, appending to a
  list or gluing text only once the type of `Y` is known; `contains`, `the length of`, `for every … in`
  and indexes wait the same way;
- numbers: a name that only ever got whole numbers stays `Int`; if a decimal (or exact) number ever
  reaches it, it is `Float` (or `Ratio`) and whole numbers in it are converted. The number kinds that
  reach a name also reach the names it flows into. This is the only implicit conversion;
- waiting decisions are checked in rounds; at the end, an unknown number becomes a whole number, and
  an answer to `ask` with no hints becomes text.

After checking, every value has one machine type: `i64`, `double`, `i1` or a pointer. The generated
code never checks types at runtime.

### 2.7 The condition "but only if the user is happy"

A trailing condition applies to the whole sentence:

```
say "yay" twice, but only if the user is happy.
→ If(Cmp(==, Var(user), Text("happy")))
    Repeat(Int(2))
      Print(Text("yay"))
```

`the user is happy.` sets the name `user` to the text `happy`, and `if the user is happy` compares with
it. Your own adjectives (`a number is even if it mod 2 is 0.`, the mechanism of Inform 7) become
functions, and `if n is even` calls them.

### 2.8 Loops without for and while

| Phrase | Core IR |
|---|---|
| `say hi 3 times`, `do the following 3 times` | `Repeat(3)` |
| `for every guest in the guests` | `ForEach` |
| `for every n from 1 to 10` | `ForRange` |
| `as long as x is more than 1`, `do the following until x is 0` | `While` |
| `keep doubling x until it exceeds 100` | `While(Not(x > 100))` |
| `stop the loop`, `skip to the next one` | `Break`, `Continue` |

---

## Part 3. The compiler's architecture

### 3.1 The pipeline

```
program.eng (+ files from "use", and packages from plain.lock)
  1. sentences, continued lines, comments, "use"               syntax.rs / syntax.py
  2. tokens → normalization → vocabulary (synonyms)            syntax.rs, lexicon.json
  3. kinds ("a book has ...") and "to ..." headers gathered first
  4. a parser of all parses; more than one different tree → error   parser.rs / parser.py
     an app's screens and taps → the rules of a site                app.py / the app section of parser.rs
  5. Core IR                                                   core.rs / core.py
  6. type inference, copies of generic functions per set of types    types.rs / types.py
  7. Core IR → LLVM IR → clang -O3 (+ LTO when lld is there)   llvm.rs / llvm.py
  8. linking with the runtime and the Boehm GC                 runtime/*.c, -lgc (-lcurl, -lsqlite3, C libraries when used)
  ▼
./program  (a native executable; or program.wasm, or program.exe)
```

There are two compilers, and they do the same thing:

- `compiler-rs/`: the `plain` command in Rust, about 11,400 lines. The vocabulary, the runtime and the
  declarations of its functions are built into the binary with `include_str!`; the runtime is compiled
  on the first build and cached in the temporary folder. Its only dependencies are `serde_json` and
  `indexmap`.
- `plainc/` and `engc.py`: the reference in Python, about 9,200 lines, plus the interpreter
  (`engc.py run` runs a program without building it), the debugger and the MCP and LSP servers.

The `RustCompiler` tests check that on every example both compilers give byte-for-byte the same Core
IR, LLVM IR and `explain`, and on a set of wrong programs the same error messages and `check --json`.
So the language changes like this: first in `plainc/`, where it is quicker, then the same change in
`compiler-rs/`, and the tests show any difference at once.

The runtime is about 3,700 lines of C: printing; text with UTF-8 and letter case (supported Latin and Cyrillic letters); lists; tables in insertion order; kinds; exact money and exact numbers; `try` through
`setjmp`/`longjmp` with kinds of errors; threads for work at the same time and in the background;
JSON; HTTP through libcurl; an HTTP server for sites that receives and answers requests in parallel;
SQLite; SHA-256, HMAC and PBKDF2 for passwords; calling Python; time. The Boehm GC frees memory.
For WebAssembly, `runtime/wasm/` provides small stand-ins for threads, setjmp and the GC.

### 3.2 What makes the code fast

- `item N of list` compiles to a bounds check and a load right in LLVM IR, without a function call.
- Top-level names that no function or rule touches live in registers of `main`.
- `add X to t` for a text name appends in place while nobody else holds the buffer. Any copy of the
  value marks the buffer shared, and the next append makes a copy.
- LTO inlines runtime functions into the program.

Measurements are in `bench/README.md`: on numbers and function calls Plain runs as fast as C; the
sieve is 4 times slower because of 8-byte list items.

### 3.3 The parser

The parser is written in the list-of-successes style: every function returns a list of all
successful parses, and results are memoized within a sentence. For this grammar the result is the
same as Earley (all trees). A plan to replace it in the Rust version with Earley and a shared parse
forest was dropped: the Rust compiler would then stop matching the reference in the text of ambiguity
errors, and sentences are short, so search with memoization takes milliseconds.

```bash
plain run   examples/grades.eng            # build and run
plain build examples/primes.eng -o primes  # build
plain ir    examples/hello_print.eng       # LLVM IR
plain core  examples/hello_say.eng         # Core IR
plain explain examples/kinds.eng           # how each sentence was read
plain fmt   examples/kinds.eng             # the standard layout
python3 engc.py run examples/grades.eng    # the interpreter, without clang
python3 engc.py debug examples/grades.eng  # step through it
python3 engc.py mcp                        # the MCP server for AI agents
python3 -m unittest discover tests
```

---

## Part 4. Problems and solutions

### 4.1 Ambiguity

There is one principle: ambiguity is found mechanically, by counting parses, and an ambiguous
sentence does not compile. The compiler offers the readings, and a person chooses. The compiler is not
allowed to guess the intent, because a guessed program will one day do something other than what was
meant, and nobody will notice.

| Problem | Example | Solution |
|---|---|---|
| precedence in speech | `say 1 plus 2 times 3` | In speech `plus` and `times` have no precedence; a listener can understand the sentence two ways. So word operators of different strength get no precedence, both trees survive to the check, and the compiler asks for brackets. Symbols (`1 + 2 * 3`) follow the rules from school and give 7. Operators of the same strength (`10 minus 3 minus 2`) are read left to right. |
| two roles of `times` | `say 2 times 3 4 times` | `times` between two values multiplies; `times` at the end of a sentence after a number repeats. The sentence prints 6 four times. If no value follows `times` and it is not the end of the sentence, there is no parse and an error is given. |
| what a condition attaches to | `say hi 3 times, but only if x is 2` | A trailing condition always applies to the whole sentence. The rule is written in the specification, not inferred from context. |
| `is`: setting or comparing | `the score is 100` and `if the score is 100` | By position: at the start of a sentence it sets, after `if`/`until`/`when` it compares. |
| pronouns | `set x to 4. double it.` | `it` means the last name that was set. `plain explain` and the language server's hover show the name in place of `it`. |
| command words as names | `set double to 5. double double.` | A command word can be a name; after that it is read both ways, and a sentence that fits both is an ambiguity error. |
| typos | `prnit hello` | An error with a suggestion by similarity. There is no autocorrection: a correction without asking changes the meaning of the program. |
| words changing meaning over time | a new synonym in a new version | The vocabulary is frozen within an edition, and the edition is checked against a snapshot. |
| `and`/`or` together | `if p is 1 and q is 2 or r is 3` | `and` binds tighter than `or`, as in logic. `plain explain` shows the grouping: `((p is 1) and (q is 2)) or (r is 3)`. |

### 4.2 Wordiness

Cheap solutions are enough here:

| Problem | Solution |
|---|---|
| formulas in words are long | Symbols are allowed right in a sentence: `set area to width * height`. The word form stays for those who find it clearer; both give one tree. |
| complex expressions | Brackets are allowed as in ordinary text: `say (1 plus 2) times 3`. |
| repeated pieces | Your own commands and functions: `to greet someone, say "hi" and then someone.`, then simply `greet "Ana".` |
| long references to data | `it`, possessives (`the user's score`), names of several words (`unit price`). |
| typing speed | Completion in editors (`engc.py lsp`, `editors/vscode`). `plain fmt` lays the program out by its real structure; it leaves synonyms alone on purpose, because the choice of word is part of how a text reads. |

Wordiness closes with syntactic sugar; ambiguity needs architecture: a parser of all parses, rules
for filtering, and clear messages with the readings. That is where most of the front end's effort
went.

---

## Part 5. Roadmap

| Stage | Content | State |
|---|---|---|
| M1 | front end: vocabulary, normalization, all readings, the check for one meaning, interpreter | done |
| M2 | code generation through LLVM, runtime, building executables | done |
| M3 | lists, tables, `for every`, commands and functions, recursion, decimals, text, files, input, modules | done |
| M4 | kinds with fields, generic functions, `try`/`fail`, continued lines, sorting by key, filtering, mapping | done |
| M5 | standard library: HTTP, JSON into kinds, time, math, text, environment variables, commands | done |
| M6 | speed: inlined list access, registers, text in place, `-O3` and LTO, benchmarks against C and Python | done |
| M7 | the Rust compiler (`plain`), checked byte for byte against the reference | done |
| M8 | functions as values, kinds of kinds, work at the same time and in the background, exact money and exact numbers, own adjectives, kinds of errors, command words as names | done |
| M9 | sites (parallel connections, pages from sentences, installable on phones, accounts), SQLite, calling C and Python | done |
| M10 | tools: `explain`, `fmt`, `check --json`, debugger, MCP server, LSP with completion, VS Code extension, `AGENTS.md`, packages by address and a registry with versions, a frozen edition | done |
| M11 | WebAssembly and Windows programs (both tested; Windows programs run on Windows in CI) | done, with limits |
| M12 | apps written as the product description; `plain mcp` and `plain lsp`; macOS; one-command install with its own C compiler (Zig) and GC, release archives tested before they are published | done |
| M13 | sites, network, databases and Python on WebAssembly and Windows; a debugger for native programs; a hosted registry | planned |
| M15 | apps, first step (5.1): sentences people write naturally and clearer messages; a layout for computers, tables, badges, number formats; screens for one record; parts of your own | planned, next |
| M16 | apps keep shared data in a database by themselves, with migrations; accounts and roles; ids; transactions; rules running in parallel | planned |
| M17 | a design system good enough for any product: tokens and themes, charts, icons, forms that check themselves, screens that change without loading again, accessibility checked by the compiler | planned |
| M18 | a backend ready for production: background and scheduled work, live updates, an API with its documentation, webhooks, secrets, uploads, email, security by default, logs, metrics, deploying in one command | planned |
| M19 | tests written in Plain, each visitor's time zone, a debugger in `plain`; the bar of 5.1 measured in CI | planned |
| M14 | installing without a terminal: `plain` itself on Windows; a Download button that picks the system and gives a signed installer (`.pkg`, `.msi`, AppImage); a desktop app with an editor that shows an app's screens beside its description, and installs the `plain` command from there; pressing Ctrl three times opens it from anywhere; the compiler in the browser as WebAssembly, the site installable as an app. Until then `install.sh` stays the way to install | planned, after the language |

### 5.1 Apps at the level of the best products

The goal: a product described in Plain is as well made as one built by a large company's team, in design and in
its backend, and the description stays something a person reads and checks. The compiler, not the writer, carries
the craft: a writer says "a table of their shards" and gets the table a good team would build.

The bar, measured in CI on the example apps (with the one in `examples/apps` that is closest to a real product):

- **Design.** One design system: tokens for color, type, spacing, radius, elevation and motion, light and dark,
  every part made from them, and your own CSS on top. The same description lays itself out for a phone, a tablet
  and a computer (a bar at the bottom on a phone, a sidebar on a computer). Accessibility at WCAG 2.2 AA, checked by
  the compiler (contrast, labels, keyboard, focus). Lighthouse 95 or more in every category, the first screen in
  under a second on a slow phone network, no layout shift. Pages work without JavaScript and are better with it.
- **Backend.** Data shared by the whole app lives in a database with migrations made from the kinds, transactions
  and indexes. A screen over 10,000 records answers in under 50 ms at p99, thousands of requests a second on one
  computer, measured by a load test. Security by default at OWASP ASVS level 2. Backups, a restart that loses no
  request, health checks, structured logs, metrics. Secrets are never printed.
- **Correctness.** Tests are written in Plain; the interpreter and native programs behave the same.

What is needed, in the order of the milestones (M15 to M19). The first list came from building a real product
description ("ChronosVault", a dashboard over storage shards and a ledger) and seeing where Plain fell short.

Sentences and messages (M15):

1. Synonyms people write: `the count of x`, `how many x`, a comma before the last `and` in a list. (done)
2. A message for text joined inside `with … and then …` that says where the brackets go. (done)
3. "Did you mean" for words the compiler doesn't know: a color like `electric sapphire` gets the nearest ones. (done)

Design (M15, M17):

4. A layout for computers: a sidebar instead of the bar at the bottom, the full width, a grid;
   `side by side … that's all.`, `in two columns … that's all.` (done)
5. Tables: `show a table of their shards with the columns shardId, zone, state and iops`, sorting by a column and
   searching. (done)
6. Badges with colors: `a badge saying "Quorum-Locked" is green, "Rebalancing" is amber.` and
   `show the state of shard as a badge`, in cards and tables too. (done)
7. Number formats: `with thousands separators` (money too), `as bytes`, `as a percent`, `in compact form` (2.1M). (done)
8. Charts: bars, lines, a pie; `show a bar chart of the iops of s by the zone of s for every s in their shards`. (done)
9. Themes and styles: more named colors and any color, styles of cards (glass, outlined, flat), density, fonts. (done)
10. Icons from a built-in set: `… with the icon "shield"`. (done)
11. Empty states: `when their shards are empty, say "No shards yet"`. (done)
12. Tabs, parts that open and close, dialogs, `ask "Delete this shard?" before …`. (done: `ask "…" first`)
13. Forms that check themselves: `required`, `like "SHD-[A-Z]+-[0-9]{2}"`, `from 1 to 100`, the message under the box. (done)
14. Screens that change without loading again, smooth transitions, a sign that something is loading. (done)
15. Parts of your own, written as your own commands and used on several screens, and a library of ready parts. (done: `to show a shard tile for a shard`, the package `parts`)
16. Accessibility checked by the compiler: contrast, labels, keyboard, what screen readers say. (done)

Backend (M15, M16, M18):

17. Screens for one record with an address of their own (`/shards/{shardId}`): see it, change it, delete it. (done:
    `on the "Shard" screen for a shard in their shards by its code`, `opening the "Shard" screen for shard`)
18. Data shared by the whole app, not only each visitor's: `the app keeps shards.` (done)
19. Kinds kept in the database by themselves (`add`, `remove`, `change … to …` write to it, no SQL), with
    migrations when fields change. (done: `the app keeps shards in the database "ops.db".`)
20. Accounts and roles in apps: signing up and in, `only someone whose role is "admin" can open the "…" screen`. (done:
    `the app has accounts with the roles "admin" and "member".`, screens written in Plain in `runtime/accounts.eng`)
21. Ids: `a new id`, `a new id like "ZK-"`, never the same twice. (done: 16 letters that sort by when they were made)
22. Rules running in parallel, and changes made as one: `do the following as one change`. (done: the compiler reads
    what each rule may change and takes a shared or a sole lock; a change made as one is undone when it fails)
23. Background and scheduled work: `every 5 minutes, …`, `at 03:00 every day, …`. (done: also `every monday at
    09:00`; a job runs alone, has no visitor, and a failing run is reported)
24. Live updates: a screen changes when its data does (server-sent events). (done: `/events`, not while typing)
25. An API from the same description: `the app answers "/api/shards" with their shards as json`, and its
    documentation made from it. (done: JSON GET routes, visitor data, and generated OpenAPI 3.1 docs)
26. Webhooks and other services: receiving their calls; calling them with retries and time limits.
    (done: HMAC-checked POST rules, body and headers, reply statuses, and bounded request retries)
27. Secrets and settings: `the setting "STRIPE_KEY"` from the environment, never printed or logged.
    (done: startup check, a secret type, and direct use in comparisons, request headers and webhook checks)
28. Files sent by visitors, kept with limits on size and kind.
    (done: file boxes, bounded multipart forms, PNG and JPEG checks, and private visitor addresses)
29. Email and notifications: `send an email to … saying …`. (done: SMTP and a development outbox.
    Email is the notification channel for this item. In-app notifications need separate per-visitor read state.)
30. Security by default: protection of forms against CSRF, limits on requests, security headers, HTTPS in the
    program itself, a log of sign-ins.
    (done: form tokens, bounded requests and choice checks, security headers, built-in TLS with redirects,
    and audited sign-ins with temporary account lockouts)
31. Running it: logs with levels, metrics (`/metrics`), a health check (`/health`), stopping without losing a
    request, `plain deploy` to a server in one command.
    (done: request and program logs, protected Prometheus metrics, SQLite readiness, graceful shutdown
    and a systemd deployment with a health check)

Correctness and tools (M19):

32. Tests in Plain: `test "a shard with no id is refused": tap "Commit" with their inputShardId "" and expect the
    popup "…"`.
    (done: isolated app scenarios driving the interpreter and built native app through their rules,
    with screen, popup and value expectations)
33. Each visitor's time zone in apps (`the current moment` is UTC now).
    (done: browser time-zone cookie, validated `their time zone` with a UTC default and date conversion)
34. A debugger in `plain`. (done: native sentence hooks, stepping, breakpoints, names, call stacks and
    compiler readings with the same terminal commands as the reference debugger. Editor DAP support is future work.)

What is missing now is listed in section 14 of [SPEC.md](SPEC.md). Plain will not replace the ecosystems
of Python or Java with their hundreds of thousands of libraries: that takes years of a community. The
bridge to C and Python lets programs use their libraries already.
