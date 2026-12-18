# The Plain language specification

Vocabulary edition: 2026. This document describes how the `plain` compiler behaves (folder `compiler-rs/`). The repository also has a second implementation of the language, the reference compiler and interpreter `engc.py` (folder `plainc/`), which exists to check `plain`: the two produce the same LLVM IR and the same error messages, and the tests check this. Where this document mentions the interpreter, it is that one. If this document and the compilers disagree, that is a bug; please report it.

## 1. The source file

- The extension is `.eng`, the encoding UTF-8.
- Letter case does not matter in words: `Say`, `say` and `SAY` are the same. Text in quotes keeps its case.
- Indentation means nothing; it is there to make programs easy to read (`plain fmt` lays it out the standard way).
- A comment is a line that starts with `Note:` or `#`.
- Empty lines mean nothing.

### 1.1 Sentences

A program is made of sentences. A sentence ends with a period, the end of a line, or a colon followed by a body on the same line (`repeat 5 times: show 'Hello'`).

A long sentence can go on to the next line. The next line continues the one before if that one ends with a comma or with one of the words `and`, `or`, `with`, `of`, `to`, `by`, `and then`, `followed by`, or if the next line itself starts with `and then` or `followed by`:

```text
say "This sentence is long" and then name and then ", and it goes on"
  and then "on the next line".
add a new book with title "Dune", author "Frank Herbert",
  year 1965 and rating 4.5 to books.
```

The rule is mechanical: the compiler looks only at the last word of a line and the first words of the next.

A period between two digits is part of a decimal number (`2.5`). Periods, colons and commas inside quotes belong to the text.

### 1.2 Text in quotes

Text goes in double `"…"` or single `'…'` quotes. Typographic quotes `“ ” ‘ ’` are the same as plain ones. An apostrophe between two letters (`don't`, `user's`) is part of the word. Empty text is `""`.

Inside quotes, `\"` (a quote), `\\` (a backslash), `\n` (a new line) and `\t` (a tab) work: `say "She said \"hi\""`.

### 1.3 Normalization

Before reading a sentence, the compiler simplifies it mechanically, in this order:

1. Contractions are expanded: `that's` → `that is`, `it's` → `it is`, `isn't` → `is not`, `what's` → `what is`, `doesn't` → `does not`.
2. Numbers written as words become numbers (section 3.1).
3. The possessive `X's Y` becomes one name (`the user's score`).
4. The articles `the`, `a`, `an` and the polite words `please`, `just`, `kindly` are dropped. So `a`, `an` and `the` can't be names.
5. The label words `word`, `words`, `text`, `number`, `value`, `phrase` are dropped when text in quotes or a number follows them (`say the number 5`), or when they come right after a verb that prints or replies and before another word (`print the word hello`).
6. Synonyms become keywords, from the vocabulary in `lexicon.json`. The longest matching phrase wins: `is greater than or equal to` is recognised before `is greater than`.
7. `their X` becomes memory of each user or visitor (sections 9.4 and 9.7).

## 2. Types

In edition 2026, a single unknown word still counts as text by default.
Use `plain check FILE --strict` to reject that fallback in expressions.
After `set score to 5.`, `say scroe.` suggests `score`. Write `say "scroe".`
for literal text. Strict checking also works with `--json`.

**Strict reference checks.** Only `check --strict` also requires evidence that a field's
receiver is present. A name assigned a fresh object is present. For a reference field,
check its exact path with `is something` or `is not nothing` before accessing its fields:

```text
a courier has a name (text).
an order has an address (required text) and a courier (courier or nothing).
set sale to a new order with address "Park".
if the courier of sale is something, say the name of the courier of sale.
```

An `is nothing` test establishes presence in the opposite branch. After the branches
join, only facts true on both paths survive. Reassigning a name invalidates its paths;
writing any field invalidates all field paths because names may alias one object.
The check is conservative: functions start without assumptions; calls, loops, and
expressions with unknown effects can discard evidence, even for safe code. It does
not infer presence from constructor field initializers. Ordinary checking and runtime
null errors are unchanged.

| Type | How it appears | How it prints |
|---|---|---|
| whole number | `18`, `five`, arithmetic with whole numbers | `18` |
| decimal number | `2.5`, arithmetic with decimals, `square root of` | `2.5`, `4.0` |
| exact number | `0.1 exactly` (section 3.4.2) | `0.3`, `1/3` |
| text | `"hello"`, a single unknown word, `the message` | as it is |
| yes/no | a condition (`x is 5`) | `true` / `false` |
| list | `1, 2 and 3`, `an empty list` | `1, 2 and 3`; empty: `nothing` |
| table | `the price of "tea" is 5` | `tea: 5, coffee: 9`; empty: `nothing` |
| thing of your own kind | `a new book with title "Dune"` (section 6.4) | `book (title: Dune, year: 1965)` |
| function | `a function that turns x into x times 2` (section 6.5) | `function` |
| money | `19.99 dollars`, `1999 euros` (section 3.4.1) | `19.99 dollars` |
| background work | `X, in the background` (section 5.5.2) | `background work` |
| a value or nothing | a field written `(text or nothing)` (section 6.4.2) | the value, or `nothing` |

Types are never declared. The compiler infers them from how values are used in the whole program, including the parameters of your own commands and the items of lists.

- Whole numbers have 64 bits. On overflow the value wraps around, as in machine code.
- Decimal numbers are 64-bit floating point numbers, printed with 12 significant digits.
- A name holds values of one type. If `age` got a whole number, it can't become text: that is a compile error.
- The only automatic conversion: a whole number becomes a decimal (or exact) number where one is needed. If a name is ever given a decimal value, it is a decimal name, and whole values in it are kept as decimals (`set total to 0. add 0.5 to total.` gives `0.5`).
- All items of a list have one type. `1, 2.5 and 3` is a list of decimals: `1.0, 2.5 and 3.0`.
- Table keys are text or whole numbers; the values are of any one type, lists included.
- Things of your own kinds are passed by reference, like objects in Java and Python. An empty reference is written `nothing`.
- Other values are never nothing, unless their type says so: `a phone (text or nothing)` (section 6.4.2).

## 3. Values

### 3.1 Numbers

- In digits: `0`, `42`, `-7`, `2.5`, `-0.25`. The minus before a number is written as a symbol.
- In words: `zero` … `nineteen`, `twenty` … `ninety`, `hundred`, `thousand` and their combinations: `twenty-one`, `one hundred and five`, `two thousand`.
- `once`, `twice`, `thrice` mean `1 times`, `2 times`, `3 times`.
- `one` stays a word in `one of …` and after `next`, `this`, `that`, `each`, `any` (`skip to the next one`).

### 3.2 Text

- In quotes: `"Hello, world"`.
- A single word without quotes: if there is no name like it, it is text as written (`say Hello` prints `Hello`). If there is such a name, its value is taken.
- Text of several words must be in quotes.
- Keywords of the language (`done`, `end`, `it`, `times`, `message` and the others in `lexicon.json`) are not text without quotes.
- `a new line` (also `line break`, `newline`) is text of one line break.

### 3.3 Arithmetic

| Operation | In words | As a symbol |
|---|---|---|
| addition | `plus` | `+` |
| subtraction | `minus`, `take away` | `-` |
| multiplication | `times`, `multiplied by` | `*`, `×` |
| division | `divided by` | `/` |
| remainder | `mod`, `modulo`, `the remainder of A divided by B` | `%` |
| power | `to the power of`, `raised to` | `^` |

- A whole number divided by a whole number is divided whole, rounding towards zero: `7 / 2` is 3. If either number is a decimal, the division is ordinary: `7.0 / 2` is 3.5.
- The remainder has the sign of the number divided: `-7 mod 2` is -1.
- A whole number to a negative power is a runtime error: write `2.0 to the power of -1`.
- Division by zero stops the program with an error.
- Brackets group expressions.

Precedence:
- symbols follow the rules from school: `1 + 2 * 3` is 7;
- word operators of the same strength are read left to right: `10 minus 3 minus 2` is 5; powers are read right to left;
- word operators of different strength without brackets are an ambiguity error: `1 plus 2 times 3` can be understood two ways;
- if at least one operator of a pair is written as a symbol, the school rules apply.

### 3.4 Number functions

| Written | Result |
|---|---|
| `the square root of x` | a decimal; of a negative number, an error |
| `the absolute value of x` | of the same type |
| `x squared` | of the same type |
| `x rounded` | a whole number, halves rounded away from zero: `2.5` → 3 |
| `x rounded up`, `x rounded down` | a whole number |
| `a random number from 1 to 6` | a whole number, both ends included (also `between 1 and 6`) |
| `one of "a", "b" and "c"` | one of the values listed, at random |
| `one of the guests` | a random item of a list |
| `a random decimal from 0 to 1` | a decimal, from the first number included to the second |
| `pi` | 3.141592653589793 |
| `the sine of x`, `the cosine of x`, `the tangent of x` | a decimal, the angle in radians |
| `the logarithm of x` | the natural logarithm; of zero and negative numbers, an error |
| `x with 2 decimals` | text with two digits after the point: `3.14159 with 2 decimals` → `3.14` |
| `x with thousands separators` | text with a comma between each three digits: `1234567` → `1,234,567`, `1234567.5 dollars` → `1,234,567.50 dollars` |
| `x as a percent` (`as a percentage`) | x times 100 with at most one decimal and `%`: `0.425` → `42.5%`, `1` → `100%` |
| `x as bytes` | a size in bytes, in units of 1024: `512` → `512 B`, `1536` → `1.5 KB`, then `MB`, `GB`, `TB`, `PB` |
| `x in compact form` (`in short form`) | a short number with one decimal at most: `950` → `950`, `4200` → `4.2K`, `2100000` → `2.1M`, then `B`, `T` |

### 3.4.1 Money

```text
set price to 1999 euros.
set coffee to 4.50 dollars.
set discount to (price * 0.15) rounded down.
set total to the sum of prices + 500 euros - discount.
say (total / 3) rounded.
if 0.1 dollars + 0.2 dollars is 0.3 dollars, say "exact".
```

- An amount is a number with the name of a currency: `dollars`, `euros`, `pounds`, `rubles`, `yen`, `yuan`, `rupees` (also in the singular and as codes: `usd`, `eur`…). Money is kept exactly, in whole cents (or the smallest unit of the currency); the yen has no fraction.
- A written amount can't have more digits after the point than the currency has: `19.999 dollars` is a compile error.
- Money is added to and subtracted from money of the same currency only. Money is multiplied by whole numbers. Different currencies in one expression are a compile error.
- Whatever could give part of a cent (multiplying by a decimal, dividing by a number, `the average of`) gives an amount that must be rounded. It can't be kept, printed, compared or passed on until `rounded` (to the nearest cent, halves away from zero), `rounded up` or `rounded down` is written; without it the program does not compile. Until it is rounded the arithmetic is exact: `(price * 0.15 + fee) rounded` is rounded once.
- Money divided by money of the same currency gives a decimal number. `x as a decimal` turns an amount into a decimal number.
- Printing: `19.99 dollars`, `1999.00 euros`, `500 yen`. In JSON an amount is written as a number: `19.99`.
- `the sum of`, `the largest of`, `the smallest of`, sorting and comparisons work with money. A sum raises a `money` error if the final total does not fit in a signed 64-bit count of the currency's smallest unit.

### 3.4.2 Exact numbers

```text
if 0.1 exactly + 0.2 exactly is 0.3 exactly, say "exact".
set discount to 1999 * 0.1 exactly.
say discount and then discount rounded.                → 199.9 200
say 1 exactly / 3 and then (1 exactly / 3) with 4 decimals.   → 1/3 0.3333
set rate to "2.5" exactly.
an item has a cost (exact number).
```

- `X exactly` (also `X as an exact number`) makes an exact number from a written number (`0.1 exactly` is exactly one tenth), a whole number or text such as `"2.50"`. A decimal number the program worked out can't become exact: it is already rounded.
- An exact number is a fraction of two 64-bit whole numbers, always in lowest terms. `+ - * /` with exact or whole numbers give an exact number; `to the power of` takes a whole number. Mixing an exact number with a decimal number, and `mod`, are compile errors. A result that does not fit is the runtime error `This exact number is too large.` (kind `math`).
- A whole number becomes an exact number where one is needed: `set total to 0. add 0.25 exactly to total.` makes `total` exact.
- Printing: in full when the number has an end (`0.25`, `199.9`, `3`), otherwise as a fraction (`1/3`). `x with 2 decimals` rounds half away from zero. `rounded`, `rounded up` and `rounded down` give whole numbers, `as a decimal` gives a decimal number, `as a number` cuts towards zero.
- Comparisons, sorting, `the sum of`, `the average of` (exact), `the largest of`, `the smallest of`, `the absolute value of` and `squared` work with exact numbers. In JSON an exact number is written as a number; read from JSON, a number becomes exact as written with up to 12 significant digits.
- The field type is `(exact number)`.

### 3.5 Conversions

| Written | Result |
|---|---|
| `x as a number` | a whole number; text must be a whole number (`" 42 "` is fine); a decimal is cut towards zero |
| `x as a decimal` | a decimal number; from text like `3` or `-2.5` |
| `x as text` | the text as it would be printed |
| `x is a number` | a condition: the text looks like a whole or decimal number |
| `x is empty`, `x are empty`, `x is not empty` | a condition: a text, list or table with nothing in it (its length is 0); a program that says what `empty` means for itself (`a list is empty if …`) keeps its own meaning |

### 3.6 Text

| Written | Result |
|---|---|
| `x in uppercase`, `x in lowercase` | the case changed, for supported Latin and Cyrillic characters |
| `unicode nfc of x` | text in Unicode Normalization Form C (NFC) |
| `unicode uppercase of x`, `unicode lowercase of x` | Unicode 16 default case conversion, independent of locale |
| `unicode grapheme count of x` | the number of extended grapheme clusters in the text |
| `x trimmed` | without spaces, tabs and line breaks at the ends |
| `x with "a" replaced by "b"` | every occurrence replaced |
| `the words of x` | a list of words (split at spaces, tabs and line breaks) |
| `the lines of x` | a list of lines; a final line break does not give an empty line |
| `the letters of x` | a list of letters |
| `x split by ","` | a list of parts; empty parts are kept |
| `list joined with ", "` | text made of the items; `joined together` without anything between them |
| `the number of letters in x` | the length in letters (not bytes) |
| `letter 2 of x`, `the last letter of x` | one letter |
| `letters 2 to 4 of x` | part of the text; going past the ends is cut off |
| `the position of "lo" in x` | where `"lo"` starts, counting letters from 1; 0 if it is not there |
| `x padded to 10`, `x padded on the left to 10` | the text with spaces added on the right or left up to 10 letters |
| `x repeated 3 times` | the text three times in a row |
| `the code of "A"`, `the letter with code 1046` | the code of a letter (65) and the letter of a code (Ж) |

Ordinary text length and letter positions count Unicode code points. One visible character
can contain several code points: `👨‍👩‍👧‍👦` has length 7, but `unicode grapheme count of "👨‍👩‍👧‍👦"`
is 1. NFC combines `e` and a following combining acute accent into `é`.
`unicode lowercase of "ΟΣ"` gives `ος`. The four Unicode phrases require text;
`unicode nfc of 42` is a type error. Existing names and matching user definitions
take precedence. Ordinary case conversion, equality and search do not change.

Parts of text are glued with `and then` or `followed by` (section 5.1), also in the value of a name: `set greeting to "Hi" and then name and then "!"`. `add "!" to greeting` glues text onto a name without a space.

### 3.6.1 Patterns

A pattern (a regular expression) describes a shape of text:

| Written | Result |
|---|---|
| `x matches the pattern "[0-9]+"` | yes if the **whole** text has the shape |
| `x contains a match for the pattern "[0-9]+"` (also `has a match for`) | yes if some part of the text has it |
| `every match of the pattern "[0-9]+" in x` (also `each match`) | a list of the matching parts, left to right |
| `x with every match of the pattern "[0-9]+" replaced by "#"` | every matching part replaced by the text (taken as it is) |

The patterns are the same everywhere (the interpreter, native programs, WebAssembly, Windows):

- letters stand for themselves; `.` is any letter except a line break; `\n` and `\t` are a line break and a tab; `\` before a sign that is not a letter or digit makes it plain (`\.`, `\(`, `\\`);
- `[abc]`, `[a-z]`, `[^0-9]` are one letter from a set (or not from it); `]` right after `[` or `[^` is itself; `\d` (digit), `\w` (Latin letter, digit or `_`) and `\s` (space, tab, line break) can be used inside, and `\D`, `\W`, `\S` (their opposites) outside;
- `^` is the start of the text and `$` its end (not of each line);
- `*` (0 or more), `+` (1 or more), `?` (0 or 1), `{3}`, `{2,}`, `{2,5}` repeat what is before them as many times as they can; with `?` after them (`*?`, `{2,5}?`) as few times as they can;
- `( )` and `(?: )` group, `|` gives choices; the first choice that leads to a match is taken (`a|ab` finds `a` in `ab`).

Letters are counted as letters (not bytes), so `.` is one `é`. Matches are found from left to right; a match of no letters is not counted in `every match of` and is not replaced. Inside quotes in a program `\` is written `\\` (section 1.2): `"\\d+"`.

A pattern written in the program is checked when compiling: `x matches the pattern "(ab"` gives `The pattern "(ab" is not understood: a ( is not closed.` A pattern that is only known when running gives the same message as an error of kind `pattern`. Matching that takes more than 100 million steps in a native program stops with `The pattern "…" takes too long on this text.`

### 3.7 `it`

`it` means the last name that was set or changed above in the text. What `it` means is decided when compiling, from the order of the sentences.

### 3.8 How "of" is read

`of` takes only the nearest value, and endings (`rounded`, `in uppercase`, `joined with`, `as a number` and others) apply to the whole phrase before them:

```text
say the sum of scores rounded.                 → (the sum of scores) rounded
say the words of poem joined with "-".         → (the words of poem) joined with "-"
say the words of (poem in lowercase).          brackets, so that the ending applies to poem
```

The same rule holds for your own functions: the last value after `of` is the shortest one. `the factorial of n minus 1` means `(the factorial of n) minus 1`; to pass `n minus 1`, use brackets.

## 4. Names

### 4.1 Names

A name is one word (`age`, `score`, `r3`) or a possessive pair (`the user's score`). A name comes into being where it is first set in the text. Every name starts as the "zero" of its type: `0`, `0.0`, empty text, `false`, an empty list, an empty table.

Before it is first set, a single word spelled like a name is text: `say score.` before `set score to …` prints `score`.

A name can have several words: `set unit price to 4.50 dollars.`, `add 1 to cup count.`, `say total price.` Such a name comes into being when it is first set and is recognised as a whole after that. Its first word can't be `item`, `items`, `first`, `last`, `file`, `new`, `every`, `each`, and it can't contain `of`, `in`, `with` or other words of the language.

Command words, the ones that start a sentence (`say`, `show`, `output`, `double`, `halve`, `keep`, `add`, `increase`, `remove`, `sort`, `reverse`, `ask`, `read`, `fetch`, `send`, `wait`, `run`, `reply`, `answer`, `return`, `quit`, `use`, `something`, …), can be names: `set output to 5.` After that the word is read both as the name and as the command, and a sentence that fits both readings is an ambiguity error; `double double.` doubles the name `double`. Other words of the language (`is`, `of`, `to`, `and`, `then`, `joined`, `rounded`, …) can't be names: `"then" is a word the language already uses, so it can't be a name.`

### 4.2 Setting

```text
set age to 18.
let age be 18.
age is 18.
the guests are "Ana", "Bob" and "Dana".
set item 2 of the guests to "Zed".
the price of "coffee" is 900.
set ready to age is 18.                  a name can hold yes or no
```

The form `X is …` sets only when the name starts the sentence. After `if`, `until` and `when`, `is` compares.

Use `set (constant) limit to 10.` for a new single-word name at the top level. It can hold a whole number, decimal, yes/no or text. The compiler rejects later writes, including changes inside a function and reuse as a loop variable. Assigning its value to another name does not make that name constant. Lists, tables and objects cannot use this form. The word `constant` remains an ordinary name outside this marker.

Use `set (copy) draft to original.` to give a new single-word name an independent, mutable copy. The source is evaluated once. All reachable lists, tables and objects are copied. Shared references stay shared within the copy, and cycles stay cycles. Functions, jobs, secrets and foreign handles are not copyable, even in nested fields or possible derived kinds. Ordinary assignment still shares references; neither graph is frozen.

Use `set (snapshot) archive to original.` at the top level for an independent read-only copy of the same supported data. The original stays mutable. Read fields, list items and table entries directly, print them, or read their length. A direct top-level alias such as `set row to item 1 of archive.` is also read-only, even for further aliases and scalar fields. Do not reassign, mutate, capture, return, iterate over or pass a snapshot or alias to a function, or put it in a mutable container. Use `set (copy) draft to archive.` first for these operations; changes to the draft cannot affect the snapshot.

### 4.3 Changing values

```text
add 5 to score.            subtract 2 from score.
increase score by 5.       decrease score by 2.
increase score.            decrease score.             by 1
double score.              halve score.                halve divides whole numbers whole
add "Eve" to the guests.   add to the end of a list
add "!" to greeting.       glue text on
add 1 to the count of "apples".
```

`add X to Y` chooses what to do from the type of `Y`: for a number it adds, for a list it appends, for text it glues. If `Y` does not exist yet, a counter starting at zero comes into being when `X` is a number, and a new list otherwise.

A table entry that does not exist yet starts at the zero of its type with `add`, `increase`, `decrease`, `double` and `halve`: `add 1 to the count of word` counts words with no preparation.

## 5. Commands

### 5.1 Printing

```text
say "Hello".
print the word 'Hello' 5 times.
show "score is" and then score.
say the guests.                          → Ana, Bob and Dana
```

Verbs: `print`, `show`, `say`, `display`, `output`, `write`, `tell`, `echo`, `announce` and their forms in `-s` and `-ing`.

Parts are glued with `and then` or `followed by` and printed on one line, with one space between them, except in three cases: the part before ends with a space or a line break; the next part starts with a space or a line break; the next part starts with one of `. , ! ? ; : )`.

`N times` at the end of a sentence repeats the printing N times. `times` between two values means multiplication.

### 5.2 Groups

A group is a number of sentences that belong to one command. These open a group:
- `do the following N times`, `repeat N times`, `repeat the following N times`;
- `do the following until <condition>`, `keep doing the following while <condition>`;
- `as long as <condition>`, `while <condition>`;
- `for every x in …`, `for every n from A to B`;
- `if <condition>` and `otherwise, if <condition>` without a comma;
- `otherwise` with nothing after it;
- `to …` without a comma (your own command, section 6);
- `when someone opens …`, `when someone sends …` without a comma (section 9).

`that's all`, `that's it`, `done` or `end` close a group. Groups of your own commands and of rules also close when the next `to …` definition or rule starts, and at the end of the file.

When a header is followed by a colon and text on the same line, the body is that one sentence.

### 5.3 Repeating and loops

```text
say hi 3 times.
repeat 3 times: say hi
do the following 3 times. … that's all.

for every guest in the guests, say "Welcome," and then the guest.
for every n in scores where n is at least 50, say n.   only the items that are (as in 5.5)
for every letter in "кот", say letter.
for every drink in the price, say drink.          the keys of a table, in the order they were added
for every n from 1 to 10, say n squared.
for every n from 10 to 1, say n.                  counting down: both ends are written numbers
for every n from count down to 1, say n.          counting down to an end that is worked out
for every j from i plus 1 to n, say j.            when i is n, this runs no times

as long as n is more than 1, halve n.
do the following until n is 0. … that's all.
keep doubling n until it is bigger than 100.      one simple action
```

- The number of repetitions and the ends of a count are worked out once, before the start.
- A count goes down only when both ends are written numbers and the first is bigger (`from 10 to 1`), or when `down to` is written. Otherwise it goes up, and the loop is empty when the start is bigger than the end. The direction is known when compiling.
- `for every … in` goes through a list as it is at each step: items added during the loop are gone through too. A table and a text are gone through as a copy made before the start.
- `stop the loop` (also `stop repeating`, `leave the loop`) leaves the nearest loop.
- `skip to the next one` (also `skip this one`, `go to the next one`) goes on to the next step.
- Outside a loop these are compile errors.

### 5.4 Conditions

```text
if score is more than 50, say "well done".
if score is more than 50 then say "well done".
otherwise say "try again".

if score is more than 50
  say "well done".
otherwise, if score is more than 20
  say "not bad".
otherwise
  say "try again".
that's all.

say "yay" twice, but only if the user is happy.
```

`otherwise` belongs to the nearest `if` above it without an `otherwise` in the same group, including the last link of an `otherwise, if` chain. A condition at the end of a sentence (`if`, `when`, `only if`, `but only if`, `provided that`) applies to the whole sentence.

### 5.5 Lists

```text
the guests are "Ana", "Bob" and "Dana".        a list from the values listed ("Ana", "Bob", and "Dana" too)
set scores to a list of 5.                      a list of one item
set crossed to an empty list.
add "Eve" to the guests.
remove "Bob" from the guests.                   the first one that matches; nothing happens if there is none
remove item 2 from the guests.
sort the guests.                                smallest first; text by letter codes
reverse the guests.
say item 1 of the guests.                       items are counted from 1
say the first item of the guests.
say the last item of the guests.
say items 2 to 3 of the guests.                 going past the ends is cut off
say the number of items in the guests.         also: how many items are in the guests
if the guests contain "Ana", say "here".
say the sum of scores.                          also average, largest, smallest
```

- An item outside the list is a runtime error: `There is no item 5: the list has 3 items.`
- Lists are passed by reference: put a list in another name and change it there, and the first one changes too.
- `the average of` is always a decimal number. `largest`, `smallest` and `average` of an empty list are runtime errors; the `sum` of an empty list is 0.
- Values listed with `and` inside a condition are read as the logical "and". A list in a condition or as a function's value goes in brackets: `the total of (1, 2 and 3)`.

Sorting, choosing and changing:

```text
sort scores from highest to lowest.             also in descending order; from lowest to highest is the default
sort the books by year.                         by a field
sort the words by the length of each.           by a value; each is the item
set recent to every book in the books where the year of book is more than 1960.
set titles to the title of book for every book in the books.
say n times 2 for every n in scores where n is more than 50.
say the book in the books with the largest year.       also highest, biggest, most, smallest, lowest, least
```

- As a complete print sentence, `say how many orders are overdue.` counts the items in the named list `orders` that satisfy the declared adjective `overdue`. It prints zero if none match. Both names are single words. This reading is tried only if the ordinary print forms do not match. For a longer expression use `the number of items in (every x in orders where x is overdue)`.
- Sorting is stable: items with the same key keep their order.
- `every X in L where …` gives a new list of the items that fit; `E for every X in L` gives a new list of the values of `E`. `where` can be added to the second form too.
- `X in L with the largest K` gives the item itself, not the key. Of several best ones, the first is taken. An empty list is a runtime error.

### 5.5.1 At the same time

```text
set pages to the page at link for every link in links, at the same time.
set steps to the steps of s for every s in starts, at the same time.
say every s in starts where the steps of s is more than 200, at the same time.
```

- `… for every x in L [where C], at the same time` (also `in parallel`, `all at once`, `simultaneously`) works like `… for every x in L`, but each item is worked out in its own thread. The results keep the order of the items.
- Work done at the same time may only work out values. The compiler checks everything it calls: it may not print, reply, ask, write or delete files, run commands, or change shared names, or lists, tables and things that existed before it started. Names of its own inside functions can change, and it may read files and make HTTP requests. So the result is always the same as working item by item.
- If several items fail, the program reports the error of the item with the smallest position. It can be caught with `try` like any other.
- A group of commands (`for every … at the same time, say …`) can't be done at the same time: work out the values first, then print them.
- `engc.py run` works the items one by one; the built program uses threads. They print the same.

### 5.5.2 In the background

```text
set job to the steps of n for every n in numbers, in the background.
say "the program goes on".
say the result of job.
wait for job.
```

- `X, in the background` (also `as background work`) submits `X` to a shared pool of background workers and at once gives a value of the type "background work". The program goes on.
- Native programs use up to four background workers by default. Set the environment variable `PLAIN_WORKERS` to a number from 1 to 64 before starting the program to change that limit. Invalid settings use four. The limit applies to background jobs, not independent parallel maps or web request threads.
- The native waiting queue is unlimited by default. Set `PLAIN_QUEUE_LIMIT` before startup to a decimal integer from 1 to 2147483647 to cap waiting jobs. Zero and invalid settings leave it unlimited. Running and inline jobs do not occupy queue slots. When full, submitting work immediately raises `overload` ("The background queue is full."). Catch it with `try` around submission, not around a later wait. Earlier jobs remain intact. A slot opens when a worker takes a job or the job is cancelled.
- `cancel pending job.` removes the indicated work while it is queued, immediately freeing its queue slot. In the [Linux timer preview](TIMER-PREVIEW.md), it can also remove a parked timer before its wait elapses, freeing its timer slot. Once the wait has elapsed, the prepared result wins. Repeating cancellation or targeting finished or otherwise running work has no effect; this cannot interrupt a blocking wait or signal children. Every wait or result read on removed work raises `cancelled` ("The background work was cancelled."). Do not use cancellation inside `do the following as one change`: removing a job cannot be rolled back.
- The off-by-default [nested timer cancellation preview](NESTED-CANCEL-PREVIEW.md) adds scoped native checkpoints and a separate explicit propagation choice. It does not change the default behavior above.
- The off-by-default [native task deadline preview](TASK-DEADLINE-PREVIEW.md) can bound a narrow two-wait task by one absolute monotonic deadline; it counts queue time without changing the default behavior.
- The off-by-default [native background HTTP preview](HTTP-GET-PREVIEW.md) lets eligible literal loopback GET jobs wait for data without blocking a worker. It preserves ordinary sequential requests and the default background behavior.
- Jobs wait in submission order for an available worker. A worker runs its own nested background jobs and parallel maps directly, so even one worker can finish nested waits. With no available thread support the submitting thread does the work. Program exit does not wait for ignored jobs.
- `the result of job` waits until the work is done and gives its value; asking again gives the same value. `wait for job` only waits.
- Everything the work takes from outside (names, lists, tables, things, text) is copied when it starts. If the program changes them afterwards, the work does not see it.
- Like work at the same time (5.5.1), background work may only work out values: it can't print, change shared names and so on. Also, the functions it calls may not read shared names, since the program may change them while the work runs. Pass what it needs into it.
- An error in the work comes out where the program waits for the result, with the line where it happened, and can be caught with `try`. If the result is never needed, the error does nothing.
- The interpreter `engc.py run` does the work at once; the built program does it in a thread. The interpreter has no pending queue: cancellation is a no-op there. Queue outcomes and the moment the work reads files or the network can differ.
- `the result of x` is read this way only when `result` is not a name, table or the start of a function of your own.

The [experimental scalar steps mode](SCALAR-STEPS-PREVIEW.md) can release a native Linux worker during a supported nested wait. Ordinary builds and unsupported job forms keep the behavior above.

The opt-in [native channel source-unit preview](CHANNEL-PREVIEW.md) has a separate bounded Int grammar and does not change ordinary background work.

The [parallel native debugger preview](PARALLEL-DEBUG-PREVIEW.md) is opt-in; ordinary debugging retains sequential execution.

The [local durable queue preview](DURABLE-QUEUE-PREVIEW.md) is an independent opt-in operator scheduler; it does not change ordinary background work.

### 5.5.3 Byte buffers

A byte buffer is a fixed-size value, not a list or text. It starts with zeroes.
Use one-word names and a single whole-number literal or name for each position:

```text
set data to a byte buffer of size 3.
set byte 2 of data to 128.
set byte 3 of data to 255.
set part to bytes 2 to 3 of data.
say byte 1 of part.
```

- Positions start at 1. A slice includes both ends and must be in increasing
  or equal order. Sizes are 0 to 1,048,576 bytes per buffer; values are 0 to 255.
  Invalid sizes, positions, ranges and values raise a catchable `buffer` error
  before replacing the destination.
- Assignments, slices and explicit copies are independent values. A write replaces
  that name's value only, copying the buffer. A snapshot may be read but not changed.
- Keep buffers in standalone names. Do not print, serialize, pass, store in
  collections or use them with persistence or atomic change groups. Read individual
  bytes to obtain whole numbers. Text length and the numeric formatter `as bytes`
  keep their previous meanings.

#### Binary fields
Read or replace a field without changing the buffer length or the input buffer:
```text
set packet to a byte buffer of size 2.
set packet to binary integer 2 at 1 in packet "big" with 258.
say binary integer 2 at 1 from packet "big".
```
Widths count bytes. Positions count from 1. Width and position are each a
whole-number literal or one-word name. Use the exact byte order text literal
`"big"` (most significant first) or `"little"` (least significant first).
Use `binary integer` for signed two's-complement values occupying 1, 2, 4
or 8 bytes, or `binary decimal` for IEEE 754 values occupying 4 or 8 bytes.
Reads return a whole number or decimal respectively. Decimal writes take a
decimal; 4-byte writes round to binary32. Non-finite decimals and finite values
outside the format's magnitude limit are rejected. A bad width, byte order,
short field, out-of-bounds position or unrepresentable value raises `buffer`
without replacing the destination. A short field reports the starting
position and required width. The standalone buffer restrictions still apply.

### 5.5.4 Typed loopback sockets (preview)

Linux console programs can use the opt-in [loopback socket operations](LOOPBACK-SOCKETS.md)
to exchange byte buffers over TCP and UDP at bounded deadlines. Close handles explicitly.
No ordinary 2026 syntax or off-host networking changes.

### 5.6 Tables

```text
the price of "coffee" is 900.                   the table comes into being with its first entry
set the price of "tea" to 600.
say the price of "tea".
if the price of "juice" is unknown, say "no juice".     also is known
remove the price of "tea".
for every drink in the price, say drink and then the price of drink.
say the number of items in the price.
the scores of "Ana" are 95, 88 and 92.          values can be lists
add 1 to the count of "apples".                 a missing entry starts at zero
```

Reading a missing entry without `add` or `increase` is a runtime error: `There is no price of "milk".` Entries are kept in the order they were added.

### 5.7 Input

```text
ask "What is your name?" and remember the answer as name.
ask "How old are you?" and remember the answer as age.
```

The question is printed with a space at the end, and the answer is read to the end of the line. The type of the answer comes from how the name is used: if `age` is used in arithmetic it is a number, and for an answer that is not a number the program prints `Please type a whole number.` and asks again. Without such hints the answer is text. The end of the input is a runtime error. `ask` does not work in rules that answer messages or visitors.

### 5.8 Files

Copy raw bytes without adding a newline: `copy file "input.bin" to new file "part.bin" in blocks of 65536 bytes up to 100000 bytes.` Omit `up to 100000 bytes` to copy through EOF. The block size must be a whole number from 1 through 1048576; the optional limit is a nonnegative whole number (zero creates an empty file). Both paths are text. In a trusted local directory supporting hard links, a temporary file is closed before exclusive publication; an existing target, invalid size or transfer failure raises a file error. Compiled block copying is supported on POSIX hosts, not on Windows or WebAssembly; on those targets the operation raises a file error.

The optional [extended filesystem library](filesystem-tools/README.md) uses the existing Python
function ABI for slash-separated path joins, directory walks, metadata, copying, moving and atomic
replacement in explicitly caller-owned POSIX directory slots. It does not change ordinary writes or
the platform scope of the built-in file operations.


```text
read the file "notes.txt" into notes.
for every line in the lines of the file "notes.txt", say line.
write "first line" to the file "out.txt".       replaces the file
add "next line" to the file "out.txt".          adds to the end
if the file "out.txt" exists, say "found".
delete the file "out.txt".
```

- Paths are counted from the folder the program was started in.
- `write` and `add … to the file` add a line break if the text does not end with one. Parts are glued as when printing.
- A file that can't be read is a runtime error: `I can't read the file "x".` Deleting a file that does not exist does nothing.

### 5.9 Arguments and stopping

- `the arguments` is the list of texts given to the program: `plain run todo.eng add milk` or `./todo add milk`.
- `stop the program` (also `quit`) ends the program.

## 6. Your own commands and functions

### 6.1 A command

```text
to greet someone, say "Hi" and then someone and then "!".
greet "Ana".

to visit a place
  add 1 to visits.
  say "Visiting" and then the place.
that's all.
visit "Lisbon".
```

A definition starts with `to`. The values a command takes (its parameters) are the words after `a`, `an` or `some`, and `someone`, `somebody`, `something`. The other words are the fixed part of the phrase. A call is the same phrase with values in place of the parameters.

A command can have a one-word namespace in parentheses immediately after `to`. Put the same qualifier before a call to select that namespace:

```text
to (north) greet someone, say "North" and then someone.
to (south) greet someone, say "South" and then someone.
(south) greet "Ana".
```

This prints `South Ana`. A qualified call never falls back to another namespace. Without a qualifier, `greet "Ana".` works when just one command matches. With both definitions above it is ambiguous, and the compiler lists both headers and their line numbers. Namespaces here apply only to commands, not to values or functions returning a value.

### 6.2 A function

A definition `to find …` (also `to calculate`, `to compute`, `to get`, `to work out`) gives a function with a value. It is called like a noun, without the word `find`:

```text
to find the area of a width and a height, give back the width times the height.
say the area of 3 and 4.

to find the factorial of a number
  if the number is at most 1, give back 1.
  give back the number times the factorial of (the number minus 1).
that's all.

to find a number doubled, give back the number times 2.
say 21 doubled.                                 a function that starts with a parameter is written after the value
```

- `give back X` (also `return X`) gives back the value at once.
- `the result is X` sets the value given back at the end, if there was no `give back` before.
- A function that gives back nothing is a compile error.

### 6.3 Rules

- Commands and functions can be called before their definition and from themselves (recursion).
- Inside a definition its parameters are visible, its own names, and the shared names set above the definition. A new name inside a definition is its own.
- The types of parameters come from the body and the calls. If the body does not need a certain type, the function is generic: `to find the first of some things, give back item 1 of the things.` works with a list of numbers and with a list of books. For each set of types the compiler makes its own copy of the function, like templates in C++.
- A parameter named like a kind (`to describe a book`) has that kind.
- The first word of a definition must be your own word, not a word of the language: `to show …` is not allowed, because `show` already prints. The one exception is a part of an app's screens (9.7.4): `to show a shard tile for a shard`.
- If a call fits two phrases, it is an ambiguity error.

### 6.3.1 Your own adjectives

```text
a number is even if it mod 2 is 0.
a word is short if the number of letters in it is less than 4.
an animal is old if the age of the animal is more than 10.

if n is even, say "even".
say every w in words where w is short.
if rex is not old, say "young".
```

`a X is ADJ if <condition>` (also `when`) defines an adjective; the adjective is one word, and may have an article: `a text is an email if it matches the pattern "…"`, then `if x is an email`. In the condition the value is called by the word X or `it`. After that, `… is ADJ` and `… is not ADJ` work in any condition. An adjective for a kind works for its kinds too; versions for different kinds are chosen by the real kind, as with commands.

### 6.4 Kinds (your own types)

```text
a book has a title, an author and a year.
a weather has a temperature (decimal), a windspeed (decimal) and a code (number).
a report has a current weather (a weather) and some notes (a list of texts).

set dune to a new book with title "Dune", author "Frank Herbert" and year 1965.
say the title of dune.                          also dune's title
set the year of dune to 1966.
add 1 to the year of dune.
say dune.                                       → book (title: Dune, author: Frank Herbert, year: 1966)
```

- A kind is described with `a`, `an`, `every` or `each`, the kind's name and `has`. Fields are listed with commas and `and`; `some` before a field's name is dropped (`some notes` is the field `notes`).
- The types of fields come from use, as for names. A type can be written in brackets after a field: `number`, `decimal`, `exact number`, `text`, `yes/no`, a kind's name, `a list of …`, `a table of …`. A field named like a kind (`a weather has … and a place`, when there is a kind `place`) has that kind. A written type is needed when a field is only read, for example from JSON.
- Write `an order has an address (required text).` to require an explicit address in every `a new order` constructor, including constructors of derived kinds. Only omitted ordinary fields get defaults. This checks presence, not non-nullness; JSON decoding is unchanged. A valid existing type spelling takes precedence over the marker.
- `a new book` makes a thing whose omitted ordinary fields start at the zero of their type. After `with` come the first values: `with title "Dune" and year 1965`.
- `the title of dune` and `dune's title` are the same. If `X of Y` fits both a field and a table, it is an ambiguity error.
- `is` for things compares whether they are the same thing. `nothing` is an empty reference: `if the next of node is nothing`. Reading a field of `nothing` is the runtime error `There is no node here: it is nothing.`
- When printing, things inside things are shortened after three levels: `node (value: 1, next: node (...))`.

### 6.4.1 Kinds of kinds

```text
an animal has a name and an age.
a dog is a kind of animal that has a breed.
a cat is a kind of animal.
a cat has a mood.                               fields can be added in a sentence of their own

to describe an animal, say the name of the animal and then "is an animal.".
to describe a dog, say the name of the dog and then "is a" and then the breed of the dog.

set pets to (a new dog with name "Rex" and breed "beagle") and (a new cat with name "Tom").
for every pet in pets, describe pet.            → Rex is a beagle / Tom is an animal.
if pet is a cat, say the mood of (pet as a cat).
```

- `a X is a kind of Y` declares the kind X, which has all the fields of Y and then its own: `… that has A and B` (also `with`, `and has`) or a sentence `a X has …`. The order of declarations does not matter. `a shape is a kind of thing` declares a kind with no parent and no fields.
- A thing of kind X can go where a Y is expected: into a name, a list, a field, a command's value. If things of different kinds go into one place, its type is their nearest common kind (`dog` and `cat` → `animal`). If there is none, it is a compile error.
- A kind's field can't be named like a field of its parent.
- `X is a dog` / `X is not a dog` checks that a thing is a dog or a kind of dog. `nothing` is no kind.
- `X as a dog` gives the same thing as a dog, to read its fields. If it is not a dog, the program stops with the error `"pet" is a cat, not a dog.` For text, `as a dog` still reads JSON.
- Printing and JSON show the real kind of a thing: a dog in an animal name prints as `dog (…)`.

**Versions for different kinds.** Definitions with the same words that differ only in the kind of the value (`to describe an animal`, `to describe a dog`) are versions of one command or function. A call runs the version for the nearest kind the thing really is. So a kind with no fields of its own works as an interface:

```text
a shape is a kind of thing.
a circle is a kind of shape that has a radius (decimal).
a square is a kind of shape that has a side (decimal).
to find the area of a circle, give back pi times the radius of the circle squared.
to find the area of a square, give back the side of the square squared.
say the area of s for every s in shapes.
```

If there is no version for a kind, it is the runtime error `"find the area of a shape" has no version for the kind blob.` The versions of a function must give values of one type.

**Explicit contracts.** A contract checks one command or function at compile time.
For a single-word kind and operation, write `contract KIND requires OPERATION.` for a
command or add `returning number`, `returning decimal` or `returning text` for a function.
The parameter must be a single typed receiver. A function uses `OPERATION of a KIND`;
a command uses `OPERATION a KIND`. The result follows the existing field type rules
(`number` means a whole number). The declaration is a separate sentence, not a block.

```text
a shape is a kind of thing.
a square is a kind of shape that has a side (number).
a rectangle is a kind of shape that has a width (number) and a height (number).
contract shape requires area returning number.
to find the area of a square, give back the side of the square times the side of the square.
to find the area of a rectangle, give back the width of the rectangle times the height of the rectangle.
set shapes to (a new square with side 3) and (a new rectangle with width 4 and height 5).
for every s in shapes, say the area of s.
```

This prints `9` and `20`. Each declared descendant must have a matching version or inherit
one from a kind within the contract. If the named kind has no descendants, it needs its
own version. A root with descendants need not provide a fallback for a direct instance
of the root; existing runtime dispatch still applies. Adding `a triangle is a kind of shape.`
and `to find the area of a triangle, give back "large".` fails even without a call: the
diagnostic identifies the contract, the triangle version, and the incompatible text result.
For a command, `contract shape requires describe.` can be met by a single
`to describe a shape, say "shape".` inherited by both kinds. Contracts do not constrain
generic parameters or alter dispatch for undeclared operations.

**Constraints on generic functions.** A unary function with an untyped parameter can
require a declared function contract on that parameter or on each item of a list.
For example, after declaring the shape contract and its versions above:

```text
constraint combined requires shape area for items of figures.
to find the combined of some figures:
  set acc to 0.
  for every figure in figures, add the area of figure to acc.
  give back acc.
that's all.
set squares to (a new square with side 3) and (a new square with side 4).
say the combined of squares.
```

This prints `25`. A list of texts instead causes a compile error at the call: text does
not support the area operation on shape. For a single value use, for example,
`constraint copy requires shape area for figure.` The function's first word and
parameter must identify one definition. A constraint names one declared operation
on one kind, not a similarly named operation on an unrelated kind. The checker
uses the kind hierarchy and existing function versions, with no runtime check.
Functions without a constraint keep their ordinary type inference.

### 6.4.2 Values that may be nothing

A field can hold a value or nothing; its type is written with `or nothing`:

```text
a contact has a name, a phone (text or nothing) and an age (number or nothing).
set bob to a new contact with name "Bob" and age 41.
say the phone of bob.                                  → nothing
if the phone of bob is nothing, say "no phone".
say (the age of bob defaulting to 0) plus 1.           → 42
set the phone of bob to "555-01".
set the age of bob to nothing.
```

- Any type can be written so: `number`, `decimal`, `text`, `yes/no`, money, `a list of …`, `a table of …` (a thing of a kind can always be nothing). A field of such a type starts as `nothing`.
- A value of the type, or `nothing`, can be stored in it. A name that gets such a value holds a value or nothing too (`set phone to the phone of bob`), and so can be given plain values later.
- `X is nothing`, `X is something` (also `is not nothing`) check it.
- It can't be used where a plain value is needed (arithmetic, comparing, sorting, text work): that is a compile error. `X defaulting to Y` gives the value, or `Y` when it is nothing; `Y` has the plain type.
- It prints as the value or `nothing`; in JSON it is the value or `null`, and a missing or `null` key reads as `nothing`.
- Natively a whole number, decimal, yes/no or money value that may be nothing is kept in a small box; text, lists, tables and things are kept as they are.

### 6.4.3 One of several kinds

```text
a card has a number (text) and an amount (decimal).
a cash has an amount (decimal).
a transfer has an iban and an amount (decimal).
a payment is either a card, a cash or a transfer.

to describe a card, say "card ending" and then (letters 13 to 16 of the number of the card).
to describe a cash, say "cash".
to describe a transfer, say "transfer from" and then the iban of the transfer.
```

- `a payment is either a card, a cash or a transfer` (also `is one of`) makes `payment` a kind whose things are always one of the kinds named, each already described. Those kinds become kinds of `payment` (section 6.4.1), so a card, a cash or a transfer can stand where a payment is expected, and `if p is a card` and `p as a card` work.
- It is closed: no other kind can be a kind of `payment`, a kind named in it can't be a kind of anything else, and `a new payment` is a compile error (make one of the choices).
- A command or function with versions for the choices must have one for every choice, or one for `payment` itself: `There is no "describe a transfer", and a payment can be a transfer.` A program that compiles never meets a payment it can't handle.
- A one-of kind has no fields of its own; what is common is reached through the versions.

### 6.5 Functions as values

A function can be made right in an expression, kept in a name, a list, a table or a field, passed to another function and given back from one.

```text
set doubler to a function that turns x into x times 2.
set adder to a function that takes x and y and gives back x plus y.
say doubler applied to 21.                       → 42
say adder applied to 2 and 3.                    → 5

to find the filter of some things by a test
  give back every t in the things where the test applied to t.
that's all.
say the filter of scores by a function that turns s into s is at least 50.

to find the multiplier by a factor, give back a function that turns x into x times the factor.
set triple to the multiplier by 3.
```

- `a function that turns X into …` and `a function that takes X and Y and gives back …` make a function. The values it takes are single words separated by commas and `and`.
- The body is everything to the end of the sentence, or to the closing bracket if the function is in brackets. So a function that is called at once or listed with other values goes in brackets: `(a function that turns x into x plus 1) applied to 3`.
- `F applied to A`, `F applied to A and B` (also `called with`) calls a function. The last value is read short, as after `of`: `f applied to x plus 1` means `(f applied to x) plus 1`.
- Names from outside that the body uses are copied when the function is made. If such a name is set again later, the function does not see it. Lists, tables and things are copied by reference, as everywhere.
- The body is one value, without commands. A function value changes nothing; it only works out its result.
- The types of the values and the result come from use. One function value works with one set of types; for different types make two functions, or a generic function with `to find …`.
- `say f` prints `function`. `is` compares whether it is the same function. In JSON a function is written as `null`.
- Calling a function that has not been given a value (for example an empty field of a thing) is the runtime error `"the check of e" holds no function yet.`

## 7. Modules

```text
use "shapes.eng".
```

Brings in the definitions and sentences of another file. The path is counted from the folder of the current file. Each file is brought in once; loops of `use` are safe. Error messages name the file where the error is.

### Explicit exports in function files

A local file can opt into explicit exports. In `math.eng`:

```text
use export score.
use private bonus.
to find bonus of a number, give back the number plus 1.
to find score of a number, give back bonus of the number.
```

In the calling file:

```text
use "math.eng" only score as points.
say points of 41.
```

This prints `42`. The caller can use `points of`, not `score of` or `bonus of`. The implementation still sees its own helper. `explain` shows the resolved function name. Leave off `as points` to keep the original word. Repeat the import to select another name. A plain `use "math.eng".` imports all exported functions into that file, without re-exporting them.

Either visibility declaration opts the defining file in. Unlisted functions are then private. Each function must start with a unique word after the value marker, such as `score` after `to find`. An alias changes that word alone. These declarations cover prefix functions only, not commands, postfix functions, kinds or global data. They do not isolate top-level side effects. Selective imports require a local file with explicit exports. A locked registry entry loaded by name
may also declare prefix functions and ordinary unnamespaced commands with a unique first word.
For example, `use export record.` exposes `to record a number, say the number.` as the statement
`record 7.` in the importing file. The definition's own file can call its private commands;
other files cannot, including sibling files that did not import the package. Local modules still
support only prefix functions; package command aliases, dispatch families, parts and postfix functions
are not introduced by this rule. A command template in an explicit package may refer only to an
exported command (the alternate phrase itself is not another documentation entry).
Direct address imports and relative URL imports cannot opt in. Files without visibility declarations
retain the existing shared behavior.

### 7.1 Packages by address

```text
use "https://example.com/lib/geometry.eng".
```

- A file can be brought in by its address `https://…` (for trying things on your own computer also `http://127.0.0.1…` and `http://localhost…`). The address must lead to a `.eng` file, without `?`, `#`, `..` or empty parts of the path.
- The compiler never goes to the network. `plain get program.eng` downloads every file the program brings in by address, and what those bring in (a relative `use` inside a downloaded file is counted from its address), into the folder `plain-packages/<host>/<path>` next to the program, and writes the SHA-256 of each file into `plain.lock`.
- On GNU/Linux, `plain get --locked program.eng` (also `plain get program.eng --locked`) restores a missing
  `plain-packages` directory using only the reachable addresses and SHA-256 digests in the existing
  `plain.lock`. It never asks the registry or rewrites the lock. If the lock is missing or incompatible,
  a fetched digest differs, or the cache directory already exists, the restore fails. Checked content
  is staged before publication; this command does not repair an existing cache.
- When building, each downloaded file is checked against `plain.lock`. If a file is missing: `The package "…" is not downloaded yet. Run: plain get program.eng`. If a file has changed: `The package "…" is not the one recorded in plain.lock.` So a program with its `plain.lock` builds the same on any computer.
- Keep `plain.lock` with the program; `plain-packages/` can be kept or downloaded again.

#### Alternate command phrases from locked packages

A package file can offer an extra spelling of its own command:

```text
use template "welcome someone" for "greet someone".
to greet someone, say "Hi" and then someone.
```

After a direct `use` of that locked package by address or name, `welcome "Ana".` prints `Hi Ana`. The alternative belongs to the importing file only. A sibling file does not gain that phrase, and no word is added to the edition's dictionary. Ordinary package commands keep their existing behavior. A missing or changed cached package fails the normal lock check.

Both phrases are command headers without `to`, written with letters and spaces. Keep the same parameter names in the same order. The target must be one ordinary command in that package file, not a function, part or dispatch family. The compiler checks the original command's argument types and reports the original name in `explain`. Two imported templates with the same normalized words and slot positions conflict, even if their parameter names differ. Other competing interpretations are checked at the call.

### 7.2 The registry: packages by name and version

`plain docs PACKAGE X.Y.Z` produces versioned API JSON for an exactly pinned named package.
It includes the exported prefix functions and commands, their literal call phrases, ordered
parameter types, result type (or `no value (command)`), contiguous preceding comments, and checked
caller sentences from `Example:` comments. Examples are checked with the exact version import
and matching lock, not run; any invalid example prevents the document from being emitted.


```text
use the package "geometry" version "1.2".
use the package "colours".
```

- A registry is a JSON index: `{"packages": {"geometry": {"description": "…", "versions": {"1.2.0": {"url": "https://…/geometry.eng", "sha256": "…"}}}}}`. The default index is `registry/index.json` on the release repository’s main branch. Set `PLAIN_REGISTRY` to use a different index or to configure a checkout without a release repository.
- Versions are dotted decimal numbers. `version "1.2"` requires the prefix `1.2`, `version "1"`
  the prefix `1`, and omitting the version accepts any version. All reachable imports of the same
  name must agree on one version. For example, `1` and `1.2` can share the newest viable `1.2.x`;
  `1` and `2` cannot, and the error shows the import chains.
- `plain get` tries candidates newest first, with package names considered in alphabetical order.
  It checks the SHA-256 listed by the registry before following a selected package's imports.
  If a candidate's dependencies cannot agree, it tries the next candidate. A download, checksum
  or malformed-source failure is not a reason to silently downgrade. Only the resulting reachable
  graph is installed and recorded under `names` and `packages` in `plain.lock`.
- Resolution and checks happen before the cache or lock are changed; an ordinary installation
  error restores the previous cache. Do not run concurrent installers in the same project.
  A regular `get` resolves afresh; use `get --locked` to restore the exact versions and digests
  already recorded. Compiling always reads only the lock, not the registry.
- `plain search WORD` lists the packages whose name or description has the word, with their newest version.
- With the [local ownership registry](registry/README.md#organization-private-packages-local-registry),
  an organization read grant permits searching and ordinary `plain get` for that organization's private
  releases. Set `PLAIN_REGISTRY_READ_SCOPE` to the exact configured `PLAIN_REGISTRY` index URL
  and provide `PLAIN_REGISTRY_READ_TOKEN` in the environment. Reader credentials never confer publish
  rights, follow redirects or appear in `plain.lock`; lockfiles and installed sources may contain
  private package metadata and content. Compilation continues to use local files only.
- The default registry is the folder `registry/` of the language's repository, with the starter packages `stats`, `geometry`, `validate`, `csv`, `calendar` and `collections` (`registry/README.md`).
- `python3 tools/registry_catalog.py NEW_DIRECTORY` builds a portable
  [static starter-package catalog](registry/README.md#static-catalog). Its
  version pages have exact-version examples and links to the license texts.
- Explicit local uploads use `plain publish FILE --name N --version V --upload-local LOOPBACK_INDEX_URL`; see [the local owner registry](registry/README.md#self-service-publication-to-the-local-owner-registry). The ordinary `--url` form still prints index JSON only.
- Publishing is a change to the index: put the file online (for example in a Git repository, at an address with the version in it) and run `plain publish geometry.eng --name geometry --version 1.2.0 --url https://…/geometry.eng`, which prints the entry with its SHA-256 to add to the index.

- The local test registry in `tools/registry_owners.py` can require operator-verified publisher identities,
  scoped collaborator invitations, explicit acceptance, and revocation for that registry's writes. Legacy names
  are reserved on import and assigned to verified publishers by the operator. Version contents and checksums
  remain immutable, and the read-only loopback index uses the same format and lock rules.

For local maintenance, the [package compatibility report](registry/PACKAGE-COMPAT.md)
compares standalone module call signatures and known callers using both
edition-2026 compilers. It does not change language or package resolution.

#### 7.2.1 Offline dependency advisories

`plain audit FILE --advisories LOCAL.json [--json]` compares named package versions in the adjacent
2026 `plain.lock` with an explicitly supplied local advisory snapshot. It follows authored imports
through local files and digest-checked package files already in `plain-packages/`. Each matching
advisory reports one shortest dependency path (first in source order on ties), the affected locked
version, and the fixed version reported by the snapshot. It does not download anything, check whether
the fix has been installed or is compatible, or change the lock. Run `plain get FILE` explicitly to
refresh package selections when ready, and rerun audit.

Schema 1 is a JSON object with integer `schema: 1` and an `advisories` array. Each row has exactly
`id`, `package`, `affected_versions` (a nonempty array of distinct exact registry version strings), and
`fixed_version` (an exact version not in that affected list). Advisory IDs are unique. IDs and package
names start with an ASCII letter or digit and contain up to 128 ASCII letters, digits, hyphens and
underscores. Versions have one to eight numeric components of one to nine digits each. Duplicate JSON
keys, malformed inputs, unresolved imports, inconsistent locks and URL-only packages mean the audit is
incomplete, not clean. A URL-only import has no version identity to compare against the snapshot.
Inputs are limited to 4 MiB each, sources to 32 MiB total, and traversal to 4,096 sources and a
64-step path (including the main file). Run from a stable, trusted local checkout. This command does
not authenticate the snapshot or prove absence of vulnerabilities.

Exit status: 0 no matches; 1 advisories matched; 2 audit could not complete. JSON output has
`ok`, `status` (`clean`, `affected`, or `error`) and either `findings` or an error `message`.
Each finding has `id`, `package`, `version`, `path`, and `fixed_version`.

## 8. Comparisons

| Meaning | Forms |
|---|---|
| equal | `is`, `equals`, `is equal to`, `=` |
| not equal | `is not`, `are not`, `isn't`, `does not equal`, `is different from`, `!=` |
| more | `is more than`, `is greater than`, `is bigger than`, `is larger than`, `is higher than`, `is above`, `is over`, `exceeds`, `>` |
| less | `is less than`, `is smaller than`, `is fewer than`, `is lower than`, `is below`, `is under`, `<` |
| at least | `is at least`, `is not less than`, `>=` |
| at most | `is at most`, `is no greater than`, `is not more than`, `<=` |
| contains | `contains`, `contain`, `includes` (text, a list, a table by key) |
| starts with | `starts with`, `begins with` |
| password | `matches the password hash` (section 9.7.1) |
| pattern | `matches the pattern`, `contains a match for the pattern` (section 3.6.1) |

- Whole, decimal and exact numbers can be compared with each other, except decimal with exact. Texts are compared by letter codes.
- `is` for text is exact and minds the case. `contains` and `starts with` for text don't mind the case.
- Conditions are joined with `and`, `or`, `not`; `and` binds tighter than `or`. The parts are worked out left to right and only until the result is clear: in `if the price of x is known and the price of x is more than 5` the second part is not worked out when there is no entry.
- A yes/no name is a condition by itself: `if ready, …`.

## 9. Answering messages (Telegram)

A program answers Telegram messages when it has at least one rule `when someone sends …`.

### 9.1 Order of work

1. Sentences outside rules run once at the start, from top to bottom.
2. If there is `remember everything in "file.json"`, the memory is loaded from the file.
3. Messages are received by long polling.
4. For each text message the rules are checked from the top; the first one that fits runs.
5. After each message the memory is saved to the file, if saving is on.

Messages without text (photos, stickers, voice) are skipped.

### 9.2 Rules

| Written | Fits when the message… |
|---|---|
| `when someone sends "/start"` | is the text, not minding case or spaces at the ends |
| `when someone sends "hi", "hello" or "hey"` | is any of them |
| `when someone sends a number` | is a whole number |
| `when someone sends a message that contains "price"` | contains the text, not minding case |
| `when someone sends a message that starts with "/buy"` | starts with the text |
| `when someone sends anything` | any message (also `anything else`, `something`, `a message`) |

The start of a rule may also be `when somebody sends`, `when anyone sends`, `when someone writes`, `when someone types`, `when someone says`, `when someone presses`, `when user sends`, `when they send`.

### 9.3 The message and the sender

| Written | Type | Value |
|---|---|---|
| `the message`, `their message`, `what they sent` | text | the text of the message |
| `their name`, `their first name` | text | the sender's name from their profile |
| `the number they sent` | whole number | the message as a number, or 0 |

### 9.4 Memory

- Names with `their` (`their score`, `their tasks`) are kept for each chat separately. They exist from the start of the program and are the zero of their type for a new person.
- Names without `their` are shared by everyone.
- `remember everything in "bot-memory.json".` saves the shared names and all `their …` to a JSON file after each message and loads them at the start. Without it, memory lasts while the program runs. The file is the same for `engc.py run` and for a built program.

### 9.5 Replying

```text
reply "Thanks!".
reply "Hi" and then their name and then "!".
reply "Pick one" with buttons "Yes", "No" and "Maybe".
```

Verbs: `reply`, `answer`, `respond`, `reply with`, `answer with`, `respond with`, `send back`. Buttons are shown as a keyboard under the input field, three in a row; pressing one comes as an ordinary message with the button's text.

`reply`, `the message`, `their name`, `the number they sent` and `their …` names are allowed only inside rules and inside your own commands called from rules. The compiler checks this along every chain of calls.

### 9.6 Environment variables

| Variable | What for |
|---|---|
| `TELEGRAM_BOT_TOKEN` | the token from @BotFather; required |
| `TELEGRAM_API_URL` | the Bot API address, by default `https://api.telegram.org` |
| `PLAIN_BOT_EXIT_WHEN_IDLE` | stop when there are no new messages; for tests |

## 9.7 Sites

A program is a site when it has rules `when someone opens "/path"` (GET) or `when someone posts to "/path"` (POST). A whole example is `examples/web/notes.eng`.

```text
when someone opens "/"
  reply the file "page.html" filled with values.
that's all.

when someone posts to "/add"
  run the query "insert into notes (text) values (?)" on "notes.db" with the form field "text".
  add 1 to their added.
  go to "/".
that's all.

when someone opens "/notes/{id}"
  reply "Note number" and then the form field "id".
that's all.
```

- Rules are checked from the top; the first whose method and path fit runs. A part of the path in braces (`{id}`) fits any word and is a form field. If no rule fits, the answer is 404 `Not found`.
- `reply …` adds text to the answer; several `reply` are joined with line breaks. The type of the answer comes from its first character: `<` is HTML, `{` or `[` is JSON, anything else plain text.
- `go to "/path"` (also `redirect to`) answers with a 303 redirect.
- `reply with status 202.` sets the response status independently of its body. Statuses are literal whole
  numbers from 200 to 599. Use `go to` for 303. Responses with 204 or 304 carry an empty body.
- `the form field "name"` is the value from the query string, the form that was sent or the path; empty text if there is none. `the request path` is the path of the request.
- `the body of the request` reads the original body as text. Read its JSON with the JSON path operations
  in section 11.2. `the header "X-Request-Id"` reads a request header without regard to the name's case.
  It returns empty text for an absent or repeated header.
- App forms and forms built with `a form sending to …` carry a token bound to the current visitor cookie.
  A matching POST without the token receives HTTP 403. Custom HTTP clients can read `X-Plain-CSRF` from a
  response and send it with a POST using the same cookies. In a hand-written HTML form, put
  `the form token` in a hidden field named `_csrf`. This expression is available only inside a site or app
  request. Signed POST rules check their signature in its place.
- Sites cap request bodies at 16 MB, concurrent connections at 256, and requests from a client at 30 per
  second with a burst of 120. A rate-limited request returns 429 and `Retry-After: 1`.
- Responses disable MIME sniffing, framing and caching, set a referrer and permissions policy, and apply a
  content security policy. Plain's inline app styles and scripts carry a nonce that changes with each response.
- `their …` is memory of each visitor: on the first visit they get the cookie `plain_id`. `remember everything in "site.json"` saves the memory to disk, as above.
- A runtime error in a rule does not stop the site: the visitor gets 500 `Something went wrong: …`, and the message with its line goes to stderr.
- `x as html` (also `escaped for html`) replaces `& < > " '` with HTML entities. `text filled with values` puts the value of `name` from a table, already escaped for HTML, in place of `{{name}}`; unknown names stay as they are.
- Many requests are received and answered at the same time, each in its own thread, so a slow or stalled visitor holds up no one (a visitor gets 15 seconds to send a request).
- In a built program the rules run at the same time too, on as many threads as the computer has cores (2 to 64; the `PLAIN_WEB_THREADS` setting gives another number). Nothing is written for it: the compiler reads what each rule may change and the rule waits for what it needs. A rule that changes what visitors share (a name set outside the rules, a list or table it changes in place, a file) runs alone. A rule that only reads what they share, or changes only the visitor's own values (`their …`), runs beside the others. One visitor's requests are worked on one at a time. So a rule never sees another rule's half-done change, and what the site does is what it would do one rule after another. A name that each rule sets before it reads it is the request's own, so rules never share it. Queries to a database wait for each other's writes (up to 10 seconds). The reference interpreter (`engc.py run`) runs them one after another.
- Slow work inside a rule can use `at the same time` (5.5.1) and `in the background` (5.5.2).
- The port comes from the environment variable `PORT`, by default 8080. A program can't have both site rules and message rules.

Write `the app uses HTTPS with the certificate "cert.pem" and the key "key.pem".` once, outside screens and
rules. A plain site can use `the site uses HTTPS` with the same endings. The paths are relative to the
working directory. The program loads the certificate chain and matching private key before accepting
requests. Native programs need the OpenSSL shared library at runtime. A missing library or invalid
certificate or key stops startup with an `https` error.

The configured port speaks TLS 1.2 or later and redirects plain HTTP requests on that port with status 308.
The redirect uses `https://localhost:PORT` by default. Set `PLAIN_PUBLIC_ORIGIN` to the public HTTPS origin
such as `https://notes.example.com` or `https://notes.example.com:8443`. The origin contains only a hostname
and optional port. HTTPS responses carry HSTS for one year and mark the visitor cookie `Secure`.

#### Operating a site

- Sites write a line on stdout for each answered request, with method, path, status, elapsed milliseconds
  and source line of the matched rule. Line 0 identifies a runtime response. Paths omit the query string.
  Body content and request headers are excluded. The `PLAIN_LOG_LEVEL` setting accepts `debug`, `info`,
  `warn`, `error` and `off`, with `info` as the default. Responses in the 400s log at `warn`, responses in
  the 500s at `error` and other responses at `info`. `PLAIN_LOG_FORMAT=json` selects JSON lines, with
  readable single-line text as the default. A `say` inside an HTTP rule or scheduled job logs at `info`.
- Linux operators can opt into the private [OpenTelemetry file capture](LOCAL-TRACING.md) with
  `PLAIN_TRACE_FILE`. Fixed operation names, timings and span IDs relate a request to supported
  database operations and background work without recording request data. No new language syntax
  or network exporter is introduced.
- `GET /health` responds with 200 and `ok` while the site is ready. It probes the first 64 distinct SQLite
  files opened by the program, in read-only mode. It responds with 503 and `Database unavailable.` when
  a probe fails. Temporary databases and in-memory databases are excluded.
- `GET /metrics` serves Prometheus counters for responses by rule line and status, a request duration
  histogram, job runs and failures, and gauges for live connections and busy rule threads. The
  `plain_background_queue_length` gauge and `plain_background_rejections_total` counter report waiting
  jobs and rejected submissions since startup. Both are zero in the eager interpreter. By default only
  loopback clients can read it. When `PLAIN_METRICS_TOKEN` is set, requests need an
  `Authorization: Bearer <token>` header. Unauthenticated requests see 404. With a reverse proxy on the
  same host, configure a token or keep `/metrics` outside its public routes.
- SIGTERM and SIGINT stop admission, finish active requests and jobs, close live connections, save the
  app's memory and exit successfully. `plain run` forwards those signals to the native site.

A signed webhook declares how to check its request before running its rule.

```text
when someone posts to "/hooks/orders" verifying the signature in "X-Signature" with the setting "WEBHOOK_KEY"
  set payload to the body of the request.
  reply with status 202.
  reply the text at the path "event" in payload.
that's all.
```

The header is `sha256=` followed by 64 lowercase hexadecimal digits of the HMAC-SHA256 of the exact request
bytes. The key is text or a setting. An empty text key, malformed, absent or repeated header, or mismatch returns HTTP 403
`Invalid request signature.` without running the rule. The digest comparison takes constant time for
well-formed signatures. Providers that sign a timestamp or another payload format need a separate integration.

### 9.7.1 Accounts and passwords

```text
run the query "insert into people (name, hash) values (?, ?)" on db with name and password hashed as a password.
if the form field "password" matches the password hash stored hash, set their user to name.
```

- `x hashed as a password` gives text like `pbkdf2-sha256$600000$<salt>$<key>`: PBKDF2-HMAC-SHA256 with 600,000 rounds and a random 16-byte salt from the system's secure source. Keep only this text, never the password.
- `p matches the password hash h` (also `matches the hash`) is a yes/no condition. The comparison takes the same time whatever the difference is. Text that is not such a hash matches nothing. A hash made by a native program is checked by the interpreter and the other way round.
- Visitor ids in the `plain_id` cookie come from the system's secure random source (62 bits), and the cookie is `HttpOnly` and `SameSite=Lax`. A signed-in visitor is simply `their user` (any name of your own) set after the password matched; `examples/web/accounts.eng` shows sign up, sign in and sign out.
- `start a new visit.` in a rule moves the visitor's values (`their …`) to a new id and gives them the new cookie: do it after signing in or out, so a cookie someone saw or planted before is worth nothing. An app with accounts does it by itself.

The separately enabled [native account factors preview](ACCOUNT-MFA-PREVIEW.md) uses a dedicated
account database and checks the second factor before granting access to protected routes. It does
not change these default password rules or the language vocabulary.

### 9.7.2 Pages built from sentences

```text
reply a page titled "To do" with a heading saying "To do"
  and then a list showing texts
  and then (a form sending to "/add" with a text field named "task" and then a button saying "Add")
  and then a link saying "Clear the list" to "/clear".
```

| Sentence | HTML |
|---|---|
| `a page titled T with …` | a whole page: `<title>`, a style that reads well on phones and desktops (light and dark), the viewport for phones and a link to the app manifest |
| `a heading saying T` | `<h1>T</h1>` |
| `a paragraph saying T` | `<p>T</p>` |
| `a list showing L` | `<ul>` with one `<li>` per item, printed as `say` prints it |
| `a link saying T to U` | `<a href="U">T</a>` |
| `a form sending to U with …` (also `posting to`) | `<form method="post" action="U">…</form>` |
| `a text field named N`, `a password field named N` | a labelled input; its value arrives as `the form field "N"` |
| `a button saying T` | a button that sends the form |

- Every text and address put into these parts is escaped for HTML, so a visitor's text can't change the page. The parts are text and are glued with `and then`.
- What comes after `with` runs to the end of the sentence or the closing bracket, like the body of a function value: put a form in brackets when something follows it.
- A site serves `/manifest.webmanifest` and `/icon.svg` itself (unless a rule answers them), so on a phone "Add to Home Screen" opens it like an app, named after the program's file (an app's own name, 9.7.4). Native mobile apps are not made.
- `examples/web/todo.eng` is a to-do app built this way.

### 9.7.3 Files from a folder

```text
serve the files in the folder "public".
```

- A GET request that no rule answers is answered with the file at that path in the folder (`/css/look.css` is `public/css/look.css`), if there is one; a path that ends in `/` or names a folder gets its `index.html`. The folder is found from where the program runs.
- The type of the answer comes from the extension: `html`, `css`, `js`, `json`, `txt`, `svg`, `png`, `jpg`, `gif`, `webp`, `avif`, `ico`, `woff`, `woff2`, `ttf`, `otf`, `pdf`, `mp3`, `mp4`, `webm`, `wasm`, `xml` and others are known; any other file is `application/octet-stream`. Files are sent byte for byte, so pictures and fonts arrive whole.
- Never served: names that start with a dot (and anything inside such a folder), paths with `..`, `\` or an empty part, links that lead out of the folder, files over 64 MB, and requests other than GET. These get 404.
- It works only in a site (a program with rules); anywhere else it is a compile error.

### 9.7.4 Apps

An optional [offline notes reference app](examples/apps/offline/README.md) opts in a bounded,
visitor-facing text collection through a static service-worker shell and an authenticated,
checked endpoint. It queues permitted text per tab and account, retries the same operation ID after a lost
acknowledgement, requires an explicit choice for revision conflicts, and fails closed on account changes.
Only public shell files are cached by the worker. Arbitrary app actions and sensitive data are not eligible;
this is not an automatic offline mode for Plain applications.


An app is described the way a product is: what it is called, how it looks, its screens, what is on them and what a tap does. A program with at least one screen is an app; `examples/apps/fitness.eng`, `examples/apps/tip.eng` and `examples/apps/stratus.eng` (a console for computers) are whole apps.

```text
the app is called "Fit".
the app uses a dark theme with the accent color neon green.
the navigation bar has "Dashboard" and "Add Workout".

when someone opens the app
  set their goal to 2000.
that's all.

on the "Dashboard" screen
  show a heading "Welcome back".
  show a progress ring of their burned out of their goal with the label "kcal burned today".
that's all.

on the "Add Workout" screen
  show a number box "Calories Burned" as their burn.
  show a button "Save Workout".
that's all.

when someone taps "Save Workout"
  add their burn to their burned.
  show a popup "Workout saved".
  go to the "Dashboard" screen.
that's all.
```

The app as a whole (at the top level, anywhere in the program):

| Sentence | Meaning |
|---|---|
| `the app is called "Fit".` | the name in the title of every screen, in the manifest and on the icon of the home screen (else the file's name) |
| `the app uses a dark theme.`, `… a light theme.` | the colors of the background, text and cards; light if not said |
| `… with the accent color neon green.`, `the app uses the accent color violet.` | the color of buttons, rings, charts, the chosen screen and popups: `neon green`, `green`, `emerald`, `mint`, `lime`, `teal`, `cyan`, `sky`, `blue` (the default), `navy`, `indigo`, `violet`, `purple`, `fuchsia`, `pink`, `rose`, `coral`, `red`, `crimson`, `orange`, `amber`, `yellow`, `slate`, `gray`, `black`, `white`, or any color written like `"#22c55e"`; text on it is black or white, whichever reads better. A color it doesn't know gets the nearest (`electric violett`: "Did you mean violet?") |
| `the app uses glass cards.` (`outlined`, `flat`) | how cards, stats, charts and tables look: glass is see-through and blurred over a glow of the accent color, outlined has only a line, flat only a fill; else raised, with a line and a light shadow |
| `the app uses a compact layout.` (`spacious`) | less room between and inside the parts, for screens full of data (or more) |
| `the app uses sharp corners.` | small corners instead of round ones |
| `the app uses the font "Inter".`, `… a serif font.` (`monospace`, `rounded`) | the font of all text; a named font must be on the visitor's device or in your style (`@font-face` in a served CSS file), else the system font is used |
| `the app uses the style "look.css".` | a stylesheet of your own, linked after the built-in style so it wins; a name without `/` or `http` is a file in the served folder (9.7.3) |
| `the navigation bar has "Dashboard", "Add Workout" and "Analytics".` | the screens to go between: a bar at the bottom on a phone or tablet, a sidebar on the left (with the app's name) on a computer; the screen shown is marked. A screen may have an icon: `"Dashboard" with the icon "dashboard"` (over its name on a phone, before it on a computer) |
| `a badge saying "Healthy" is green, "Rebalancing" is amber and "Degraded" is red.` | the color of a badge showing each of these words (any color an accent can be); other words get a gray one |
| `the app uses the full width.` | on a computer the screens fill the width beside the sidebar, for wide tables and dashboards (else up to 1040 pixels) |

### Browser localization of app text

An app can opt into a browser translation catalog through its own stylesheet (served with
`the app uses the style "look.css".`). Set `:root { --plain-catalog: "/messages.json"; }`;
the URL must be a same-origin absolute path to a served JSON file, without a query or redirect.
The catalog has `en` and `ru` objects, each keyed by message name. English is the initial and
fallback language; the visitor can choose Russian or English in the language control. The
choice is kept per browser and catalog path. Apps without a catalog do not show the control.

Set `--plain-message: save` on the element whose single direct text node should be replaced,
such as `button[formaction="/tap/save"]`. The catalog value is a string; a missing value
falls back to English, then to the text returned by the Plain program. Translations are text,
not markup, and never change a button's action. Apply these properties to leaf text targets,
not containers. Targets can be headings, paragraphs, inline text, chart captions, links
or buttons inside the main screen, or links in the navigation bar.

For a nonnegative integer source value, `--plain-format: count` and a message name select a
plural object. Its keys are the locale plural categories (for example, Russian `one`,
`few`, `many`, `other`); `{count}` inserts a formatted number. A missing category
tries `other`, then tries the English object with the English category. For
`--plain-format: number` the source is a plain decimal; for `--plain-format: date` the
source is a calendar date written as `YYYY-MM-DD`, formatted in UTC without changing the
day. These formats use the browser's locale data for en-US or ru-RU. Invalid values and
unavailable catalogs leave the authored text intact. Without JavaScript the app keeps
its authored text and actions; the catalog does not translate compiler messages or change
the values sent by forms.

See `examples/apps/localized-orders.eng`, its stylesheet and catalog in
`examples/apps/public`.

Screens and taps:

- `on the "Dashboard" screen … that's all.` is a screen. Its address is its name in lowercase with every run of other characters made `-`: `/dashboard`, `/add-workout`. Two screens can't have one name or one address. `/` goes to the first screen written.
- Inside a screen, the sentences run from the top each time it is shown, so the screen always shows the values as they are now. Sentences that show nothing (`set`, `if`, `for every`, …) work as anywhere else.
- `when someone opens the app … that's all.` runs once for each visitor, before their first screen: the place to give `their …` values to start with.
- `when someone taps "Save Workout" … that's all.` runs when the button is pressed (also `presses`, `clicks`). First the boxes and choices of the screen the button is on are read into their names; then the sentences run; then the next screen is shown: the one named by `go to the "X" screen`, or else the same screen again.
- `show a button "Save Workout" sending "save".` displays the first text and uses the second to find `when someone taps "save".` The action keeps its address when the display text changes. The display text may also be worked out from values on the screen.
- `show a popup "…"` in a tap (or in `when someone opens the app`) shows the text on the next screen, once.
- `ask "Delete every shard?" first.` as the first sentence of a tap asks the question before the tap is sent: a dialog with the question, Cancel and the button's words; only the second sends it. The question may be made of values (`ask "Delete " and then the number of items in their shards and then " shards?" first.`); it is worked out when the screen is shown.
- `their …` is the memory of each visitor (9.7): their own workouts, their own goal. `remember everything in "app.json".` keeps it between runs.
- `the app keeps shards.` (also `the app keeps shards and alerts.`) is a list the whole app shares: every visitor sees
  the same shards and each other's changes, written `the shards` (`for every shard in the shards`, `add … to the
  shards`, `on the "Shard" screen for a shard in the shards by its code`). It is empty at first; sentences outside the
  screens and taps run once when the app starts, so they can fill it. The kind of its things comes from use, and
  `remember everything in "app.json".` keeps it between runs too. Rules run one at a time, so two visitors' taps never
  change it at once. `their shards` in an app that keeps shards is an error: a name is either each visitor's or the
  app's.
- `the app keeps shards in the database "ops.db".` (or `in a database`, which is `"app.db"`) keeps them in SQLite by
  themselves, with no SQL to write: a table `shards` with a row for each shard and a column for each field of the kind
  `shard` (the list's name without its `s`: `boxes` are `box`, `entries` `entry`; the kind must be described). When the
  app starts, the sentences outside screens and taps run first; then, if the table has rows, they become the shards
  (the first shards the program made are written only into a new table). When a screen or a tap ends, only what
  changed is written, in one transaction: a shard added gets a new row, one taken out loses its row, a changed one is
  updated in its own row (its `_id` stays). Migrations come by themselves: a field the kind gains becomes a new column
  (the old rows read it as empty: `""`, `0`, nothing); a field the kind loses keeps its column and values. Texts and
  numbers are kept as SQLite values; yes/no, lists and things inside things as JSON. Two columns are the table's own:
  `_id` and `_order` (the shard's place in the list). Other programs can read the table with SQL; `remember everything`
  leaves these lists to the database. The same declaration with a
  [PostgreSQL URI](POSTGRESQL.md) stores an ordered JSONB row per collection
  entry instead of SQLite field columns.
- `the app has accounts.` (or `the app has accounts with the roles "admin" and "member".`, and `in the database
  "app.db"` at the end to keep them there) gives the app accounts: people sign up with an email and a password and sign
  in and out. It adds what `runtime/accounts.eng` says, which is Plain too: a kind `account` (an email, a password hash
  and a role), the list `the accounts` the app keeps, the screens "Sign in" (also "Sign out" while signed in) and
  "Sign up", and their taps. Put them in the navigation bar or link to them like any screen.
  - `their email` is the signed-in visitor's email (`""` when no one is), and `their role` their role. Both are worked
    out again at the start of every screen and tap, so a role changed on an admin's screen (`show a choice "Role" of
    "admin" and "member" as the role of the account` on a screen for one account) counts at once, and a removed account
    is signed out.
  - The opt-in native [OpenID Connect preview](docs/oidc-preview.md) uses a configured provider and a
    separate local role binding; it does not change the ordinary password-account rules or 2026 syntax.
  - The first account gets the first role named; every later one gets the last (without roles every account is a
    "member"). Emails are kept trimmed and in lowercase; a password needs 8 to 200 letters and only its hash is kept
    (PBKDF2-SHA256, 600 000 rounds, a random salt). A wrong email and a wrong password get the same message after the
    same work. Signing in, up or out starts a new visit (`start a new visit.`: the visitor's values move to a new cookie),
    so a cookie someone saw before is worth nothing.
  - The built-in sign-in tap allows five attempts per normalized email in a five-minute window. A successful
    sign-in clears the count. Further attempts see the same generic failure message until the window ends.
    The site tracks at most 1,024 active windows and temporarily refuses new windows when those slots are full.
    It writes one JSON line to stderr for each sign-in result, with UTC time, email, peer address and
    `success`, `failure` or `locked`. Keep access to these logs restricted.
  - `only someone signed in can open the "Notes" screen.` and `only someone whose role is "admin" can open the "Admin"
    screen.` (also `whose role is "admin" or "owner"`) guard a screen: someone not signed in goes to the "Sign in"
    screen and comes back to it after signing in; a role that may not gets a page that says so (status 403).
    `only someone whose role is "admin" can tap "Clear".` guards a tap the same way, and its button is shown only to
    those who may tap it. Every rule checks again in the program, whatever a browser sends.
  - The compiler checks: who can open a screen said once, for a screen and a button that exist and roles the app has,
    outside screens and taps, and only in an app with accounts.
- Opt in with `the app has accounts with email links.` to add the **Email links** screen, email confirmation,
  and password recovery. Ordinary `the app has accounts.` is unchanged. Optional roles can follow the opt-in, for example `the app has accounts with email links with the roles "admin" and "member".`
  Set `PLAIN_PUBLIC_ORIGIN` to the app's trusted HTTPS origin; the app never uses a request Host header to make a link.
  It uses `SMTP_URL` and `SMTP_FROM` as usual. Registration only reserves an email; the confirmation
  form chooses its first password. Until confirmation, nobody can sign in to that account. The first
  confirmed account gets the first configured role. This opt-in is for an in-memory app with no stored
  lists or memory persistence. It cannot be combined with OIDC, owner-bound or workspace record routes, or WebSocket rooms.
  Reserve account/identity state for the built-in rules; use the ordinary sign-in/role guards.
  - **Send confirmation** issues a confirmation link for an unconfirmed address (valid 24 hours).
    **Send reset** issues a reset link for a confirmed address (valid 15 minutes). Both use the same generic
    response, and repeat requests for one purpose are limited to one per minute per account. The response text
    doesn't disclose whether a message was sent, but this isn't a guarantee of identical network timing.
  - Opening a link does not consume it. The app stages the link for that visitor and redirects to an address
    without it. Submitting the confirmation or password form consumes it exactly once, after the app checks the
    form token, purpose, account and deadline. A replacement issuance, successful use or expiry invalidates the link.
    Tokens are 256-bit secure random values; only digests are kept. Don't log query strings for these link routes
    at a reverse proxy or hosted mail sink.
  - A reset changes the stored password hash and signs out older web sessions on their next protected request.
    It does not sign the bearer in or confer roles. An expired, used, mismatched or missing link is rejected.
    Downloaded data, external API credentials and sessions in other applications are outside this operation.
- Screens change without loading: a link to another screen or a tap asks the program for the next screen in the background, and only the screen changes, with a short fade (none when the visitor's system asks for less motion). A thin bar at the top shows while it takes longer than a moment, and the button can't be pressed twice. The address, Back and Forward work as with pages; on a new screen the focus goes to its heading (screen readers say it), after a tap to the same screen it stays where it was, and a box the program found wrong gets it. A file, an error or a lost connection is loaded the ordinary way, and without JavaScript every screen is an ordinary page.
- Live screens: an open screen comes again by itself when what every visitor shares changes: another visitor's tap that changes it (`the app keeps …`, names outside the screens), or work on a schedule (9.7.5). Nothing is written for it. The page listens at `/events` (server-sent events; a word every 20 seconds keeps the connection open through proxies) and each page carries how many such changes it has seen, so a page that is already new is left alone, and the visitor who tapped gets the new screen once. Not while someone types in a box, has a box or choice focused, or has a dialog open: the screen comes when they are done, and what they typed is kept. Without JavaScript or `EventSource` the screen is new at the next tap or link. Changes to a visitor's own values (`their …`) come with their own taps.
- Put display-only content inside `in live fragment "order-status" ... that's all`. Opted-in screens
  receive only changed fragment markup after a live event when the surrounding screen matches.
  Fragment names must be stable and unique on the screen. Keep inputs and other interactive controls
  outside these fragments so they are not replaced. A changed or unrecognized surrounding screen
  uses the ordinary full refresh. See [live fragments](LIVE-FRAGMENTS.md).

Parts of a screen (`show a …`); each text may be joined with `and then` from any values:

| Part | Shown as |
|---|---|
| `show a heading T` | the big title of the screen |
| `show a title T` | a small title over a group of parts |
| `say T`, `show T` | a line of text |
| `show a card with A, B and C` | a card: A large on the first line, the others under it (with three or more, the last on the right in the accent color) |
| `show a table of their shards with the columns name, zone and iops as "IOPS"` | a table of a list of things: a column for each field named (with an ending if it has one: `iops with thousands separators`), titled with the field's name (`shardId` is "Shard id") or the words after `as`; numbers on the right. A click on a column's title sorts by it (a second click, the other way), and a table of more than 5 rows gets a search box. On a phone a wide table scrolls sideways. |
| `show a roster of their shards with the columns name and zone, opening the "Shard" screen` | a list, rather than a table, of the requested fields. Sort and search work like a table. The optional screen opens the selected record by its route. Large lists and tables window their visible rows and use the same record identity across sorting and scrolling. |
| `show a progress ring of X out of Y with the label T` | a ring filled X / Y (empty below 0, full above Y), with X, "/ Y" and the label beside it |
| `show T as a badge` | T in a small colored pill with a dot, colored as the app says (above); also a line of a card (`show a card with the name of s, the state of s as a badge`) and a column of a table (`state as a badge`) |
| `show a stat T with V` | a name on the left and its value on the right |
| `show a bar chart "IOPS by zone" of the iops of s by the zone of s for every s in their shards` | a chart (below); the title in quotes is optional |
| `show a picture "logo.png" described as "The Shop logo"` | a picture; a name without `/` or `http` is a file in the served folder. The words after `described as` are what a screen reader says; a picture that only decorates is `show a picture "wave.png" as decoration` |
| `show a link T to U` | a link |
| `show a text box "Label" as their name` | a box to type in; what is in `their name` is shown in it, and a tap puts what was typed there |
| `show a number box "Label" as their age`, `show a decimal box …` | the same for a whole number or a decimal (what is not a number becomes 0); phones show a keyboard of digits |
| `show a password box "Password" as their password` | a box whose letters are hidden; what was typed is never shown again and is forgotten when the tap ends. With `from 8 to 200 letters` browsers offer a new password, without it the saved one |
| `show a choice "Label" of "A", "B" and "C" as their pick` | a list to choose one from |
| `show a button "Save"` | a button; one with the same words on several screens is one button |
| `show a popup T` | see above; only in a tap |

Parts of your own. A command that starts with `show` is a part of your own: the words after `show` (up to `for`, `of`,
`with`, `about`, `from`, `in`, `on`, `to`, `by` or a value) are its name, and a screen shows it with the same phrase.
Its sentences are those of a screen: any part (a box and a button too), groups, `say`, `when … are empty`, and other
parts of your own. It can be shown on several screens; its boxes belong to each of them and its buttons are on each.

```plain
to show a shard tile for a shard
  show a card with the name of the shard, the state of the shard as a badge and the iops of the shard.
that's all.

on the "Shards" screen
  for every shard in their shards, show a shard tile for shard.
that's all.
```

- Versions for different kinds work as for commands (`to show a pet tile for a dog`), and a part whose values have no
  set type is generic.
- Its name can't start with a part the language has (`to show a card for a shard`: "A card is a part the language
  has."). It is shown on a screen or in another part of your own, never in a tap or a command; a popup and `go to`
  are not in it.
- Outside an app, `to show …` is still not allowed.
- The opt-in [keyed choice preview](KEYED-COURIER-PREVIEW.md) adds a reusable
  typed selection with an independent draft, stable key and authored event.
- An app may enhance those choices via one explicitly local component script.
  See [local calendar components](examples/apps/calendar/README.md) for the
  property, event, update and disposal contract.
- An opt-in [optimistic picker](OPTIMISTIC-PICKER.md) shows the submitted choice while waiting
  and reconciles the same instance with the server's accepted value or refusal.

Ready parts: the package `parts` (`use the package "parts".`) has `show a page top with "Shards" and "A note."`,
`show a number summary of numbers` (count, total, average, lowest, highest; an empty state for none),
`show a fact list of names and values`, `show a step list of steps`, `show a bullet list of entries`,
`show a tally of values` (how many times each comes) and `show a share of 3 out of 8 titled "Healthy"`.

Accessible by default. The compiler checks what a person who can't see well, can't see at all or doesn't use a
mouse needs, and makes what it can:

- Contrast: text in the accent color (links, the screen one is on in the navigation bar, the last line of a card, the
  focus ring) and the button's own color under its words are moved toward black or white only as far as it takes to
  read at 4.5 : 1 (WCAG AA) on the theme's background and cards, and each badge's words on its tint the same way. The
  accent stays as written for rings, charts and lines. The themes' own grays and reds read at 4.5 : 1 too.
- Words: a heading, title, button, link, stat, box, choice and popup need words ("A button needs words: ..."); a
  picture needs `described as "…"` or `as decoration`; a link's words say where it goes, so `here`, `click here`,
  `more`, `read more`, … are errors.
- Screen readers: a screen without a heading gets one with the screen's name that only screen readers find; a popup
  is said once through a live region; a wrong box says its message (`aria-describedby`, `aria-invalid`); the screen one
  is on is `aria-current`; tabs, sections, dialogs and tables say what they are; icons and rings are not read twice.
- Keyboard: every part is a real link, button or box, so Tab reaches it; tabs move with the arrow keys; a dialog keeps
  the focus inside and Escape closes it; the focus is always shown; on a new screen it goes to the heading.

Boxes that check themselves. After a box's name, a comma and the checks it makes (joined with `,` or `and`):

| Check | Means | Message under the box |
|---|---|---|
| `required` | something must be typed | "Code is needed." |
| `like "SHD-[0-9]{2}"` | what is typed matches the pattern as a whole (5.x patterns; a text box only) | "Code is not written the right way." |
| `from 1 to 100` | a number box or decimal box: the number is in the range (a number box takes whole numbers) | "IOPS must be from 1 to 100." |
| `from 3 to 40 letters` | a text box: so many letters (`characters` too) | "Name must have 3 to 40 letters." |
| `or say "Like SHD-12."` | last: this one message for every check of the box | "Like SHD-12." |

A number box or decimal box with a check also checks that a number was typed ("IOPS must be a number."). An empty box
that is not `required` passes its other checks.

```plain
show a text box "Code" as their code, required, like "SHD-[A-Z]+-[0-9]{2}", or say "Like SHD-EU-07.".
show a number box "IOPS" as their iops, from 100 to 100000.
```

A tap checks only the boxes its sentences use (the ones whose names it reads, also through your own commands), so a
"Clear" button is never stopped by an empty box. The browser checks them when the button is pressed: the message shows
under each wrong box, the first one gets the focus, and the tap is not sent; a message goes away as soon as the box is
right. The program checks them again (also without JavaScript): when a box is wrong, the tap's sentences do not run, the
same screen is shown with what was typed kept and the messages under the boxes (`aria-invalid` and `aria-describedby`,
so screen readers say them).

Screens for one thing. `on the "Shard" screen for a shard in their shards by its code` is a screen for one thing of
a list, at an address of its own made from the field after `by its`: `/shard/SHD-EU-07` (the field's value made safe
for an address, so `"s 2/x"` is `/shard/s%202%2Fx`). The field must be different for each thing: the first one with
the value is shown. In the screen's sentences `the shard` is that thing:

```plain
a shard has a code, a name and a state.
when someone opens the app, add a new shard with code "SHD-1", name "alpha" and state "Healthy" to their shards.

on the "Shards" screen
  show a heading "Shards".
  show a table of their shards with the columns name and state as a badge, opening the "Shard" screen.
  for every shard in their shards, show a card with the name of shard, opening the "Shard" screen for shard.
that's all.

on the "Shard" screen for a shard in their shards by its code
  show a heading the name of the shard.
  show a text box "Name" as the name of the shard, required.
  show a choice "State" of "Healthy" and "Degraded" as the state of the shard.
  show a button "Save".
  show a button "Delete".
  show a link "All shards" to the "Shards" screen.
that's all.

when someone taps "Save", show a popup "Saved".
when someone taps "Delete"
  ask "Delete this shard?" first.
  remove the shard from their shards.
that's all.
```

| Written | Means |
|---|---|
| `…, opening the "Shard" screen for shard` | at the end of a card: the whole card is a link to the screen for that thing |
| `…, opening the "Shard" screen` | at the end of a table: each row opens the screen for its own thing (its first cell is the link; the whole row can be clicked) |
| `show a link "Open" to the "Shard" screen for shard` | a link to it (also `to the "Shards" screen`, any screen) |
| `go to the "Shard" screen for shard` | in a tap: that thing's screen is shown next |
| `show a text box "Name" as the name of the shard` | a box (or a `choice`) that changes a field of the screen's thing; its checks work as on any box |

Every tap on that screen first finds the thing by the screen's address, then keeps what was typed in its boxes and
checks them; when they are right it changes the thing's fields and then runs its own sentences (the address follows a
changed field). When a box is wrong nothing is changed and the same screen shows what was typed with the messages.
The visitor's latest invalid record edit for a screen stays visible on refresh at that record's address. It is replaced
by a later invalid record edit on the same screen, cleared by a successful save on that screen, or cleared when the
draft's record is removed. Other records show saved fields without the draft's messages. A
tap that removes the screen's thing (`remove the shard from their shards`) changes none of its fields, goes to the first
screen of the app (unless it goes somewhere itself), and its button is drawn as one that removes something. An address
with no such thing is a page that says so, with a link to the first screen, and the answer `404 Not Found`. A screen for
one thing can't be in the navigation bar, and every link to it says which thing; the compiler checks both.

Conditional record boxes. A direct box in a top-level `if the category of the address is "office"` (or `is not`,
including the opposite branch) is filled, checked and saved only when that condition is true for the current
record. The compared text field must not itself have a box on that screen. Use a different field for each conditional
box. A hidden field keeps its previous saved value; submitting a value for it does not change it. This is a
server-rendered condition: changing a box in an unsaved form does not toggle another box.

A text box that edits a record can add `matching "City"` to compare with the text submitted for a different,
top-level text box named "City" on that record screen. The comparison is exact and case-sensitive. Empty values
pass this comparison unless the box is also `required`. The check runs in the browser as the values are edited,
on Save, and again on the server. It marks the box that states the check. For example:

```plain
show a text box "City" as the city of the address, required.
if the category of the address is "office"
  show a text box "Confirm city" as the confirmation of the address, required, matching "City".
that's all.
```

A record form with a matching rule accepts text boxes editing its record fields, and the one controlling choice in a repeater. Its tap reads
only URL-encoded POST body fields, not URL query parameters. Duplicate names, malformed encodings or more than
128 fields reject the tap without changing the record. Missing optional inputs do not overwrite saved fields;
missing required inputs still fail validation. A matching form must not edit its record key. It holds at most
24 distinct invalid address drafts per visitor and screen, keyed by the record address. A save or removal clears
only that record's draft. Refreshing one address does not consume another address's draft.

An ordinary screen can embed one visitor-owned matching record screen by writing `show a repeater "Address".`
The embedded screen supplies each row's fields and Save and Remove buttons, and the ordinary screen supplies its
Add button. There is one HTML form. Each row's control names and button routes carry that record's existing key,
so a Save checks and changes only its own row, and Remove does not check the removed row. The record screen acts
as a template and its individual URL returns to the ordinary screen. No screen role guards, more than five fields per row, or nesting are supported. At most the first 24 rows are shown.

A repeating row can have one top-level choice controlling one immediate text-box-only branch, such as
`show a choice "Kind" of "home" and "office" as the category of the address` followed by
`if the category of the address is "office"`. Changing Kind changes the visible boxes without saving. Hiding a
branch disables its controls and clears their visible messages; a hidden field cannot be saved. Save checks the
submitted choice against its offered values before computing the branch on the server. With JavaScript disabled,
the row's Show fields button updates only the draft and reveals that branch without a save or required-field check.

See `examples/apps/addresses.eng` for Add, Save and Remove in a single form.

Arranging parts. On a phone a screen is one column; on a computer (960 pixels and wider) it is wider and its boxes and
buttons keep a size made for reading. A group arranges the parts written in it, and groups can be inside each other:

| Group | Arranged as |
|---|---|
| `side by side … that's all.` | in a row, as many as fit (at least 150 pixels each), on the next line if they don't; stats become tiles with the value large under the name |
| `in two columns … that's all.` (`three`, `four`) | in a grid: one column on a phone, two on a tablet, the number written on a computer |
| Column style overrides | In an app stylesheet set `--plain-tracks` (CSS grid-template-columns), `--plain-gap` (gap) and `--plain-align` (align-items) on the desired .cols grid. Each grid defaults independently. Use auto-fit with minmax for container-based wrapping; the [courses example](examples/apps/courses/public/courses.css) fits two 260px tracks from 536px including a 16px gap. |
| `in the "List" tab … that's all.` | a tab: tabs written one after another are one row of tabs over a line, and only the chosen tab's parts are shown (the first at first). A click or the arrow keys pick another; the choice is kept while the visitor stays, also after a tap. Two or more, each name once |
| `in a section "Advanced" that opens and closes … that's all.` | a card with the name, closed at first; a click opens it to show the parts (and closes it again) |
| `in a dialog "New shard" … that's all.` (`with the icon "plus"`) | a button with the name that opens a dialog with the name and the parts: in the middle of a computer's screen, at the bottom of a phone's. Close, Escape or a click outside it closes it; a button in it works as on the screen |

**Reorderable card board.** An authored app can mark one `.cols` group on a screen
with the stylesheet setting `--plain-reorder: move-slug`. Its direct children are a
stat whose numeric value is the board revision, and at least two collapsible sections
marked with distinct `--plain-reorder-lane` names. Each lane contains ordinary non-link
cards; a card's first line is its immutable, unique key within the board (at most 128
UTF-16 code units after trimming whitespace). Keys may
also be shown as the card's title; don't include secrets. The stylesheet may hide
the revision stat. A slug or lane name starts with an ASCII lowercase letter and has
at most 48 lowercase letters, digits or hyphens.

The app opens the lanes and gives each card a Move button. Drag the button to a slot
with a mouse or touch between visible locations. With the keyboard, Tab to a Move button, use Space or Enter
to pick up or drop, Up/Down to choose a position and Left/Right to choose a lane.
Escape cancels a draft without sending any event; tabbing away also cancels.
After an accepted move the app renders the new server order and puts focus back
on the moved card. Dropping at its original position or outside the board sends nothing.
The marker only previews a target; the browser does not reorder the actual cards
until the server confirms the change.

On drop the app sends a form POST to `/__plain_move/<move-slug>` with the normal
CSRF token. It supplies `key`, `source`, `source_position`, `target`,
`target_position`, and `revision`. Positions are one-based; the target is the
final slot in its lane **after** taking the card out of the source lane. The author
must check permissions, the revision, the key at the source position and all
bounds before making any writes. The handler increments the revision and returns
a success status after saving; an outdated or invalid request returns a non-2xx
status. The browser then reads the current screen. If a save cannot be confirmed
it does not retry automatically. Persistence is the app's responsibility; a
`remember everything` board can keep its order across reloads. Without JavaScript,
the lanes and cards remain readable, but the browser does not submit moves.
See `examples/apps/reorder/board.eng` for a persisted visitor-owned board.

A group on one line takes a comma: `side by side, for every s in their shards, show a card with the name of s.`

Empty states. `when their shards are empty, say "No shards yet".` (an `if` or `when` whose condition is `… is empty`
or `the number of items in … is 0`) shows its parts in an empty state: centered in a dashed frame, the words muted.
A title in it is larger, with its icon in a soft circle over it; a button in it is as wide as its words:

```plain
when their shards are empty
  show a title "No shards yet" with the icon "database".
  say "Shards you create show up here.".
  show a button "New shard" with the icon "plus".
that's all.
```

Icons. A heading, title, card, stat, link or button may end with `with the icon "shield"`: a small drawing from the
built-in set, before its words (on a card, before the first line), in the accent color (on a button, in the color of
its words). Screen readers skip it, so the words must say what it means. The icons are `activity`, `alert`, `bell`,
`bolt`, `book`, `box`, `branch`, `calendar`, `camera`, `card`, `cart`, `chart`, `check`, `clock`, `close`, `cloud`,
`code`, `coffee`, `cpu`, `dashboard`, `database`, `disk`, `done`, `download`, `dumbbell`, `file`, `flame`, `folder`,
`gauge`, `globe`, `grid`, `heart`, `home`, `image`, `info`, `key`, `line-chart`, `link`, `list`, `lock`, `mail`,
`message`, `moon`, `music`, `package`, `pencil`, `phone`, `pie-chart`, `pin`, `plus`, `refresh`, `rocket`, `search`,
`server`, `settings`, `shield`, `shield-check`, `sign-in`, `sign-out`, `star`, `sun`, `tag`, `target`, `terminal`,
`trash`, `trophy`, `truck`, `upload`, `user`, `users`, `wallet` and `wifi` (drawn after Lucide, ISC License). A name
not in the set is an error that says the nearest one.

Charts. `show a bar chart of V by L for every s in X` (also `where …` after the list) works out a point for each
thing: its value V, a number, decimal or money, and its label L, any text or number. Points with the same label are
added up, so `show a pie chart of 1 by the state of s for every s in their shards` counts the shards in each state.

| Chart | Drawn as |
|---|---|
| `show a bar chart …` | a bar for each label, in the order they come, from 0 to the value (none below 0), the value on the right |
| `show a line chart …` | a line through the points in their order, over lines at round values (not from 0: a line shows change); the first, middle and last label under it; pointing at a point shows its label and value |
| `show a pie chart …` | a ring of the labels with values above 0, largest first, with the total in the middle and a legend with each value and its share; past 8, the smallest are added up as "Other" |

A chart is drawn on the server, in a card, its marks in the accent color (a pie in a palette that people with color
blindness can tell apart, a step brighter on a dark theme), its words in the colors of text. Values are written with
thousands separators (money with its places and name), the lines of a line chart in short form from 10,000 (`20K`).
A chart with no points says "Nothing to show yet.". A line chart also has a table of its points for screen readers.

What the compiler checks: `their shards` in an app that keeps shards, and what the app keeps said twice or inside a screen, tap or command; a screen for one thing without `by its …` or with a field its kind doesn't have, in the navigation bar, or linked to without saying which thing (and a link that names a thing for a screen that is not for one); a box that changes a field anywhere but on the screen for its thing, and such boxes with no button; a chart of values that are not numbers; an icon not in the set; a lone tab or a tab named twice in one row; `ask … first` anywhere but at the start of a tap; a part of a screen or a group outside a screen (or in a command of your own); a popup or `go to the "X" screen` outside a tap; a button no tap rule answers and a tap rule for a button no screen shows; a screen named in the navigation bar or in `go to` that doesn't exist; a color or a part it doesn't know (the message lists those it knows). Every text shown is escaped for HTML.

How it runs: an app is turned into the rules of a site (9.7) before it is checked, so it runs the same in the interpreter and as a native program and is served the same way (port, threads, the manifest that lets a phone add it to the home screen). A screen is a page made on the server, its parts are HTML from one built-in design system (a small script only sorts and searches tables; every screen works without it): tokens for colors, type, spacing, corners,
shadows and motion, in `runtime/app.css`, which your own style can change, and a tap sends the screen's form to `/tap/…` and is answered with a redirect. `plain explain` shows the rules an app became.

#### Files from an app visitor

```text
on the "Home" screen
  show a file box "Photo" as their photo, at most 5 MB, of the kinds "png" and "jpg".
  show a button "Save".
  if their photo is something, show a picture the address of their photo described as "Uploaded photo".
that's all.
when someone taps "Save", show a popup "Saved.".
```

A file box keeps an uploaded file in the visitor's named value. An empty selection leaves the previous
value in place. The value starts as nothing and has the fields `name` (the visitor's file name without
directory parts), `size` (bytes), `kind` (`png` or `jpg`), and `address` (a private URL).

Declare a limit of 1 to 5 MB, where one MB is one million bytes, and one or both of the supported kinds.
The browser checks the extension and size. The server verifies the file signature and limit, and refuses
invalid files with HTTP 400. Multipart forms allow 64 parts, up to 8 KiB of headers per part and 16 MB
across the whole HTTP body. Duplicate field names in a multipart form are refused.

Files are kept in `.plain-uploads` in the program's working directory, under generated IDs. A file's
address works with the visitor cookie that uploaded it. A different cookie gets 404. Image replies have
the detected MIME type, forbid MIME sniffing and are kept out of caches.
Native apps can select the [S3-compatible upload adapter](S3-UPLOAD-PREVIEW.md); local storage remains the default.

Enable strict decoding with `PLAIN_VALIDATE_IMAGES=1` when launching an app.
It rejects damaged, animated or oversized PNG/JPEG images with HTTP 400 before storing
them, including when using the native upload adapter. Leave it unset for the original
signature-only behavior. Strict decoding uses the optional `plain_image` Python module
described in 9.9 and refuses uploads if the decoder is unavailable.

#### Native loopback WebSocket rooms

A native app may declare a fixed same-origin text room with
the app opens a WebSocket room at "/ws/updates". Existing pages and SSE
stay unchanged. See WEBSOCKET-PREVIEW.md for session proof, account role,
queue limits, browser example and native-only scope.

#### An app's JSON API

```text
the app answers "/api/shards" with the shards as json.
the app answers "/api/preferences" with their preferences as json.
```

- Declare an endpoint outside screens, taps and commands. Its address starts with `/api/`. Each path segment
  contains letters, digits, dashes or underscores. An address can have one GET rule. `/api` and `/openapi.json`
  are reserved for the generated documentation when the app declares an endpoint.
- The answer is a named value. A shared value is visible to every caller. A value named with `their` comes from
  the visitor's cookie, and the first such request runs `when someone opens the app` for that visitor.
  Built-in account records cannot be used as the endpoint's value. Expose a list containing the public fields
  if an API needs account information.
- Values use the same JSON encoding as `as json` (section 11.2). A missing value returns HTTP 404 with
  `{"error":"Not found"}`. JSON replies carry `Content-Type: application/json; charset=utf-8` and
  `Cache-Control: no-store`.
- `/api` lists the endpoints. `/openapi.json` provides an OpenAPI 3.1 document with schemas derived from the
  program's types, including the fields of its kinds. `plain explain` lists each generated GET rule.

#### Explicit API versions

```text
the app documents API version "v1".
the app documents API version "v2".
the app answers "/api/v1/order" with the first order as json.
the app answers "/api/v2/order" with the second order as json.
```

Each declared version has its own OpenAPI 3.1 document at `/api/vN/openapi.json`.
The version name consists of lowercase `v` and a positive decimal number with no leading zero.
The document includes only generated endpoints at `/api/vN` or below it, and only their
response schema components. `/api/v10` is not under `/api/v1`. Each version declaration must
be at app level, unique, and have at least one matching endpoint. A conflict with an
existing rule is a compile error. Without a version declaration these documentation routes
are not added, and `/api` and `/openapi.json` keep their existing aggregate behavior.

Choose distinct named values for the wire formats, projecting them from the same app data
as needed. Plain does not redirect, negotiate versions or convert one version's data to
the other. A session resource under a version prefix retains its independent path, methods
and access checks; the version declaration does not add authorization or expose stored data.
See `examples/apps/versioned-orders.eng`.

#### Session JSON resources

Declare each resource once at the top level of an app:

    the app serves "/api/order" as a resource.
    the app serves "/api/review" as a resource for "operator".

A declaration creates one initially absent JSON object at a fixed API path for each visitor session. It
does not create a database table or a public collection. With accounts enabled, every operation requires
a signed-in account. An optional role requires a role declared by that app and uses the current
account role at request time. Apps without accounts use their ordinary isolated visitor sessions. Pass
the visitor cookie and the X-Plain-CSRF response token as a request header on every write; query and
form fields are not accepted as tokens for resources. Existing read-only JSON reply declarations keep
their behavior.

| Method | Success | Effect |
| --- | --- | --- |
| GET | 200 JSON | Read the current object. |
| POST | 201 JSON, Location | Create only when absent; an existing object returns 409. |
| PUT | 200 JSON | Replace the full existing object. |
| PATCH | 200 JSON | Replace or add the supplied top-level fields; omitted fields are untouched. Nested values replace as a whole; null is a value, not a deletion command. |
| DELETE | 204, empty body | Remove the existing object. |

A missing object returns 404 for GET, PUT, PATCH or DELETE. Unauthorized requests return 403;
unsupported methods on a resource return 405 with Allow. POST, PUT and PATCH require
application/json and a JSON object. The maximum encoded object is 65,536 bytes, with at most
128 top-level fields and 32 levels of nesting. Malformed objects (including duplicate top-level names,
unpaired Unicode surrogates or U+0000 strings) return 400, the wrong media type returns 415, and an
oversized body or merged result returns 413. A refused write leaves the resource unchanged. Generated
OpenAPI describes the methods, media types, headers and documented responses. Use a concrete path,
not parameters or wildcards. Database-backed collections and generated IDs are not provided by this
resource declaration.

#### Checked JSON POST rules

An app can validate a handwritten POST rule before its first sentence runs. Declare one checked rule at
the top level, with the very same address as an ordinary `when someone posts to` rule:

    a warehouse has a warehouse (number).
    a delivery has a priority (yes/no).
    an order has a reference (text) and parcels (number).
    the app checks "/api/orders/{warehouse}" with path "warehouse" query "delivery" and body "order".

The quoted names refer to kinds. Use `""` when there are no path or query fields. The body kind is always
present. Kinds are flat, nonempty and not inherited or sums. Every field must have the explicit type
`number`, `text` or `yes/no`. Spaces in field names become underscores on the wire. Each template
placeholder needs one path field; query and path names must be distinct. All fields are required and
an unlisted query or body field is refused. Checked routes cannot overlap another POST, an any-method rule
or a generated session resource, owned-record, or workspace record API. They do not change routing for
other verbs or version APIs.

The client first obtains a visitor cookie and the X-Plain-CSRF token, then sends it as a header with
application/json. If the app has accounts, the caller must be signed in. Append `for "operator"` to require
a declared role, checked on the server before validation. Path and query values are decoded independently,
with UTF-8 percent escapes; duplicate query names are refused. A number is an optional minus sign and
at most 18 decimal digits without leading zeroes (0 and -0 are allowed). A yes/no query or path value is
`true` or `false`. JSON uses actual numbers, strings and booleans; quoted numbers, exponents, decimals,
and null do not coerce. JSON has the same size and well-formedness limits as session resources.

An invalid field returns HTTP 400 with e.g. `{"error":"Invalid request field","in":"body","field":"parcels"}`.
The server does not run the POST body. Wrong media is 415, oversized JSON is 413, and access or CSRF denial
is 403. After a successful check, the form field expression sees only the validated path/query fields
(still as text), and the original JSON body can be read as the declared kind. The authored handler chooses
its response status/body and can use bound SQLite queries. A rejected input cannot execute those queries.
Successful handler failures or rollback are governed by the ordinary database rules.

OpenAPI 3.1 publishes the parameters, required fields, body schema, and validation responses from the same
contract; the x-plain-integer-token extension records the lexical restriction not expressible in standard
JSON Schema numeric validation. The handler's own response is not inferred. See
`examples/apps/typed-order.eng` for a successful insert and the HTTP acceptance test for error examples.

#### Owner-bound records

A signed-in account can see and update its own records across the list, card, form and API. For example:

```text
the app has accounts with the roles "admin" and "courier".
the app keeps orders.
the app serves "/api/orders" as owned "orders" keyed by "code" owned by "courier" editing "status" for "courier".
an order has a code, a courier and a status.
add a new order with code "A1", courier "ana@example.com" and status "ready" to the orders.
```

This bounded form protects one shared in-memory list of flat text records. Seed at least one record with
all fields as literal texts at startup. Use lowercase field names, a distinct immutable key and owner field,
one editable text field, and nonempty owners matching the normalized account email. Keys are unique and
use 1-64 ASCII letters, digits, underscores or dashes. At most 4096 records are served. Optional
`for "courier"` further requires the current account role. Signing in is always required.

- Lists live at `/owned/orders` (HTML) and `/api/orders` (JSON). A record card and its JSON use
  the same address followed by the key. The app trusts only the session's current account and the
  requested path key; another account's record is omitted from lists and returns 404 on direct access.
- The card's form and the JSON PATCH both update only the named UTF-8 text field (up to 4096 bytes),
  never its key or owner. Forms need the session's CSRF token in the request body; PATCH requires
  `X-Plain-CSRF` in the header and exactly the editable property in an application/json object.
  Failed requests leave the record unchanged. No generated create, replace, delete, role override,
  database-backed ownership or tenant support.
- Keep the protected list out of the application's ordinary screens, commands, APIs and aliases;
  only startup seeding and the generated routes may use it. The compiler reserves their email and role
  for built-in accounts on apps that opt in. Link to the generated list by its literal URL.
  Ordinary accounts, legacy screens and session resources are unchanged in apps without this policy.

#### Workspace-scoped owned records

An owned list can opt into active workspaces by adding
`in workspace field "organization" "alex@example.com,north,courier,PLAIN_WORKSPACE_TOKEN_ALEX_NORTH;alex@example.com,south,reader,PLAIN_WORKSPACE_TOKEN_ALEX_SOUTH"`
after its required `for "courier"` clause. The second text is a semicolon-separated table of
normalized email, workspace ID, role and deployment environment variable. Roles must be declared
in the app. Use a distinct variable for each membership and provision each with a distinct random
secret (32-128 ASCII letters, digits, underscores or dashes; generate at least 128 entropy bits).
Never put secrets in source, URLs, or logs. A missing, malformed or duplicated configured secret
does not authorize a switch. Use HTTPS outside localhost. Distribute secrets out of band.
The authenticated account's claimed email alone is not membership proof.

Use a fourth immutable text field to mark each record's workspace. Its owner must be an authored
member of that workspace. The same record number is valid in different workspaces, not twice in
one. A signed-in visitor must select a workspace before generated reads and writes. The list, card and
API still enforce per-record ownership. Reading needs active membership; writing also requires the
workspace membership's role named by `for`. This role does not change the app's original account
role or legacy routes. A read-only card omits the edit form.

- Link to `/workspace` for the browser switch form. JSON clients obtain active context with
  `GET /workspace` and switch by posting URL-encoded `value` (workspace ID), `proof` (secret),
  and `_csrf` (token from the current session). The switch returns the active workspace, role and
  a new opaque epoch, even when reselecting the same workspace. No keys for other memberships
  are listed before a proof. A sign-out or new sign-in makes the previous workspace inactive.
  Browser form tokens are bound to the current epoch. API PATCH needs that same epoch in
  `X-Plain-Workspace` in addition to its normal CSRF header. Stale forms and PATCHes cannot
  accidentally edit a same-number record in another workspace.
- Subscribe with EventSource to `/workspace/events/{epoch}`. This is a finite reconnecting SSE
  endpoint: it emits a change indication only if the authenticated owner's visible workspace
  snapshot differs from `Last-Event-ID`, and closes each response. It does not include record
  contents or use the global page-change counter. Each reconnect authorizes the current
  session and epoch; the previous epoch stops with 409. Close the old EventSource before
  switching and discard callbacks bearing the previous client generation. A notification
  already received for the old workspace cannot be recalled. This is a refresh signal, not a
  durable event queue or a promise to deliver every intermediate edit.

This mode is one bounded literal in-memory collection with one editable text field. It does not
alter stock account signup, provision user accounts, transfer identities, migrate database rows, or
isolate arbitrary custom handlers, storage, WebSockets or deployment-wide operational metrics.
It cannot be combined with the shared PostgreSQL app memory or OIDC previews.

#### Durable workspace statuses with a shared local Redis cache

The workspace mode above can opt into a SQLite-backed editable field. Run copies of the same
compiled app with `PLAIN_WORKSPACE_DATABASE` set to one absolute SQLite filename on the same
machine's local filesystem and `PLAIN_WORKSPACE_NAMESPACE` set to a deployment ID (1-64 ASCII
letters, digits, dashes or underscores). The namespace identifies one application's data lineage;
do not reuse it for a different app or authorization policy. Keep the database writable by the
service, protected from others, and back it up normally. With the database variable unset, the
ordinary in-memory workspace behavior is unchanged. Configure the database and the same namespace
on every peer; only the Redis endpoint may differ or be disabled.

An optional `PLAIN_WORKSPACE_REDIS` selects the existing Linux Redis endpoint format (local Unix
socket or 127.0.0.1 TCP); `PLAIN_WORKSPACE_REDIS_PASSWORD` supplies optional AUTH. Leave the endpoint
unset to serve from SQLite without Redis. The cache uses a fixed 30-second TTL and short bounded
Redis operations. Never give a requester access to the deployment variables, SQLite file or Redis
service. For a local demonstration use [Workspace Dispatch](examples/workspaces/dispatch.eng).

Workspace membership, current session/epoch, record ownership and any edit role are enforced before
the relevant cached record can be read or written. The authored rows define immutable identity and
initial values. Only the editable text persists; at most 64 authored records are supported in this
mode. Each authorized read verifies the SQLite revision and digest before using a Redis value.
Namespaces include the application route, workspace, authenticated owner, record key and committed
revision. A successful SQLite write commits the value and fresh revision together, then attempts
to delete the previous Redis key. Readers cannot use the old generation even if invalidation fails
or an earlier read races to refill it. A bad cache value, Redis failure or disabled Redis falls back
to SQLite. A failed or silently ignored SQLite write is not reported as successful and does not
invalidate the previous cache entry. If authoritative SQLite data is unavailable, a relevant request
returns an error instead of serving the seed or trusting Redis alone.

This is a bounded same-host deployment mode for the generated list, card, API and workspace event
snapshots. It does not isolate other SQLite queries, persist or replicate authentication state,
support cross-host SQLite, or combine with the separate shared PostgreSQL preview.

An app's browser supplies its IANA time zone in the `plain_tz` cookie. In a request,
`their time zone` is that zone as text, or `"UTC"` when the cookie is missing or its zone is unavailable.
A screen that uses the value reloads once after the browser first supplies a different zone. With scripts or
cookies disabled, the first rendering uses UTC. The value is for formatting and can be supplied by the visitor.
`"2026-07-01T12:00:00Z" in their time zone` uses the date conversion in section 11.3. The long form
`in the time zone (their time zone)` also works. The current moment and scheduled jobs still use UTC.

### 9.7.5 Work on a schedule

```text
every 5 minutes, add 1 to checks.
every day at 03:00
  set the shards to every shard in the shards where the state of shard is not "Retired".
that's all.
at 9:30 every day, say "morning report" and then (the number of items in the shards).
every monday at 09:00, set weekly count to 0.
```

- `every N seconds` (`minutes`, `hours`, `days`, `weeks`, or one of them without a number), `every day at T`, `at T every day`, `every monday at T` (any day of the week; without `at` it runs at 00:00). Times are UTC. A body after a comma, or a group closed by `that's all`.
- `every N …` first runs N units after the site starts; with a time of day it runs at the next such time. A run that takes longer than the time between runs skips the runs it missed; runs never overlap.
- It works in a site or an app (a program that keeps running); anywhere else it is a compile error. It is written on its own, outside rules, screens and commands.
- Work on a schedule has no visitor and answers no one: `their …`, `reply`, the form, `go to` and commands that use them are compile errors in it. It can change what the app keeps for everyone (`the app keeps shards`), files and databases. It runs alone, like a rule that changes what visitors share (9.7), and what it changed is saved after it (`remember everything in`).
- `say` writes to the program's output (a log). A run that fails is reported on the error output with its line, and the next run comes as usual.

### 9.7.6 Shared native app memory

A native Linux app with kept lists can opt in with one literal PostgreSQL URI
for both its kept lists and its memory sentence. This shares sessions and live
notifications and serializes checked kept changes between equivalent app
instances. See [Shared PostgreSQL app memory](SHARED-POSTGRESQL-APP.md) for limits
and deployment requirements. Local-file and standalone SQL behavior do not change.

#### Local development reload

The [development supervisor](examples/dev_reload/README.md) runs a
trusted local HTTP app behind a stable loopback address. It watches
source and local imports, checks a replacement before making it active
and keeps the last good app serving on failure. A compatible remembered
session and kept SQLite data survive each successful switch. This is a
development tool, not a production deployment or a database migration.

### 9.8 Databases

[Read-only SQLite pages](DATABASE-PAGES.md) filter, sort, and continue in SQLite
without materializing a kept collection.

Managed app tables journal successful automatic column additions in the
same transaction as the row write. Explicit migration renames preserve
values and SQLite index references without copying rows. Use the [SQLite backup procedure](SQLITE-BACKUP.md) to verify a separate restored copy before switching any app. See [Managed SQLite column migrations](MIGRATION-PREVIEW.md) for read-only schema preview and version semantics.

```text
run the query "create table if not exists notes (id integer primary key, text text)" on "notes.db".
run the query "insert into notes (text) values (?)" on "notes.db" with the form field "text".
run the query "select id, text from notes where id = ?" on "notes.db" with id and remember the rows as rows.
set found to rows as a list of notes.
```

- Ordinary filenames use SQLite; the database file is made by the first query.
  A `postgresql://` or `postgres://` URI instead selects PostgreSQL via libpq.
  Use numbered `$1`, `$2`, ... parameters for PostgreSQL. See
  [PostgreSQL queries and collections](POSTGRESQL.md) for value mappings and storage.
- Pass data through `with a, b and c`, never by gluing text into SQL. SQLite placeholders are `?`; PostgreSQL placeholders are numbered. Values can be numbers, text, yes/no and money (money is written as a decimal number).
- The answer is JSON text: a list of rows, each row an object `{"column": value}`. It reads straight into your kinds: `rows as a list of notes`.
- A database error is a runtime error of kind `database`: `The database said: no such table: x.`

#### Slow-query events

Set PLAIN_SLOW_QUERY_MS in the process environment to a decimal whole number of milliseconds,
from 0 through 2147483647. An unset, empty or invalid setting disables events. Set it before
running a built program or the reference interpreter; no special build flag is needed. Zero
logs every completed authored `run the query`; otherwise a query logs only when its elapsed
time meets or exceeds the threshold.

The single-line event on stderr has this shape:

    plain_slow_query elapsed_ns=69100000 file=orders.eng line=27 outcome=ok

The elapsed time comes from a monotonic clock. It measures the database operation including
connection acquisition, any busy wait, execution, result construction and local cleanup, but
not evaluation of the expressions that supply the database, SQL or parameters. Both successful
queries and ordinary database errors can produce events. Errors still use their ordinary
diagnostic and handling; the event shows only `outcome=error`, not the database error message.
An event contains no SQL, database path or URI, parameters, returned rows, or credentials.
The source-file basename is capped at 256 bytes, with characters outside ASCII letters,
digits, period, dash and underscore replaced by underscores. If the clock is unavailable or
does not produce a consistent elapsed interval, no event is emitted.

Events cover authored queries on SQLite and PostgreSQL where supported, not generated
persistence, migration, health or transaction housekeeping. Trace settings do not alter
results, SQL, or when data commits. See `examples/slow_query.eng` for a local example.

For SQLite relationships, make one-to-many links with a child key and many-to-many
links with a junction table whose primary key is the pair of references. The
[relational dispatch example](examples/web/relational-dispatch.eng) defines these
tables and explicitly restricts deleting or changing a parent key while it is
referenced. Unlink the child rows before deleting their parent.

Plain's raw SQLite queries use a fresh connection for each statement. A separate
`PRAGMA foreign_keys=ON` does not enable enforcement in later queries. On
Plain-owned local SQLite schemas, pair the `REFERENCES` clauses with database
triggers for child inserts/updates and the intended parent delete/update policy,
as in the example. The triggers reject the whole offending statement; they do
not automatically cascade. This is explicit SQL, not automatic relationships
between Plain kinds, managed kept collections, or a change to PostgreSQL.

#### 9.8.1 Redis

```text
set endpoint to the environment variable "REDIS_ENDPOINT".
set secret to the environment variable "REDIS_PASSWORD".
write to redis (endpoint, "greeting", "hello", 5000, 250, secret).
read from redis (endpoint, "greeting", 250, secret) into memo.
say memo defaulting to "not found".
delete from redis (endpoint, "greeting", 250, secret).
```

- On Linux, use an absolute Unix socket name or `127.0.0.1:PORT`. No default endpoint, DNS, remote host, TLS, clustering, database selection or retries. The optional last argument is the password for the default Redis user; source credentials from the environment.
- Write replaces the text and TTL together with Redis `SET PX`. TTL is 1 to 2,147,483,647 whole milliseconds. Read gives back text or nothing (absent or expired); empty text is a value. Deleting an absent key succeeds.
- Timeout is 1 to 60,000 whole milliseconds. One monotonic deadline covers connect, optional AUTH, request and reply. Errors have kind `redis`. A timed-out write may already have reached Redis.
- Keys, values and passwords are UTF-8 text without NUL, up to 1 MiB each. These operations are not SQLite transactions or app-test fixtures, and cannot run in parallel/background functions. Windows, macOS and WebAssembly are unsupported.
- Configure persistence in Redis, not Plain. Verify restart behavior only against an isolated Redis instance.

#### 9.8.2 Indexes on models kept in SQLite

```text
an order has an organization (text) and a number (number).
the app keeps orders in the database "orders.db".
the app declares an index for "orders" on "number".
the app declares a unique index for "orders" on "organization" and "number".
```

- Write the declarations at the top level, outside screens, taps and commands. Name the kept list in quotes.
  Name one or more stored field keys in quotes, in index order. A multi-word field uses its stored key
  (for example, `"order_number"` for `order number`). Unknown fields, repeated fields, and duplicate
  declarations are errors. Both forms accept one field or several.
- An ordinary index does not restrict values. A unique index rejects a duplicate of the **whole** key
  with a runtime error of kind `database`: organization A can have order 7 once, and B can also have order 7.
  SQLite's value comparison and NULL rules apply. In particular, missing fields in legacy rows remain NULL
  until the app writes those fields; the compiler does not fill existing rows with default values.
- Use an ordinary SQLite filename, not a database URI or temporary path. On startup, Plain prepares all
  declared indexes for one table in one SQLite transaction. Existing rows and unknown columns are retained.
  A conflicting existing definition or duplicate legacy rows makes startup fail instead of dropping,
  rewriting, or silently accepting data. New indexed columns use the managed SQLite migration journal
  in the same transaction. Existing managed renames retain SQLite's indexes; a new declaration that
  uses a renamed key may install its own new index. Removing a declaration does not remove an index.
- An app declaring uniqueness currently needs exactly one automatically kept database list. A failed
  kept write restores the rule's live in-memory changes before another rule can see them; the database
  error is still reported. Other effects, including authored SQL, files, and network calls, are **not**
  rolled back by this rule. The index declaration is not combined with owned record routes (including
  workspaces and their caches), mutable generated resources, checked POST rules, schedules, or the paired-write and OIDC previews.
  Declaring an index does not share SQLite app memory across processes.

See [the orders app](examples/database_indexes/orders.eng) for a complete example.

### 9.9 Functions from C and Python

```text
set cube root to the C function "cbrt" from "m" taking a decimal and giving back a decimal.
say cube root applied to 27.0.
set median to the Python function "statistics.median" taking a list of decimals and giving back a decimal.
say median applied to (3.0, 1.0 and 7.0).
```

- `the C function "name" [from "library"] taking TYPES and giving back TYPE` gives a function value (6.5), called with `applied to`. The library is written without `lib` and the extension: `"m"` is linked as `-lm`; without `from` the function comes from the C standard library.
- A C function takes and gives back only whole numbers (`long long`), decimals (`double`), text (`const char *`) and yes/no (`int`). Text it gives back is copied; `NULL` becomes empty text.
- `the Python function "module.name" taking TYPES and giving back TYPE` calls a Python function in a process of its own (`python3`, or the program in `PLAIN_PYTHON`). Values go as JSON, so any type works: lists, tables, your kinds, money. The name is looked up from the longest module: `os.path.join`, `str.upper`, `len`.
- On Linux, the reserved [archive worker](ARCHIVES.md) offers typed ZIP/TAR creation, name listing and
  bounded extraction, and single-file GZIP compression/decompression. It does not change ordinary Python calls.
- A Python error is a runtime error of kind `python`: `The Python function "math.sqrt" failed: ValueError: math domain error`.
- The answer is checked against the declared type: `The Python function "math.floor" gave back 2, which is not text.` is also of kind `python`. A thing may lack fields (they become zero), but a wrong type does not pass.
- Linux can opt into [a serialized local Python worker](PYTHON-WORKER.md) with
  `PLAIN_PYTHON_MODE=reuse`; fresh per-call processes remain the default. Declare explicit
  typed list batches using existing function types. Module state persists only inside a
  worker's bounded lifetime; the setting is for one mutually trusted program, not isolation
  across callers or tenants. Standard archive functions keep their independent isolated process.
- What the function prints with `print` goes to stderr and does not get in the way of the answer.
- If the C function does not exist, the interpreter reports an error of kind `library` when calling it, and `build` does not build the program.
- The interpreter calls C through `ctypes`; a built program calls it directly.

**Optional image processing (POSIX).** Add the distribution's `runtime` directory to
`PYTHONPATH` and install Pillow in the Python interpreter used by Plain.
Use the Python bridge functions `plain_image.resize` and `plain_image.crop` as in
`examples/optional/images/image-processing.eng`. The runtime uses `PLAIN_PYTHON` to select Python. When strict uploads are enabled,
both web runtimes run the same bounded decoder in a separate process with a timeout.

- `resize(source, destination, max_width, max_height)` fits the image within the box
  without upscaling or changing its proportions. It returns the output path as text.
- `crop(source, destination, left, top, width, height)` saves an in-bounds pixel
  rectangle. Offsets are zero-based from the top left, dimensions must be positive,
  and the result path is returned as text.
- Inputs are regular single-frame PNG/JPEG files. Inputs and outputs are bounded
  to 5 MB, dimensions to 8192 per side and 16 million pixels. The destination suffix
  chooses PNG or JPEG. PNG transparency is retained; a transparent result cannot be
  saved as JPEG. Metadata, including orientation tags, is not copied or applied.
  The output replaces the destination only after encoding succeeds. A failed decode,
  crop, size check or save raises a catchable `python` error.
- Functions take operator-controlled filesystem paths, not an app visitor's upload URL.
  Do not use untrusted request fields as filesystem paths.

#### PDF table documents

The [local PDF adapter](extras/pdf/README.md) uses the existing Python
function interface with ReportLab and Pillow. It embeds a user-supplied
TrueType font, accepts an optional PNG, wraps content within columns and
paginates tables with repeated headers. It returns the local PDF filename.
See the [Dispatch invoice](examples/apps/dispatch-invoice.eng) for a complete
example, including the argument order and SQLite snapshot.


### Optional typed Excel bridge

The [Excel bridge](stdlib/EXCEL.md) uses existing Python-function declarations
to read and write a bounded XLSX profile: ordered sheets and explicit text,
number, calendar date or formula values in a sparse JSON cell map. Omission
means blank. Formula expressions on read are unevaluated metadata; text
beginning with an equals sign is not a formula. There is no new core syntax.

#### Typed C packets

The [fixed C packet ABI](examples/c_packet/README.md) passes a read-only
C header with a signed 64-bit tag and double-precision scale, plus a
read-only byte pointer and its length, to a trusted C library. Set a
standalone buffer name to the result, for example
`set out to C packet "plain_packet_case" from "case" with 7 and 1.25 and data.`
The result is copied and released using the paired C release function.
No pointer is available to Plain. Ordinary scalar C and Python functions
retain their previous meaning.

## 10. Errors

A program with a compile error does not run. A runtime error stops the program with exit code 1 unless it is caught. Messages are in English, with the file and the line, and are the same for `engc.py run`, for a program built by `engc.py build` and for one built by `plain`.

### 10.1 Catching errors

```text
try the following.
  read the file "settings.txt" into settings.
if something goes wrong
  say "Could not read settings:" and then the error.
that's all.

try to read the file "x.txt" into notes, and if that fails, set notes to "".
fail with "Age must be positive".
```

- `try the following` opens a group. `if something goes wrong` (also `if anything goes wrong`, `if it fails`, `on error`) closes it; what to do on an error follows, and `that's all`.
- `try to <action>` catches the error of one action; `, and if that fails, <action>` adds what to do in the same sentence. Without it the error is simply skipped.
- `the error` (also `what went wrong`) is the text of the last caught error.
- `fail with "…"` stops the program with your own error. Inside `try` it is caught like any other. `fail with "Card declined" as "payment"` gives it a kind.
- `the error kind` (also `the kind of error`) is the kind of the last caught error: `math` (division by zero, roots, logarithms, exact numbers too large), `list`, `table`, `buffer`, `text`, `number` (text that is not a number), `file`, `network`, `json`, `input`, `nothing`, `kind` (`as a dog` did not fit), `function`, `pattern`, `date`, `money`, `python`, `database`, `library`, a kind given in `fail with … as …`, or `failure` for the rest.
A failure can also carry a snapshot of a declared record:

```text
a payment has a code (number).
try the following.
  fail with "Declined" carrying a new payment with code 51.
on error payment as issue
  say the code of issue.
that's all.
```

Use a quoted message and a record expression after `carrying`. The record is copied before
rollback. A typed handler takes a single-word kind and a single-word binding, assigned like
a normal variable on a match. It accepts that kind or a subtype. A different record or a
textual error (even one tagged `as "payment"`) propagates to the next outer handler.
Use one handler per group; nest groups for further cases. A plain handler still catches
either form. For records, `the error` is the message and `the error kind` is the actual record kind.

- Every runtime error is caught: an item outside a list, a missing file, division by zero, network and JSON errors, `fail with`.
- `stop the loop` and `give back` inside `try` work as usual.

### 10.1.1 Changes made as one

```text
to move some money from an account to a target
  do the following as one change.
    set the balance of the account to the balance of the account minus the money.
    if the balance of the account is less than 0, fail with "Not enough money" as "money".
    set the balance of the target to the balance of the target plus the money.
  that's all.
that's all.
```

- `do the following as one change` opens a group closed by `that's all`. If anything in it fails, every change it
  made is undone and the error goes on (to the next `try`, or it stops the program): names get back their values,
  and lists, tables and things get back what they held. They are put back in place, so every name that holds the
  same list or thing sees it as it was.
- What can be undone is worked out when compiling: the names the group mentions (its function's, the program's and
  the visitor's), the program's and the visitor's names that the functions it calls mention, and everything reached
  from them. The cost is a copy of what they hold when the group starts, so keep the group to the changes that must
  not stop half-way.
- `give back`, `stop the loop` and `skip to the next one` leave it as usual and keep its changes. It has no `if
  something goes wrong`: put it inside `try the following` to do something when it fails.
- The off-by-default [SQLite kept pair preview](ATOMIC-KEPT-PREVIEW.md) can also commit two admitted same-database collections inside one group, before its in-memory rollback boundary closes.
- In a site or an app no other rule sees a change half-made (section 9.7): rules that change what visitors share run
  one at a time.

### 10.2 Messages

| Situation | Example message |
|---|---|
| an unknown word | `I don't know the word "prnit". Did you mean "print"?` |
| a kind or field almost like one | `A shard has no "zon". Did you mean "zone"?` |
| a color, screen or button almost like one | `There is no "Stat" screen. Did you mean "Stats"?` |
| two readings | `This sentence can mean 2 different things: …` |
| a type conflict | `"age" holds a whole number, so it can't become text.` |
| outside a list | `There is no item 5: the list has 3 items.` |
| no entry | `There is no price of "milk".` |
| division by zero | `Division by zero.` |
| not a number | `"abc" is not a whole number.` |
| no file | `I can't read the file "notes.txt".` |

The compiler never chooses one of several readings by itself.

One check finds every sentence that can't be read (up to 20), not only the first: a sentence that fails is skipped, and if it would open a group (it starts with `if`, `while`, `for`, `repeat`, `try`, `when` or `until` and has no comma or colon outside quotes) the group is still counted as open, so its `that's all` does not give a second, false problem. They are printed one after another, each with its line. The types are checked only when every sentence could be read, and the first type problem is reported: later ones usually follow from it.

## 11. The standard library

### 11.1 The network

```text
fetch "https://api.example.com/items" into page.
send order to "https://example.com/orders" and remember the reply as answer.
send "plain text" to "https://example.com/notes".
```

- `fetch URL into name` makes a GET request and puts the body of the answer into text. An answer with status 400 or above is the runtime error `The request to URL failed with status 404.`; an address that can't be reached is `I couldn't reach URL.`
- `send X to URL` makes a POST request. A thing, list or table is sent as JSON (`Content-Type: application/json`); text is sent as it is, and as JSON when it looks like JSON.
- Network errors are caught with `try`.
- Append `, waiting at most 5 seconds, trying 3 times` to either request, after any
  `and remember the reply as …` clause. Use 1 to 60 whole seconds per attempt and 1 to 5 attempts, counting
  the first request. Omitted values are 60 seconds and one attempt. Retries back off exponentially with
  jitter after transient connection failures, HTTP 429 or HTTP 5xx. Use retries for POST only when the
  receiving service can safely handle repeats.
- An option such as `with the header "Authorization" set to the setting "API_KEY"` adds one header.
  Its value is printable ASCII text or a setting. Plain reserves the Host, Content-Length, Transfer-Encoding,
  Connection, Proxy-Authorization and Content-Type headers. A request with a custom header requires HTTPS
  or HTTP at `localhost` or `127.0.0.1`. It returns a network error on a redirect so the header stays
  with the original destination.

#### Email

```text
send an email to recipient with the subject "Update" saying "It's ready".
```

The address, subject and body are text. The address contains one ASCII mailbox with a dot-atom local
part and a domain made of letters, digits, dots and dashes. The subject has at most 180 UTF-8 bytes
and no ASCII control characters. The body has at most one million UTF-8 bytes. Plain sends UTF-8
plain text and encodes the subject and body for mail transport. Invalid input or failed delivery is
an error of kind `email`.

Set `SMTP_URL` to an `smtps://` URL or an `smtp://` URL that supports STARTTLS. The URL can contain
credentials. TLS verification stays enabled. Cleartext SMTP is supported only without credentials
on `localhost` or `127.0.0.1`. `SMTP_FROM` provides the sender address and defaults to `plain@localhost`.
With no `SMTP_URL`, Plain writes each message to a new private `.eml` file under `.plain-outbox`
and reports that action on stderr. There are no automatic email retries.

### 11.2 JSON

```text
set data to dune as json.                       → {"title": "Dune", "year": 1965}
set copy to data as a book.
set books to page as a list of books.
set counts to page as a table of numbers.
```

- `X as json` turns any value into JSON text. Fields of kinds are written with an underscore instead of a space: the field `first name` becomes the key `first_name`.
- `text as <type>` reads JSON straight into a type: `a book`, `a list of books`, `a table of numbers`, `a number`, `a decimal`, `text`, `a list of texts`. When reading, a field's key fits with an underscore or with a space.
- A missing key or a value of another type gives the zero of its type, not an error. Text that is not JSON is the runtime error `The text is not valid JSON.`

The optional [structural format library](standard-formats/README.md) uses the existing
Python function ABI for XML, YAML and TOML. It maps supported values to JSON text for
Plain's structural reads and preserves XML attributes and child order. It requires
Python 3.11 or later (and PyYAML for YAML); there is no new built-in syntax.

#### 11.2.1 JSON of a shape nobody declared

When the shape of the JSON is not known in advance, or only a few values are needed, they are read by a path, without a kind:

| Written | Result |
|---|---|
| `the text at the path "user.name" in data` | text (a JSON string) |
| `the number at the path "user.age" in data` | a whole number |
| `the decimal at the path "user.score" in data` | a decimal (any JSON number) |
| `the yes or no at the path "user.admin" in data` | yes/no |
| `the json at the path "orders.2" in data` | the part of the JSON, exactly as it is written there |
| `the items at the path "orders" in data` | a list of the items of a JSON list, each as JSON text (to read further) |
| `the texts at the path …`, `the numbers at the path …`, `the decimals at the path …` | a list of texts, whole numbers or decimals |
| `the keys at the path "user" in data` | the keys of a JSON object, in their order |
| `the shape at the path "user.email" in data` | `"object"`, `"list"`, `"text"`, `"number"`, `"yes/no"`, `"nothing"` or `"missing"` |

- A path is keys and item numbers joined with dots; items count from 1 (`"orders.2.total"`); `""` is the whole JSON. If an object has the same key twice, the first is found.
- The whole text must be valid JSON (RFC 8259), nested at most 500 deep. Errors are of kind `json`: `There is nothing at "user.email" in this JSON.`, `At "user.age" there is text, not a whole number.`, `At "price" there is 4.5, which is not a whole number.`, `At item 2 of "tags" there is a number, not text.` `the shape at the path` never fails on a missing path, so it can be checked first.
- A whole number must be written without a point or an exponent and fit in 64 bits. In a JSON string a lone half of a `\u` pair becomes `U+FFFD`.

### 11.3 Time

| Written | Result |
|---|---|
| `the current time` | a thing of kind `moment` with the fields `year`, `month`, `day`, `hour`, `minute`, `second` (whole numbers) and `weekday` (text, `Monday`) |
| `the current timestamp` | a whole number, seconds since 1970 |
| `the current time in milliseconds` | a whole number |
| `wait 2 seconds`, `wait 300 milliseconds` | a pause; the number can be a decimal |
| `the current moment` | text: the time now in UTC, `"2026-12-01T10:30:05Z"` |

#### 11.3.1 Dates and times

A date or a time is text in ISO 8601, so it prints, sorts, compares, goes into JSON and into a database as it is:

| Text | Means |
|---|---|
| `"2026-12-01"` | a date |
| `"2026-12-01T10:30:00"` (also with a space for `T`, or without `:00`) | a time, without a time zone |
| `"2026-12-01T10:30:00Z"`, `"2026-12-01T10:30:00+05:00"` | a moment: a time in UTC, or with its offset from UTC |
| `9:30`, `09:30:15` (written without quotes, or as `"09:30"`) | a time of day: the text `"09:30"`, `"09:30:15"`; hours go from 0 to 23 |

| Written | Result |
|---|---|
| `3 days after d`, `2 weeks before d` | `second(s)`, `minute(s)`, `hour(s)`, `day(s)`, `week(s)`, `month(s)`, `year(s)`; the count is a whole number |
| `the days between a and b` | a whole number (whole units, toward zero; negative if `b` is earlier), for any of the units above |
| `d in the time zone "Europe/Lisbon"` | the same moment as it is shown in that zone: `"2026-12-01T10:30:00+00:00"` |
| `d written in the format "DD.MM.YYYY"` | text; `YYYY`, `MM`, `DD`, `hh`, `mm`, `ss`, `Month` (`December`) and `Weekday` (`Tuesday`) are filled in, other letters stay |
| `"5.12.2026" read in the format "DD.MM.YYYY"` | `"2026-12-05"`; with `hh` or `mm` in the format a time; `MM`, `DD`, `hh`, `mm`, `ss` take one or two digits, `Month` and `Weekday` any letter case |

- Adding keeps the shape: a date stays a date (hours, minutes and seconds make it a time), a moment keeps its offset. Months and years keep the day if the month has it, otherwise the last day of the month: `1 month after "2026-01-31"` is `"2026-02-28"`.
- `in the time zone` takes a name from the time zone database (`"Europe/Berlin"`, `"America/New_York"`), `"UTC"` or an offset (`"+05:30"`). A moment is moved to the zone; a date or a time without a zone is taken as a time in that zone (`"2026-10-25T00:00:00" in the time zone "Europe/Berlin"` is `"2026-10-25T00:00:00+02:00"`). A time that a clock change skips is moved forward by the change.
- `between` with moments counts real time: from midnight to midnight in Berlin on the day the clocks go back is 25 hours. A date or a time without a zone can't be compared with a moment.
- Years are 1 to 9999. A date written in the program is checked when compiling; a wrong one met when running is an error of kind `date`: `The date "2026-02-30" is not understood.`, `I don't know the time zone "Mars/Base".`, `"5/12" is not a date written as "DD.MM.YYYY".`, `The date is outside the years 1 to 9999.`
- Time zones are read from the time zone database of the computer (`/usr/share/zoneinfo`) by Plain itself, the same way by the interpreter and by native programs. On a computer without it (Windows) only `"UTC"` and offsets work; WebAssembly sees it when the runtime gives it (`node tools/run-wasm.mjs` does).

#### 11.3.2 Ids

| Written | Result |
|---|---|
| `a new id` | text of 16 letters and digits, `"06F2Q8M1T0K7ZP3W"`, never the same twice |
| `a new id like "SHD-"` | the same with the text before it: `"SHD-06F2Q8M1T0K7ZP3W"` |

- An id is Crockford's base 32 (digits and capital letters without `I`, `L`, `O`, `U`): 10 letters for the
  milliseconds since 1970, then 6 random ones (30 bits) from the system's secure source. Ids sort by when they were
  made, so a list of them sorted is in the order they were made, and an id says nothing a visitor could guess the
  next one from.
- In one program each new id is greater than the one before, even within one millisecond and from work at the same
  time. Two programs can't make the same id unless they make it in the same millisecond and draw the same 30 random
  bits.
- `a new id` is read as an id only when the program has no kind named `id`.

### 11.4 The system

| Written | Result |
|---|---|
| `the environment variable "HOME"` | text; empty if there is no such variable |
| `run "ls -l"` | runs a shell command and waits for it to end |
| `run "ls -l" and remember the output as listing` | the same, with the command's output in text |
| `the exit code` | the exit code of the last command |

#### 11.4.1 Required settings

`the setting "API_KEY"` reads a secret from the process environment. The name uses letters, digits and
underscores and starts with a letter or underscore. Before running any part of the program, Plain checks
every named setting. It exits with all the missing or empty names on one line. `plain explain` lists the
required names without reading their values.

A setting is a separate type. It can be used directly with `is` or `is not` against another setting or text,
in an outgoing request header, or as a webhook signing key. Assigning, formatting, writing or replying
with a setting is a compile error. Supply values through the process environment.

## 12. Tools

| Command | What it does |
|---|---|
| `plain update` | installs the latest stable release when using a release installed by `install.sh` |
| `plain check FILE` | checks the program without building anything |
| `… check FILE --json` | the same as one JSON line: `{"ok": false, "file": "a.eng", "line": 3, "message": "…", "ambiguous": true}` or `{"ok": true, "file": "a.eng"}`; exit code 0 or 1. When there are several problems, the first is given as before and `"errors"` lists all of them, each with `file`, `line`, `message` and `ambiguous` |
| `plain check FILE --all-type-errors` | opt into additional [independent type diagnostics](TYPE-ERRORS.md). JSON and LSP share exact UTF-16 sentence ranges where recovery is proven; ordinary check and build are unchanged. |
| `plain explain FILE` | each sentence as the compiler read it, with its line; brackets show what goes with what: `say (price times 3) and then ((price times 0.15) rounded).` |
| `plain fmt FILE` | lays the program out the one standard way: two spaces for each level of the program's real structure, a long sentence's next lines one level deeper, comments with the sentence after them, no spaces at the ends of lines and no runs of empty lines. Words never change. If the Core IR would change, the file is left alone. `--check` only says whether `fmt` is needed (exit code 1) |
| `plain get FILE` | downloads the packages the program uses and writes `plain.lock` (sections 7.1 and 7.2) |
| `plain get --locked FILE` | restores a clean cache from the existing lock on GNU/Linux; never changes the lock |
| `plain audit FILE --advisories LOCAL.json` | read-only audit against a local advisory snapshot (section 7.2.1) |
| `plain docs PACKAGE X.Y.Z` | prints versioned explicitly exported definitions, comments and checked runnable examples (section 7.2) |
| `plain search WORD`, `plain publish FILE …` | the package registry (section 7.2) |
| `plain profile FILE`, `engc.py profile FILE` | run a Linux console program with cooperative CPU estimates (partial) |
| `plain build FILE --profile debug`, `plain build FILE --profile release` | native build with a separate output and a report of optimization flags |
| `plain build FILE --target wasm\|windows` | builds for another platform (section 12.1) |
| `plain deploy FILE user@host` | builds, installs and checks a site on a systemd server (section 12.2) |
| `plain test [FILE or DIRECTORY]`, `engc.py test [FILE or DIRECTORY]` | run app or function tests and report each result (section 12.3) |
| `plain debug FILE [ARGS...]`, `engc.py debug FILE [ARGS...]` | step through a program sentence by sentence (section 12.4) |
| `plain dap`, `engc.py dap` | start the local stdio Debug Adapter Protocol (section 12.4) |
| `plain mcp` | a Model Context Protocol server (stdio) for AI agents, with the tools `plain_check`, `plain_explain`, `plain_run` (with input, arguments and a time limit) and `plain_guide` |
| `plain lsp` | a Language Server Protocol server for editors: problems as you type, completion, hover, and [Go to Definition](editors/vscode/README.md#go-to-definition) and [Find All References](editors/vscode/README.md#find-all-references) and [confirmed automatic imports](editors/vscode/AUTO-IMPORTS.md) and [Rename Symbol](editors/vscode/README.md#rename-a-project-local-function) |
| `tools/playground.py` | the language's site with a playground: the server checks and compiles to WebAssembly, the program runs in the browser in a worker with no network and no files (`site/README.md`) |
| `editors/vscode` | the VS Code extension: highlighting from a TextMate grammar made from `lexicon.json` by `tools/make_grammar.py` (a test checks it is up to date), and the language server for problems, hover and completion (the program's own names, commands, functions and kinds, then the language's phrases) |

LSP uses UTF-16 positions. When the parser rejects a specific unknown word, the diagnostic
underlines that authored token, even after non-ASCII text or on the physical line of a continued
sentence. Errors without a safe token span keep their line-wide highlight. CLI text and
`check --json` retain their original line-based format.

After `set … to` on its own line, completion checks the document up to the cursor.
For an existing target it suggests visible global and current-function names of the same type.
For example, if `delivery` has a text field `courier`, `rider` is text and `count` is a number,
`set the courier of delivery to` suggests `rider`, not `count`. An error on the next line
does not affect this list. If the prefix cannot be checked, ordinary completion still applies.

With the cursor on the field prefix in `set the contact n of delivery to "new"`, completion offers fields
of the visible record type of `delivery`. It supports a simple receiver name and an empty or partial
ASCII field prefix in a standalone assignment sentence, including a local variable in the current
command and an assignment after another complete sentence on the same line. It reads only as far as the
assignment to resolve scope. Selecting a field replaces only its prefix, preserving the receiver and
everything to the right of the cursor. The range is in UTF-16 code units, even when an earlier sentence
on that line contains non-ASCII text. An unresolved receiver or a receiver without fields returns no
field suggestions.

`check --json`, `explain`, `fmt`, `get`, the lock file and the answers of the two servers are the same for `plain` and the reference `engc.py`, whose `run` command uses its interpreter. The guide for AI agents is `AGENTS.md`. The tests check every example in it.

On Linux and macOS, `plain update` fetches the latest stable GitHub release for an installation made with `install.sh` on the
computer's platform. It verifies the SHA-256 and the version printed by the staged binary before replacing
the installation directory. The existing launcher continues to point at that directory. Users who got
Plain through a different installation method update through that method.

For these release installations, `plain run` and `plain check` share a last-attempt timestamp under
`$XDG_CACHE_HOME/plain` or `~/.cache/plain`. They check at most once every 24 hours, with a two-second
network limit. A notice for a newer release goes to stderr, including for `check --json`. Failed
lookups are silent. `PLAIN_NO_UPDATE_CHECK=1` skips these lookups.

### 12.1 Other platforms

`plain build program.eng --target wasm` makes `program.wasm`, a WebAssembly program for WASI. Run it with any WASI runtime (`wasmtime program.wasm`) or with Node.js 22: `node tools/run-wasm.mjs program.wasm`. It sees the current folder as its files. It needs `wasi-libc` (Debian/Ubuntu: `apt install wasi-libc`). The tests build examples this way with both compilers and check that they print exactly what the native programs print. For the default process-lifetime heap, optional checked regions, and capability limits, see [WASI memory and host capabilities](WASI-MEMORY.md).

- `try` works (setjmp/longjmp become WebAssembly exceptions). Work `at the same time` and `in the background` is done one item after another, which gives the same results; there is no general garbage collector, so ordinary allocations are given back when the program ends.
- A program that fetches pages, serves a site, answers messages, uses a database, calls Python or C libraries, or runs other programs is refused with the reason.

On Windows x64, install the native `plain.exe` with `install.ps1` in PowerShell or `install.sh` in Git Bash. The installation bundles Zig and Boehm GC. `plain run program.eng` runs the compiled program and `plain build program.eng` keeps `program.exe`. Rerun the installer to update.

The current Windows runtime supports command-line programs. Sites, network access, databases, Python and C bindings, and launching other programs are outside its current support. Date conversions support UTC and numeric offsets on Windows.

On Linux, `plain build program.eng --target windows` cross-compiles with MinGW-w64 (`apt install mingw-w64`). Set `PLAIN_WINDOWS_GC` to a folder with `include/gc.h` and `lib/libgc.a`. Build bdwgc with `./configure --host=x86_64-w64-mingw32 --enable-threads=posix --disable-shared --with-libatomic-ops=none`. The cross toolchain uses emulated thread-local storage. The native Windows release uses Zig and the Windows C runtime.

### 12.2 Deploy a site

`plain deploy app.eng user@host` builds the site for the local machine's platform, uploads it over SSH,
and installs or updates the systemd service `plain-app` on the target. Run it from a Linux build machine
with the target architecture. The target needs systemd, curl, flock, the libraries the app uses and a
login that can run the installation as root with `sudo -n` or directly. SSH uses normal host-key checks.

The executable goes under `/opt/plain-app`. The service runs as a dedicated systemd user with working
directory `/var/lib/plain-app`, default port 8080, and optional settings in `/etc/plain/plain-app.env`.
Place assets and HTTPS credentials required by the app where its service can read them. The health check
uses the configured port and the loopback interface. For a site with built-in TLS, this local check
accepts a certificate issued for its public hostname. If the service fails to start or pass its check,
the installer restores the previous executable and unit when they exist.

For a disposable Linux loopback deployment spanning several native app instances,
the [Dispatch scaling rehearsal](LOCAL-SCALEOUT.md) uses readiness probes and
request draining over shared PostgreSQL. It does not change the SSH deployment command.

### 12.3 Tests in Plain

Run `plain test` (or `engc.py test`) from the project root to test its nested files.
You can also pass a directory. Discovery looks for local `.eng` files in path order,
skipping hidden directories, `plain-packages`, `node_modules`, `target`, `__pycache__`,
and symlink entries. Files without tests do not run. The command reports all test
files even when one fails, and exits nonzero if any test file fails.

Set `PLAIN_TEST_WORKERS` to 1–64 to run isolated screenless test cases concurrently.
The default and invalid values use one worker. Results remain in source order.
This setting never parallelizes app tests. Cases that deliberately share external resources should use one worker.

Set `PLAIN_LITERAL_SCREEN_WORKERS` to `2` or `4` to opt into that many app
test workers for static heading screens and simple button navigation. Use one statement per line, as in:

```plain
on the "Home" screen
  show a heading "Fresh".
that's all.
test "Title"
  expect the screen to show "Fresh".
that's all.
test "Navigation"
  open the "Home" screen.
  expect the screen to show "Fresh".
that's all.
```

In addition to the example's line forms, a literal `show a button "Next".`,
a literal tap handler whose body uses only `go to the "Other" screen.`,
and a field-free `tap "Next".` test step qualify. Quoted names must contain
only nonempty ASCII letters, digits, spaces, underscores or hyphens.
Other syntax (including comments), fixtures, snapshots, or `--app-coverage`
keep the whole file serial. Imports, other handlers, setup hooks, expressions,
and authored file, database, API, and session operations are not eligible. Each case still launches its own app on an ephemeral loopback
port in a fresh working directory. Results stay in source order. Unset the
flag to restore the serial default. This is not a sandbox for untrusted code.

#### Screenless IF branch coverage

To write a JSON report for one explicit screenless test file, use:

```sh
PLAIN_UNIT_COVERAGE=coverage.json plain test example.eng
PLAIN_UNIT_COVERAGE=coverage.json python3 engc.py test example.eng
```

The native compiler supports this report on Linux; the Python reference uses its
interpreter. The report covers explicitly authored prefix and postfix `if` arms
in ordinary test-file code and local imports. It uses physical source spans,
including distinct conditions on the same line. It does not measure statement
coverage, loop conditions, generated checks, remote imports or app actions.

This setting is ignored by `--property` and app snapshot tests, including
`--update-snapshot`: they neither create nor overwrite the report. For directory
discovery, each eligible file would write to the same destination, so use one
explicit test file when collecting coverage. If a test worker times out or exits
unsuccessfully, the report has `"complete": false` and an empty `points` list
instead of partial counts. The test command still reports the test failure.

This is the legacy version-1 branch report. For the separate version-2 reports
of selected statements and captured IF arms, see
[Authored screenless coverage previews](RETURN-COVERAGE-PREVIEW.md). Use one
preview flag at a time, with `PLAIN_UNIT_COVERAGE` unset.

#### Test-only local module replacements

For a screenless file that imports `use "rates.eng".`, run
`plain test suite.eng --mock '[["Unavailable","rates.eng","unavailable.eng"]]'`.
The Python entry point accepts the same option. Each row names one test, one
direct sibling import, and one sibling replacement source file. A named case
must exist exactly once. Other cases and ordinary `run` and `build` always use
the original source. A replacement is compiled under the imported module's
logical name, so it must expose the same functions the test uses. Compiler
diagnostics use that logical module name.

This mode accepts 1–16 rows and at most one replacement per case. Module filenames
use 1–60 ASCII letters, digits, underscores or hyphens plus `.eng`. Replacement
files must be regular, non-symlink UTF-8 files of at most 16 KiB and cannot import
other dependencies. Non-local and transitive import replacement is not supported.
Use `--mock` by itself on one explicit test file, not with application snapshots,
properties, fixtures, or project discovery. Unset `PLAIN_UNIT_COVERAGE` before
using mocks: coverage rejects replacements because the replacement and the original
share one logical source identity. Test setup and call logs still live
in the case's temporary working directory. Replacements are ordinary Plain code,
not a sandbox; use synthetic data and do not contact external services.

#### Integer-list properties

Use `plain test examples/property_tests/reverse.eng.in --property --seed 42 --cases 20`
(or replace `plain` with `python3 engc.py`). A template has exactly one `{{sample}}`
placeholder for a list of numbers and one screenless test with one equality expectation.
It runs each sample in the ordinary isolated screenless test runner. This option is for
a single explicit template, not project discovery or fixtures.

Samples start with the empty list and `[1, 2]` and then use a reproducible seed
(unsigned 32-bit, default 0). There are 2–100 cases (default 20), with up to 12
integer elements in −99..99. At the first failed expectation the runner tries deleting
one element, then simplifying values toward zero. It reports the seed, original sample,
and a locally reduced counterexample with a POSIX-shell replay command. `--replay '[0, 1]'`
checks only that list without further shrinking. A malformed template, compile failure,
or test process failure is reported as a runner error instead of a counterexample.
The intentionally wrong `reverse_once.eng.in` example reports `[0, 1]`.

#### Functions and libraries

A file without screens can test local functions or call functions from a library brought in with `use`.
Run `plain test examples/unit_tests/square.eng` or `engc.py test examples/unit_tests/square.eng`.

```text
to find the square of a number, give back the number times the number.
test "Square": expect the square of 3 to be 9.
test "Zero": expect 1 divided by 0 to raise "Division by zero.".
```

Change `9` to `8` here and the command exits 1 with `FAIL Square` and
`line 2: Expected 8, got 9.` The next case still runs. Values are compared as JSON, so
the number `9` and the text `"9"` differ. `to raise` matches an exact runtime error message.
A returned string, compile error, or failed setup is not an expected error.

The runner collects tests from the named file only. Each test runs setup again in a new process
and empty working directory, with a 15-second execution limit. Expectations share state within
a case. The runner compares their results after the case finishes and reports the first mismatch.
This is not a security sandbox: use only trusted code and avoid real services and absolute file paths.
Test assertions do not run under `run` or `build`.

To seed every case before setup, use `plain test suite.eng --fixtures '[["state.txt","fresh"]]'`.
Each case gets new copies in its temporary directory, even after a failed assertion.
The JSON array holds up to 16 [filename, text] pairs (32768 UTF-8 bytes total).
Use 1–60 ASCII letters, digits, underscores or hyphens followed by `.txt`.
No paths, reserved device names, case-insensitive duplicates or NULs.
Use synthetic data only, up to 4096 UTF-8 bytes per file.

#### Apps

To check a screen's visible main text, write
`expect the screen to match snapshot "home".` in an app test.
This compares whitespace-normalized screen text and one final newline with
`home.snapshot.txt` beside the source. Use
`expect the screen HTML to match snapshot "home".` to compare the rendered
`<main>…</main>` fragment (plus a final newline) with `home.snapshot.html`.
Only the server-generated form token is replaced with `[csrf]`; document metadata
and scripts outside the fragment are excluded. For a JSON response, write
`expect JSON at "/items" to match the snapshot "items".` The runner sends a
GET to the app under test over loopback and compares the JSON body with
`items.snapshot.json`. Object keys are sorted recursively and insignificant
whitespace is ignored; array order matters. Equivalent decimal spellings (such as
`1`, `1.0`, and `1e0`) compare equal without rounding. Nonzero numbers
with absolute values in `[1e-6, 1e16)` use fixed decimal notation; others use
scientific notation. Negative zero is written as `0`. Escaped Unicode is
decoded to characters. Duplicate object keys, nonfinite values, unpaired
surrogates, and input or canonical exponents with magnitude above 999999
are rejected. This checks the body, not its
Content-Type header. Names within a test file must be unique across formats,
ignoring case. Give tests in the same directory different names when they need
independently updated snapshots.
A mismatch shows the expected and actual content and leaves all
files untouched. Use `plain test app.eng --update-snapshot home` to create or
refresh exactly one named snapshot, only if the rest of the suite passes.
Names use 1–60 ASCII letters, digits, underscores, or hyphens, except reserved
device names (CON, PRN, AUX, NUL, COM0–COM9, LPT0–LPT9). Snapshot files
may be at most 1 MiB. See `examples/screen_snapshot`.

Write a group `test "A visitor can save"` with action and expectation sentences, followed by
`that's all.`. A test on one line starts with `test "Empty is refused":`.

```text
test "A visitor can save"
  open the "Home" screen.
  fill their name with "Ana".
  tap "Save".
  expect the popup "Saved.".
  expect the screen to show "Ana".
  expect their name to be "Ana".
that's all.
```

`tap "Save" with their name "Ana"` combines a fill and a tap. Follow an action with
`and expect the popup "Saved."` to put both on the same line. `expect the popup "…"` compares the entire
message. `expect the screen to show "…"` looks for text in the screen's main content.
`expect x to be y` compares the JSON values of two Plain expressions in visitor context. The compiler
checks these expressions for the `test` command. Each case starts at the app's home address with a new
visitor and an empty working directory. App setup runs again, including setup for relative database and
memory paths. Test cases use loopback HTTP in both execution modes. Their forms go through the
ordinary site routes. Use test settings when the app calls external services or uses absolute paths.

The opt-in [Linux mixed fixture preview](docs/mixed-fixture-preview.md) runs the supported app cases in isolated groups of up to four. Reports stay in source order; ordinary fixture runs keep their existing behavior.

The commands report every case in source order and identify a failed expectation by its source line,
expected value and actual value. A failure makes the command exit 1. `run` and `build` leave out test actions.

### 12.3.1 Optional native application object cache

On Linux with system Clang, opt in for `build` only. Create a dedicated, empty, private
directory outside the project (mode 0700) and set `PLAIN_OBJECT_CACHE` to its absolute
path. Never point it at downloaded, shared or untrusted data. Its contents are local
compiler artifacts, not authenticated files. Keep the directory private: object code
can contain source literals. Unset the variable to disable reuse.

The compiler still loads and checks every source and links a fresh executable. The cache
holds only the application's relocatable object or LTO bitcode, not the executable.
The key covers the loaded source and dependency contents, edition, emitted IR, compiler
backend, runtime object bytes, profile, flags, architecture and Clang identity. The two
compilers use distinct records. A missing or damaged record causes recompilation.
A cache hit or miss is reported on standard error. Unsafe directory permissions disable
the feature. Cross-compilation, bundled Zig, debugger sessions and other commands do
not use it. This is separate from the runtime C object cache.

### Cooperative CPU estimates (experimental, partial)

`plain profile FILE [ARGS...]` and `engc.py profile FILE [ARGS...]` build a temporary native
Linux console program and execute it with the supplied arguments. Only run code you trust.
Program output stays on stdout; stderr reports estimated main-thread CPU nanoseconds and sample
counts for up to 20 hot locations, labelled by source file, line and enclosing function.
The location table holds 2048 entries. Omitted estimates are combined into one row.

This is not a stack profiler. After a varying number of statement visits, the runtime charges the
CPU interval to the last observed statement. It also samples around explicit waits and at normal
exit. Sleeping wall time is excluded, but CPU spent preparing a wait may appear. Short programs,
long native operations and very small loops can give skewed results. Worker CPU, call stacks
and inclusive function time are not measured. Calls to the same statement through different callers
share one location. Function values (section 6.5) have expression bodies and do not get separate
statement locations; any named function statements they execute on the main thread still get
probes. Other commands and build profiles do not add probes.

### 12.4 Debug a program

For a native build on a non-Windows host, both compilers accept one explicit profile.
`plain build task.eng --profile debug` writes `task.debug` and uses `-O0 -g` without
link-time optimization. `plain build task.eng --profile release` writes `task.release`
and uses `-O3` for the application and `-O2` for the runtime, with link-time optimization
when the toolchain supports it. These profiles use separate cached runtime objects.
Each successful explicit build reports its flags on stderr. Use `-o FILE` to choose
another output. Omitting the profile keeps the ordinary optimized build and output
name. Profiles cannot be combined with `--target`.

The Debug executable runs normally without a prompt. The compiler flag `-g` requests
native debug information, not a Plain source map. For Plain source lines use the
separate interactive debugger. For example, given `set total to 6.` and `say total.`
on consecutive lines, `step` at the first line shows `line 2: say total.`.


`plain debug program.eng` builds a temporary native executable with a stop before each sentence.
`engc.py debug program.eng` uses the same command prompt in the interpreter. Pass the program's
arguments after the file name. The debugger writes to stderr, leaving the program's output on stdout.
Both the prompt and the program's `ask` sentences read from stdin.

| Debugger command | What it does |
|---|---|
| `step` (`s`) | Runs the current sentence and stops at the next one, including in a called command or function. |
| `next` (`n`) | Steps over calls unless a breakpoint is reached. |
| `continue` (`c`) | Runs until a breakpoint or the end. |
| `break N` (`b N`), `delete N` (`d N`) | Adds or removes a breakpoint at line N of the main file. |
| `show NAME` (also `print`, `p`), `names` | Prints one visible name or every visible name. |
| `where` (also `bt`) | Shows the source line and the active calls. |
| `explain` | Shows the compiler's reading of the current line. |
| `help` (`h`), `quit` (`q`) | Lists commands or stops the program. |

The debugger stops for an uncaught runtime error and allows inspecting globals. It executes parallel
expressions and background work in interpreter order while debugging so calls can be followed in order.
Site rule bodies run one at a time in a debug build. Regular builds leave out the debugger hooks.

## 13. The vocabulary

Every synonym is listed in `lexicon.json`; the edition is in its field `edition` (now 2026).

The rules of an edition:
- within an edition no phrase changes its meaning or disappears; articles, polite words, label words, number words, contractions, symbols and currencies don't change at all;
- new phrases can be added within an edition only if no program that compiled before is read differently (the examples and tests guard this);
- anything else is a new edition with its own snapshot.

The default edition is 2026. To preview 2027, put `--edition 2027` **before** `check`, `run`,
`build`, `ir`, `core` or `explain` in either CLI. For example: `plain --edition 2027 run flags.eng`.
These commands also accept explicit `--edition 2026`. Other commands do not accept the selector.
Arguments after the file in `run` and `debug` belong to the program. The selection applies to the
whole compilation, including imported sentences. It does not change the default or the package lock.

The 2027 snapshot (`editions/2027.json`) reserves the words `true` and `false` as yes/no literals.
They follow ordinary keyword capitalization rules. Quoted spellings are still text. For example,
`set enabled to true. if enabled, say "On".` prints `On`. In 2026 the bare words are not literals
and can still be used as names.

The [edition migration command](EDITION-MIGRATION.md) previews supported local-source
renames with `plain migrate-edition FILE --from 2026 --to 2027`. It performs no
in-place writes: optional `--write NEW_DIRECTORY` creates a separately checked
source tree. Unsupported or uncertain occurrences remain untouched and are
reported for manual review.

The snapshot of the edition is `editions/2026.json`; the `Editions` test checks the vocabulary against it.

See [the compatibility matrix](COMPATIBILITY.md) for CLI, library and data guarantees, the frozen release test gate, and deprecation or migration decisions.

For discussion and decisions, see [language RFCs](rfcs/README.md) and the
[worked boolean literal example](rfcs/examples/boolean-literals.md).

The independent [conformance samples](conformance/) pair small source files with expected
observations by edition. Their adapter protocol does not use either compiler's internal IR.

## 14. What is not there yet

- sites, the network, databases and Python in WebAssembly and Windows programs (12.1);
- native mobile apps: a site or an app can be installed on a phone's home screen (9.7.2, 9.7.4), but there is no build for the app stores;
- inline buttons under a message and sending a message to everyone.

The optional Linux incremental compilation preview is documented in
[INCREMENTAL-PREVIEW.md](INCREMENTAL-PREVIEW.md). It does not change Plain syntax,
ordinary frontend behavior, or the default language edition. Its closed subset
cached build and ordinary clean build must agree on output and diagnostics.
#### Debug Adapter Protocol

The wire format follows the [Debug Adapter Protocol](https://microsoft.github.io/debug-adapter-protocol/overview.html).

Start `python3 engc.py dap` or `plain dap` as a local stdio adapter. Both launch
the reference sentence debugger in a subprocess. The Rust launcher uses the
reference driver from a source checkout; for a standalone binary set
`PLAIN_DAP_DRIVER` to the matching checkout's `engc.py`, and optionally set
`PLAIN_PYTHON` to its Python executable. The native `plain debug FILE` prompt
is unchanged; the DAP run itself is interpreted.

With a DAP client send `initialize`, then `launch` with a local `.eng` path in
`program`. Optional properties are `args` (strings), `cwd` and `stopOnEntry`.
Without `cwd` the program runs in its file's directory. After the
`initialized` event, set source breakpoints and send `configurationDone`.
Positions are one-based and source paths are filesystem paths, including
imports. Use continue, step in, next and step out in thread 1. A stack frame
exposes read-only locals and globals; aggregate values are summaries and a
variable or frame reference lasts only for the current stop. Uncaught errors
can stop with their authored stack; continue then finishes with the error exit
code. `say` output is a DAP output event, not a line on the protocol stream.

This adapter is for command-line programs: it does not attach to a process,
listen on a socket, evaluate expressions, mutate variables, forward terminal
input or provide a sandbox. Launch only an authorized local program. A clean
client can exercise the adapter against `examples/debug_adapter/main.eng`:
place a breakpoint at line 3 of `leaf.eng`, inspect `subtotal` (9) and the
caller in `outer.eng`, then continue to output 19. The CLI wire test is
`python3 -m unittest discover tests -p test_dap.py`; set `PLAIN_RUST` to the
built binary to require both launchers.


### Offline route schematics

    show a routemap "D-101", 51.52, -0.15, opening the "Delivery" screen for north.

A route map shows one to sixteen stops. Repeat the four comma-separated properties
in route order: a label, latitude, longitude, and a target app screen (optionally
for a record). Coordinates accept signed decimal notation; latitude is -90 to 90,
longitude -180 to 180. Unreadable or out-of-bounds coordinates keep the stop link
and show an error, even without JavaScript; a route with an invalid point is not
plotted. Navigation remains subject to the target screen's existing access rules.

The built-in browser enhancement plots labelled links and joins their coordinates
in the given order using a local rectangular fit. It is a schematic, not a
basemap, navigation service, geocoder, street route, distance or antimeridian-aware
projection. The ordered stop list is always server-rendered with normal links.
No scripts, tiles or map-provider requests are fetched. Stop labels should be
short and distinct; nearby coordinates can overlap visually, so the text list
remains available.
