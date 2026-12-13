# How fast the compilers are on large programs

`make_big.py N` writes a program of N parts. Each part (34 lines) has a kind of its own, two functions, a command,
lists, a table, loops, conditions and list comprehensions, so the program grows the way a real one does: more
kinds, functions and names, not only more lines.

```bash
python3 bench/compile/make_big.py 300 > big.eng      # 10,201 lines
time plain check big.eng
time python3 engc.py check big.eng
```

`check` parses, resolves every name and infers every type, which is what `run`, `build` and the editor wait for.

## Results

A cloud container, one core; `plain` built with `cargo build --release`.

| Lines | `plain check` before | `plain check` now | `engc.py check` before | `engc.py check` now |
|---|---|---|---|---|
| 3,401 | 0.61 s | 0.14 s | 2.3 s | 1.1 s |
| 10,201 | 3.1 s | 0.46 s | 20.6 s | 2.9 s |
| 34,001 | 39.9 s | 1.6 s | — | 12.3 s |

The time used to grow with the square of the program; now it grows about in step with it.

## What made it slow, and what was changed

- Every word was compared with every name of several words and every field of every kind. Now they are found
  by their first word.
- Every word was compared with every command and function. They are now indexed by their first word (and by the
  word after the first value, for functions written after a value).
- Each function body copied the list of all global names it may see. It now keeps how many there were.
- To find generic functions, each function is checked on its own; each of those checks made the types of every
  kind and every function, and copied the tables of kinds and functions. Now it makes only what the function
  uses and shares the tables.
- Solved type constraints were taken out of the middle of a list one by one (`plainc` still does, which is cheap
  in Python); `plain` marks them and removes them all at the end of a round.

None of this changes what a program means or any message: the tests check that both compilers still give the
same Core IR, LLVM IR, explanations and errors for every example.
