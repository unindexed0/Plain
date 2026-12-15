"""Write a large Plain program for timing the compilers: python3 bench/compile/make_big.py 300 > big.eng
Each part has a kind, three functions, a command, lists, a table, loops and conditions (about 40 lines)."""

import sys

WORDS = ["apple", "brook", "cedar", "delta", "ember", "fjord", "grove", "harbor", "island", "juniper", "kestrel",
         "lagoon", "meadow", "nectar", "orchid", "prairie", "quartz", "raven", "summit", "tundra", "umber", "valley",
         "willow", "xenon", "yarrow", "zephyr"]


def name(i):
    """apple, brook, ..., zephyr, applebrook, ...: a different word for every part."""
    out = WORDS[i % len(WORDS)]
    i //= len(WORDS)
    while i:
        out += WORDS[i % len(WORDS)]
        i //= len(WORDS)
    return out


def part(i):
    n = name(i)
    return f"""Note: part {i}.
a {n} has a label, a size (number), a weight (decimal) and some tags (a list of texts).

to find the {n} score of a thing and a bonus
  set total to the size of the thing times 3.
  if the weight of the thing is more than 2.5, add 10 to total.
  otherwise add 1 to total.
  for every tag in the tags of the thing
    if tag starts with "a", add 2 to total.
  that's all.
  give back total plus the bonus.
that's all.

to find the {n} mean of some values
  if the number of items in the values is 0, give back 0.0.
  give back (the sum of the values) divided by (the number of items in the values).
that's all.

to list {n} details for a thing
  say "{n}:" and then the label of the thing and then (the {n} score of the thing and 1).
that's all.

set {n}x list to an empty list.
for every {n}k from 1 to 5
  add a new {n} with label ("{n} " and then {n}k), size {n}k, weight {n}k times 0.75 and tags ("alpha" and "beta") to {n}x list.
that's all.
set {n}x sizes to the size of {n}one for every {n}one in {n}x list.
set {n}x big to every {n}one in {n}x list where the size of {n}one is at least 3.
set {n}x found to the number of items in {n}x big.
the tally of "{n}" is {n}x found.
for every {n}one in {n}x big, list {n} details for {n}one.
say "mean" and then ((the {n} mean of (the weight of {n}one for every {n}one in {n}x list)) with 2 decimals).
set {n}x best to the {n}one in {n}x list with the largest weight.
say the label of {n}x best and then the sum of {n}x sizes.
"""


def main():
    parts = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    print("".join(part(i) for i in range(parts)), end="")
    print('for every key in the tally, say key and then (the tally of key).')


if __name__ == "__main__":
    main()
