# The package registry

`index.json` lists the packages, their versions, the address of each file and its SHA-256. It is the registry
`plain` uses unless `PLAIN_REGISTRY` names another (SPEC section 7.2).

| Package | What it has |
|---|---|
| `stats` | Median, mode, spread, population and sample variance and standard deviation, and quantiles |
| `geometry` | points, `the distance from p to q`; circles, rectangles and triangles (one kind `figure`) with `the area of …` and `the perimeter of …` |
| `validate` | `if x is an email`, `a phone`, `an integer`, `numeric`, `a link`, `a postcode`, `a date`, `blank` |
| `csv` | `the fields of a line` (quotes and `""` inside them), `the csv line of a list`, `the rows of a text` |
| `parts` | parts for app screens: `show a page top with …`, `a number summary of …`, `a fact list of … and …`, `a step list of …`, `a bullet list of …`, `a tally of …`, `a share of … out of … titled …` |
| `calendar` | `if day is a weekend`, `the month start of …`, `the month end of …`, `the days in the month of …`, `the age on a day of someone born on a birthday`, `the working days from … to …` |

```text
use the package "stats" version "1".
use the package "validate".

say the median of (3, 1 and 2).
if "ana@example.com" is an email, say "an email".
```

Run `plain get program.eng` once: it downloads the packages, checks their SHA-256 and writes `plain.lock`.
`plain search WORD` finds packages.

## Stats 1.1.0

The population variance and standard deviation keep their previous behavior.
Use `the sample variance of values` and `the sample standard deviation of
values` for the sample estimates. Both return decimals and report a math
error for fewer than two values. Sample variance divides by the number of
values minus one.

`the quantile of values at 0.5` returns a decimal and agrees with the
median for ordinary finite numeric data. Quantiles interpolate between
neighbors in a sorted copy at the zero-based rank `probability * (count - 1)`.
The endpoints select the minimum and maximum. An empty list or a
probability outside the closed interval from zero to one (including NaN)
reports a math error.

## Adding a package or a version

1. Put the file at `packages/<name>/<version>/<name>.eng`. Its first line is `Note: <name>: what it has.`; that is
   the description `plain search` shows. A package holds kinds and definitions, not sentences that run.
2. Put a program that uses it at `tests/<name>.eng` (with `use "../packages/<name>/<version>/<name>.eng".`) and
   what it prints at `tests/<name>.expected`.
3. Run `python3 tools/registry.py` to write `index.json`, and the tests (`StarterPackages` checks the index, runs
   every test program in the interpreter and both compilers, and goes through the registry with `get` and `run`).

A version never changes once it is published: a change is a new version folder. The addresses point at the `main`
branch of this repository on GitHub.
