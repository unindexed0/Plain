import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import engc  # noqa: E402
from mock_telegram import MockTelegram, say  # noqa: E402
from plainc.core import dump_program  # noqa: E402
from plainc.errors import AmbiguityError, EngError  # noqa: E402

EX = os.path.join(ROOT, "examples")
BOTS = os.path.join(ROOT, "tests", "fixtures", "bots")
BUILD = tempfile.mkdtemp(prefix="plain-tests-")


def src(name):
    with open(os.path.join(EX, name), encoding="utf-8") as f:
        return f.read()


def run_text(text, argv=(), inp=""):
    out = io.StringIO()
    engc.run(engc.compile_source(text), argv, out, io.StringIO(inp))
    return out.getvalue()


def core(text):
    return dump_program(engc.compile_source(text).prog)


def native(text, argv=(), inp="", cwd=None, file="prog.eng"):
    """Build text into an executable and run it: (stdout, stderr, exit code)."""
    path = os.path.join(BUILD, file)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    exe = path[:-4]
    engc.build(engc.compile_file(path), exe)
    p = subprocess.run([exe, *argv], input=inp, capture_output=True, text=True, cwd=cwd or BUILD)
    return p.stdout, p.stderr, p.returncode


def interpreted(text, argv=(), inp="", cwd=None, file="prog.eng"):
    path = os.path.join(BUILD, file)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    p = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "run", path, *argv], input=inp,
                       capture_output=True, text=True, cwd=cwd or BUILD)
    return p.stdout, p.stderr, p.returncode


class SameMeaning(unittest.TestCase):
    def test_no_greater_than_is_inclusive(self):
        for x, expected in ((4, "yes"), (5, "yes"), (6, "no")):
            with self.subTest(x=x):
                text = f'set x to {x}.\nif x is no greater than 5, say "yes".\notherwise, say "no".\n'
                self.assertEqual(core(text), core(text.replace("is no greater than", "is at most")))
                self.assertEqual(run_text(text), expected + "\n")

    def test_whole_number_sum_wraps(self):
        text = (
            'set high to 9223372036854775807.\n'
            'set low to 0 - high - 1.\n'
            'say the sum of (high and 1).\n'
            'say the sum of (low and -1).\n'
            'say the sum of (high, 4 and -4).\n'
            'say the sum of (high, high and high).\n'
            'say the sum of (every n in (1 and 2) where n is greater than 3).\n'
            'say the sum of (1.50 and 2.25).\n'
        )
        expected = "-9223372036854775808\n9223372036854775807\n9223372036854775807\n9223372036854775805\n0\n3.75\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text), (expected, "", 0))

    def test_whole_number_arithmetic_wraps_at_the_boundary(self):
        text = (
            'set low to 0 - 9223372036854775807 - 1.\n'
            'say low / -1.\n'
            'say low mod -1.\n'
            'say the absolute value of low.\n'
            'say (-1) ^ 65.\n'
            'say (-1) ^ 66.\n'
            'say 0 ^ 0.\n'
            'say 3 ^ 20.\n'
            'try to say 2 ^ -1, and if that fails, say the error kind.\n'
            'try to say 1 / 0, and if that fails, say the error kind.\n'
            'say -7 / 2 and then -7 mod 2.\n'
            'say 5 ^ 9223372036854775807.\n'
        )
        expected = (
            '-9223372036854775808\n'
            '0\n'
            '-9223372036854775808\n'
            '-1\n'
            '1\n'
            '1\n'
            '3486784401\n'
            'math\n'
            'math\n'
            '-3 -1\n'
            '-3689348814741910323\n'
        )
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text), (expected, "", 0))

    def test_hello_variants_share_core_ir(self):
        expected = 'Repeat(Int(5))\n  Print(Text("Hello"))'
        for name in ("hello_print.eng", "hello_repeat.eng", "hello_say.eng", "hello_plain.eng"):
            self.assertEqual(core(src(name)), expected, name)

    def test_more_spellings(self):
        expected = core("say Hello 5 times")
        for text in ("SHOW 'Hello' FIVE TIMES.",
                     "display the text 'Hello' 5 times",
                     "do the following five times.\nsay Hello.\nthat's all.",
                     "repeat 5 times say Hello"):
            self.assertEqual(core(text), expected, text)

    def test_number_words(self):
        self.assertEqual(run_text("say twenty-one."), "21\n")
        self.assertEqual(run_text("say one hundred and five."), "105\n")
        self.assertEqual(run_text("say hi twice."), "hi\nhi\n")


class Language(unittest.TestCase):
    def test_arithmetic(self):
        self.assertEqual(run_text("say 1 + 2 * 3."), "7\n")
        self.assertEqual(run_text("say (1 plus 2) times 3."), "9\n")
        self.assertEqual(run_text("say 10 minus 3 minus 2."), "5\n")
        self.assertEqual(run_text("say 7 / 2. say 7.0 / 2. say -7 mod 2. say 2 to the power of 10."),
                         "3\n3.5\n-1\n1024\n")
        self.assertEqual(run_text("say the remainder of 17 divided by 5. say 17 mod 5."), "2\n2\n")

    def test_decimals(self):
        self.assertEqual(run_text("set total to 0. add 0.5 to total. say total. say 2.5 rounded. say 10 / 4.0."),
                         "0.5\n3\n2.5\n")
        self.assertEqual(run_text("say the square root of 16. say 3.7 rounded down. say 3.2 rounded up."),
                         "4.0\n3\n4\n")

    def test_text(self):
        self.assertEqual(run_text('say "Hello" in uppercase. say "ÉLÈVE" in lowercase.'), "HELLO\nélève\n")
        self.assertEqual(run_text('say the words of "a b  c" joined with "-".'), "a-b-c\n")
        self.assertEqual(run_text('say "banana" with "a" replaced by "o". say "  x  " trimmed and then "|".'),
                         "bonono\nx |\n")
        self.assertEqual(run_text('say the number of letters in "café". say letter 4 of "café".'), "4\né\n")
        self.assertEqual(run_text('say "42" as a number plus 1. if "1.5" is a number, say "yes".'), "43\nyes\n")

    def test_lists(self):
        text = ('the guests are "Ana", "Bob" and "Dana". add "Eve" to the guests. remove "Bob" from the guests. '
                'say the guests. sort the guests. reverse the guests. say item 1 of the guests. '
                'say the number of items in the guests. if the guests contain "Ana", say "Ana is here".')
        self.assertEqual(run_text(text), "Ana, Dana and Eve\nEve\n3\nAna is here\n")
        self.assertEqual(run_text("set s to 3, 5 and 8. say the sum of s. say the largest of s. say items 2 to 3 of s."),
                         "16\n8\n5 and 8\n")

    def test_tables(self):
        text = ('the price of "coffee" is 900. the price of "tea" is 600. '
                'if the price of "juice" is unknown, say "no juice". say the price. '
                'add 1 to the count of "x". add 1 to the count of "x". say the count of "x".')
        self.assertEqual(run_text(text), "no juice\ncoffee: 900, tea: 600\n2\n")

    def test_loops(self):
        self.assertEqual(run_text("for every n from 3 to 1, say n."), "3\n2\n1\n")
        text = ("set n to 0.\nas long as n is less than 100\nincrease n by 7.\n"
                "if n is more than 30, stop the loop.\nthat's all.\nsay n.\n"
                "for every k from 1 to 5\nif the remainder of k divided by 2 is 0, skip to the next one.\nsay k.\n"
                "that's all.\n")
        self.assertEqual(run_text(text), "35\n1\n3\n5\n")

    def test_functions(self):
        text = ("to greet someone, say \"Hi\" and then someone.\ngreet \"Ana\".\n"
                "to find the factorial of a number\n  if the number is at most 1, give back 1.\n"
                "  give back the number times the factorial of (the number minus 1).\nthat's all.\n"
                "say the factorial of 10.\n"
                "to find a number doubled, give back the number times 2.\nsay 21 doubled.\n")
        self.assertEqual(run_text(text), "Hi Ana\n3628800\n42\n")

    def test_if_block_with_otherwise_if(self):
        text = "set x to 2.\nif x is 1, say one.\notherwise, if x is 2\nsay \"second\".\nsay \"really\".\nthat's all.\n"
        self.assertEqual(run_text(text), "second\nreally\n")

    def test_it_and_comments(self):
        self.assertEqual(run_text("Note: a comment.\n# another\nset x to 4. double it. say it."), "8\n")

    def test_arguments_and_input(self):
        self.assertEqual(run_text("say the arguments.", ["a", "b"]), "a and b\n")
        out = run_text('ask "Age?" and remember the answer as age. say age plus 1.', inp="x\n41\n")
        self.assertEqual(out, "Age? Please type a whole number.\nAge? 42\n")


class Objects(unittest.TestCase):
    BOOK = 'a book has a title, an author and a year.\n'

    def test_fields_and_printing(self):
        text = self.BOOK + ('set dune to a new book with title "Dune", author "Frank Herbert", and year 1965.\n'
                            "say the title of dune. say dune's author. add 1 to the year of dune. say dune.\n")
        self.assertEqual(run_text(text), "Dune\nFrank Herbert\nbook (title: Dune, author: Frank Herbert, year: 1966)\n")

    def test_methods_and_lists_of_things(self):
        text = self.BOOK + ('to describe a book, say the title of the book and then "(" and then the year of the book '
                            'and then ")".\nset shelf to an empty list.\n'
                            'add a new book with title "Emma" and year 1815 to shelf.\n'
                            'for every book in shelf, describe book.\n')
        self.assertEqual(run_text(text), "Emma (1815)\n")

    def test_nothing(self):
        text = ("a node has a value and a next.\nset n to a new node with value 1.\n"
                "if the next of n is nothing, say \"end\".\nset the next of n to n.\n"
                "if the next of n is not nothing, say \"loop\".\nsay n.\n")
        self.assertEqual(run_text(text), "end\nloop\nnode (value: 1, next: node (value: 1, next: node (value: 1, "
                                         "next: node (...))))\n")

    def test_generic_functions(self):
        text = ("to find the first of some things, give back item 1 of the things.\n"
                "to find the twofold of a number, give back the number times 2.\n"
                'say the first of (5, 6 and 7) and then the first of ("a" and "b").\n'
                "say the twofold of 21 and then the twofold of 1.25.\n")
        self.assertEqual(run_text(text), "5 a\n42 2.5\n")

    def test_object_errors(self):
        with self.assertRaises(EngError):
            engc.compile_source(self.BOOK + 'set b to a new book with title "x".\nset the title of b to 5.\n')
        text = ("a node has a value and a next.\nset n to a new node with value 1.\n"
                "set m to a new node with value 2 and next n.\nsay the value of the next of n.\n")
        a, b = interpreted(text), native(text)
        self.assertEqual(a, b)
        self.assertIn("There is no node here: it is nothing.", a[1])


class ConditionalCount(unittest.TestCase):
    def test_empty_none_and_mixed(self):
        self.assertEqual(run_text(src("count_orders.eng")), "0\n0\n2\n")

    def test_names_and_pronoun_are_preserved(self):
        text = src("count_orders.eng") + """set item to 42.
say how many orders are overdue.
say it.
say item.
say how many items are in orders.
"""
        self.assertEqual(run_text(text), "0\n0\n2\n2\n42\n42\n3\n")

    def test_requires_a_defined_adjective_and_whole_print_phrase(self):
        for tail in ("unlisted", "overdue plus 1"):
            with self.subTest(tail=tail), self.assertRaises(EngError):
                engc.compile_source(src("count_orders.eng") + f"say how many orders are {tail}.")


class ListsAndErrors(unittest.TestCase):
    def test_sort_filter_map_best(self):
        text = ("set scores to 40, 95, 70 and 95.\nsort scores from highest to lowest.\nsay scores.\n"
                "say n times 2 for every n in scores where n is more than 50.\n"
                "set words to \"ccc\", \"a\" and \"bb\".\nsort words by the length of each.\nsay words.\n"
                "say the w in words with the largest length of w.\n")
        self.assertEqual(run_text(text), "95, 95, 70 and 40\n190, 190 and 140\na, bb and ccc\nccc\n")

    def test_try_and_fail(self):
        text = ("try the following.\n  say item 9 of (1 and 2).\nif something goes wrong\n"
                "  say \"caught:\" and then the error.\nthat's all.\n"
                "try to fail with \"boom\", and if that fails, say the error.\n"
                "set total to 0.\nfor every n from 1 to 5\n  try the following.\n    add n to total.\n"
                "    if n is 3, stop the loop.\n  that's all.\nthat's all.\nsay total.\n")
        expected = "caught: There is no item 9: the list has 2 items.\nboom\n6\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_uncaught_fail(self):
        a, b = interpreted('fail with "bad input".\n'), native('fail with "bad input".\n')
        self.assertEqual(a, b)
        self.assertEqual(a[1], "prog.eng, line 1:\nbad input\n")

    def test_long_sentences(self):
        self.assertEqual(run_text('say "one," and then\n  "two" and then "three"\n  and then "four".\n'),
                         "one, two three four\n")


class FunctionValues(unittest.TestCase):
    def test_make_apply_and_copy(self):
        text = ("set f to a function that turns x into x times 2.\n"
                "set g to a function that takes a1 and b1 and gives back a1 minus b1.\n"
                "set k to 1.\nset h to a function that turns n into n plus k.\nset k to 100.\n"
                "say f applied to 21 and then g applied to 10 and 4 and then h applied to 1.\n"
                "say f.\n")
        expected = "42 6 2\nfunction\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_higher_order_and_closures_in_functions(self):
        text = ("to find the maker of a step\n  set base to step times 10.\n"
                "  give back a function that turns x into x plus base.\nthat's all.\n"
                "to find the result of a rule on a value, give back the rule applied to the value.\n"
                "set m to the maker of 2.\nsay the result of m on 1.\n"
                "say the result of (a function that turns w into w in uppercase) on \"ok\".\n"
                "set curry to a function that turns a1 into a function that turns b1 into a1 minus b1.\n"
                "say (curry applied to 10) applied to 3.\n")
        expected = "21\nOK\n7\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_empty_function_fails_the_same_way(self):
        with self.assertRaises(EngError):
            engc.compile_source("set f to 5.\nsay f applied to 1.\n")
        text = ("a rule has a name and a check.\nset ok to a function that turns n into n is 1.\n"
                "set r to a new rule with check ok.\nset e to a new rule.\n"
                "say the check of r applied to 1.\nsay the check of e applied to 1.\n")
        a, b = interpreted(text), native(text)
        self.assertEqual(a, b)
        self.assertEqual(a[0], "true\n")
        self.assertIn('"the check of e" holds no function yet.', a[1])

    def test_body_runs_to_the_end_of_the_sentence(self):
        self.assertEqual(core("set f to a function that turns n into n is more than 10."),
                         "Assign(Var(f), Lambda(n; Cmp(>, Var(n), Int(10))))")
        with self.assertRaises(EngError) as e:
            engc.compile_source("say a function that turns x into x plus 1 applied to 3.\n")
        self.assertIn("put it in brackets", e.exception.message)


class KindsOfKinds(unittest.TestCase):
    ZOO = ("an animal has a name.\na dog is a kind of animal that has a breed.\na cat is a kind of animal.\n"
           "to describe an animal, say \"animal\" and then the name of the animal.\n"
           "to describe a dog, say \"dog\" and then the name of the dog and then the breed of the dog.\n")

    def test_versions_by_real_kind(self):
        text = self.ZOO + ("set zoo to (a new dog with name \"Rex\" and breed \"lab\") and (a new cat with name \"Tom\").\n"
                           "for every a2 in zoo, describe a2.\nsay zoo.\n"
                           "for every a2 in zoo\n  set d to a2 is a dog.\n  set c to a2 is not a cat.\n"
                           "  set e to a2 is an animal.\n  say d and then c and then e.\nthat's all.\n")
        expected = ("dog Rex lab\nanimal Tom\ndog (name: Rex, breed: lab) and cat (name: Tom)\n"
                    "true true true\nfalse false true\n")
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_as_a_checks_the_kind(self):
        text = self.ZOO + ("set pet to a new animal.\nset pet to a new cat with name \"Tom\".\n"
                           "say the breed of (pet as a dog).\n")
        a, b = interpreted(text), native(text)
        self.assertEqual(a, b)
        self.assertIn('"pet" is a cat, not a dog.', a[1])

    def test_fields_later_and_json(self):
        text = ("a thing2 is a kind of thing.\nan item is a kind of thing2.\nan item has a price.\n"
                "set i to a new item with price 5.\nsay i.\nsay i as json.\nsay (i as json) as an item.\n")
        expected = 'item (price: 5)\n{"price": 5}\nitem (price: 5)\n'
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_kind_named_like_a_part_of_time(self):
        """A kind called "day" does not change the day of the current moment."""
        text = ('a day has a date and a weight (decimal).\nset d to a new day with date "x" and weight 1.5.\n'
                "say the weight of d.\n")
        self.assertEqual(run_text(text), "1.5\n")
        self.assertEqual(native(text)[0], "1.5\n")

    def test_kind_errors(self):
        for text in ("a dog is a kind of beast.\n", "a dog is a kind of cat.\na cat is a kind of dog.\n",
                     "an animal has a name.\na dog is a kind of animal that has a name.\n",
                     "an animal has a name.\na dog is a kind of animal.\na car has a model.\n"
                     "set xs to (a new dog) and (a new car).\n"):
            with self.assertRaises(EngError):
                engc.compile_source(text)


class AtTheSameTime(unittest.TestCase):
    WORK = ("to find the steps of a start\n  set n to start.\n  set steps to 0.\n"
            "  as long as n is more than 1\n    if n mod 2 is 0, halve n.\n    otherwise set n to 3 * n + 1.\n"
            "    add 1 to steps.\n  that's all.\n  give back steps.\nthat's all.\n")

    def test_values_in_order_and_filters(self):
        text = self.WORK + ("set starts to 27, 97, 871 and 6171.\nset k to 10.\n"
                            "say the steps of s for every s in starts, at the same time.\n"
                            "say s * k for every s in starts where s is more than 100 at the same time.\n"
                            "say every s in starts where s mod 2 is 1 in parallel.\n"
                            "say (w in uppercase and then \"!\") for every w in (\"a\" and \"b\") at the same time.\n")
        expected = "111, 118, 178 and 261\n8710 and 61710\n27, 97, 871 and 6171\nA! and B!\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_first_error_by_position(self):
        text = ("set xs to 5, 0, 7 and 0.\n"
                "try to say 10 / x for every x in xs at the same time, and if that fails, say \"caught:\" and then the error.\n"
                "say 10 / x for every x in xs at the same time.\n")
        a, b = interpreted(text), native(text)
        self.assertEqual(a, b)
        self.assertEqual(a[0], "caught: Division by zero.\n")
        self.assertEqual(a[1], "prog.eng, line 3:\nDivision by zero.\n")

    def test_work_must_not_change_anything(self):
        for body in ("  say number.\n", "  add number to seen.\n", "  run \"true\".\n", "  set total to 1.\n"):
            text = ("set seen to an empty list.\nset total to 0.\nto find the noisy of a number\n" + body +
                    "  give back number.\nthat's all.\nsay the noisy of n for every n in (1 and 2) at the same time.\n")
            with self.subTest(body=body), self.assertRaises(EngError) as e:
                engc.compile_source(text)
            self.assertIn("Work done at the same time may only work out values", e.exception.message)
        with self.assertRaises(EngError):
            engc.compile_source("for every n in (1 and 2) at the same time, say n.\n")


class Money(unittest.TestCase):
    def test_exact_and_rounding(self):
        text = ("set price to 1999 euros.\nsay price * 3 and then (price * 0.15) rounded.\n"
                "say (price / 3) rounded and then (price / 3) rounded up and then (price / 3) rounded down.\n"
                "say (-7 dollars / 2) rounded and then (-7 dollars / 2) rounded down.\n"
                "set prices to 900 euros, 1500 euros and 1400 euros.\n"
                "say the sum of prices and then the largest of prices and then the average of prices rounded.\n"
                "if 0.1 dollars + 0.2 dollars is 0.3 dollars, say \"exact\".\n"
                "say 19.99 dollars / 2.5 dollars and then 500 yen and then 19.99 dollars as json.\n"
                "say \"{\\\"p\\\": 2.5}\" as a table of decimals.\n")
        expected = ("5997.00 euros 299.85 euros\n666.33 euros 666.34 euros 666.33 euros\n"
                    "-3.50 dollars -3.50 dollars\n3800.00 euros 1500.00 euros 1266.67 euros\nexact\n"
                    "7.996 500 yen 19.99\np: 2.5\n")
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_whole_money_overflow_is_catchable(self):
        text = (
            'set high to 9223372036854775807.\n'
            'set low to 0 - high - 1.\n'
            'say high yen and then low yen.\n'
            'say high + 1.\n'
            'set ceiling to high yen.\n'
            'set floor to low yen.\n'
            'try to say ceiling + 1 yen, and if that fails, say the error kind.\n'
            'try to say floor - 1 yen, and if that fails, say the error kind.\n'
            'try to say floor * -1, and if that fails, say the error kind.\n'
            'try to say 2 * ceiling, and if that fails, say the error kind.\n'
            'try to say high dollars, and if that fails, say the error kind.\n'
            'say ceiling - 1 yen and then floor + 1 yen.\n'
            'say 0 * floor and then 1 * ceiling.\n'
        )
        expected = (
            '9223372036854775807 yen -9223372036854775808 yen\n'
            '-9223372036854775808\n'
            'money\n'
            'money\n'
            'money\n'
            'money\n'
            'money\n'
            '9223372036854775806 yen -9223372036854775807 yen\n'
            '0 yen 9223372036854775807 yen\n'
        )
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text), (expected, "", 0))

    def test_whole_money_overflow_reports_source(self):
        text = 'say "before".\nset amount to 90000000000000000 dollars.\nsay amount * 2.\n'
        for execute in (interpreted, native):
            with self.subTest(execute=execute.__name__):
                out, err, status = execute(text, file="money_overflow.eng")
                self.assertNotEqual(status, 0)
                self.assertEqual(out, "before\n")
                self.assertIn("money_overflow.eng, line 3: This amount of money is too large.", " ".join(err.split()))

    def test_money_sum_checks_final_total(self):
        text = (
            'set high to 9223372036854775807.\n'
            'set low to 0 - high - 1.\n'
            'set maximum to high yen.\n'
            'set minimum to low yen.\n'
            'set surplus to maximum and 1 yen.\n'
            'set deficit to minimum and -1 yen.\n'
            'set cancelling to maximum, 1 yen and -1 yen.\n'
            'set ordinary to 1.25 dollars, -0.25 dollars and 2.00 dollars.\n'
            'say the sum of ordinary.\n'
            'try to say the sum of surplus, and if that fails, say the error kind.\n'
            'try to say the sum of deficit, and if that fails, say the error kind.\n'
            'say the sum of cancelling.\n'
            'say the sum of (every value in ordinary where value is greater than 10 dollars).\n'
            'say the sum of (minimum and 0 yen).\n'
            'say the sum of (2 and 3).\n'
        )
        expected = "3.00 dollars\nmoney\nmoney\n9223372036854775807 yen\n0.00 dollars\n-9223372036854775808 yen\n5\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text), (expected, "", 0))

    def test_json_into_money(self):
        text = ("an offer has a title and a price (number).\nset o to a new offer with title \"x\".\n"
                "set the price of o to 3.\nsay o as json.\n")
        self.assertEqual(run_text(text), native(text)[0])

    def test_money_must_be_rounded_and_kept_apart(self):
        for text in ("set p to 10 dollars.\nsay p * 0.15.\n", "set p to 10 dollars.\nset q to p / 3.\n",
                     "say 5 dollars + 3.\n", "say 5 dollars + 3 euros.\n", "say 19.999 dollars.\n",
                     "say 5 dollars * 2 dollars.\n", "if 10 dollars / 3 is 1 dollars, say 1.\n"):
            with self.subTest(text=text), self.assertRaises(EngError):
                engc.compile_source(text)


class OwnWords(unittest.TestCase):
    def test_adjectives_and_long_names(self):
        text = ("a number is even if it mod 2 is 0.\nan animal has an age.\n"
                "an animal is old if the age of the animal is more than 10.\n"
                "set my numbers to 1, 2, 3 and 4.\nsay every n in my numbers where n is not even.\n"
                "set rex to a new animal with age 12.\nif rex is old, say \"old\".\n"
                "set unit price to 3.\nadd 1 to unit price.\nsay unit price times 2.\n")
        expected = "1 and 3\nold\n8\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_error_kinds(self):
        text = ("try to fail with \"no\" as \"payment\", and if that fails, say the error kind.\n"
                "try to fail with \"no\", and if that fails, say the error kind.\n"
                "set xs to 1 and 2.\ntry to say item 5 of xs, and if that fails, say the error kind.\n"
                "try to read the file \"/nowhere\" into t, and if that fails, say the error kind.\n"
                "try to say \"x\" as a number, and if that fails, say the error kind.\n"
                "set e to an empty table.\ntry to say e of \"k\" plus 1, and if that fails, say the error kind.\n")
        expected = "payment\nfailure\nlist\nfile\nnumber\ntable\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_reserved_words_explained(self):
        for text, part in (("set then to 5.\n", '"then" is a word the language already uses'),
                           ("set a to 5.\n", '"a", "an" and "the" are left out')):
            with self.assertRaises(EngError) as e:
                engc.compile_source(text)
            self.assertIn(part, e.exception.message)


class NaturalWording(unittest.TestCase):
    """Ways people write that the language reads, and hints where it reads them otherwise."""

    TEXT = ('set guests to "Ana", "Bob", and "Dana".\nsay guests.\nsay the sum of (1, 2, and 3).\n'
            'for every g in ("a", "b", and "c"), say g.\nsay how many items are in guests.\n'
            'if how many letters are in "abc" is 3, say "three".\n'
            'a point has an x (number), a y (number), and a z (number).\n'
            'set p to a new point with x 1, y 2, and z 3.\nsay the z of p.\n'
            'set words to "a", "b" and "a".\nfor every w in words, add 1 to the count of w.\nsay the count of "a".\n')
    EXPECTED = "Ana, Bob and Dana\n6\na\nb\nc\n3\nthree\n3\n2\n"

    def test_comma_before_and_and_how_many(self):
        self.assertEqual(run_text(self.TEXT), self.EXPECTED)
        self.assertEqual(native(self.TEXT)[0], self.EXPECTED)
        path = os.path.join(BUILD, "wording.eng")
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.TEXT)
        self.assertEqual(subprocess.run([PLAIN_RS, "run", path], capture_output=True, text=True).stdout, self.EXPECTED)

    def test_empty(self):
        """x is empty / are empty / is not empty / aren't empty, for texts, lists and tables."""
        text = ('set xs to an empty list.\nif xs is empty, say "no items".\nadd 3 to xs.\n'
                'if xs are not empty, say "some".\nif xs is not empty, say "still some".\nset name to "".\n'
                'if name is empty and xs is not empty, say "no name".\nset the price of "tea" to 5.\n'
                'if the price is empty, say "bad".\notherwise say "a price".\n')
        expected = "no items\nsome\nstill some\nno name\na price\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)
        path = os.path.join(BUILD, "empty-cond.eng")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        self.assertEqual(subprocess.run([PLAIN_RS, "run", path], capture_output=True, text=True).stdout, expected)
        with self.assertRaises(EngError) as e:
            engc.compile_source("set n to 5.\nif n is empty, say 1.\n")
        self.assertIn("Only texts, lists and tables have a length", e.exception.message)
        own = ('a list is empty if the number of items in it is 2.\nset xs to 1 and 2.\n'
               'if xs is empty, say "own words win".\n')
        self.assertEqual(run_text(own), "own words win\n")

    def test_hints(self):
        for text, part in (("set xs to 1 and 2.\nsay the count of xs.\n", "write: the number of items in xs."),
                           ("set xs to 1 and 2.\nif the count of xs is 2, say 1.\n", "the number of items in xs."),
                           ("set xs to 1 and 2.\nset n to the total of xs.\n", "write: the sum of xs."),
                           ('an envelope has a traceId, a tenant and a size (number).\nset envelopes to an empty list.\nset n to 5.\nadd a new envelope with traceId "ZK-" and then n, tenant "x" and size 4 to envelopes.\n', 'put brackets around it: traceId ("ZK-" and then ...).'),
                           ('a shard has a shardId and a merkleRoot.\nset shards to an empty list.\nadd a new shard with shardId "B" and merkleRoot "0x1" to shards.\nset n to 5.\nadd a new shard with shardId "A" and merkleRoot "0x" and then n to shards.\n', 'put brackets around it: merkleRoot ("0x" and then ...).'),
                           ('a shard has a zone and an iops (number).\nset s to a new shard with zone "EU" and iops 3.\nsay the zon of s.\n', 'There is no field "zon". Did you mean "zone"?'),
                           ('a shard has a zone.\nset s to a new shrd with zone "EU".\n', 'There is no kind "shrd". Did you mean "shard"?'),
                           ('a shard has a zone and a merkleRoot.\nset s to a new shard with zone "EU" and merkleRot "x".\n', 'A shard has no "merkleRot". Did you mean "merkleRoot"?'),
                           ('a shard has a zone and an iops (number).\nset xs to an empty list.\nadd a new shard with zone "EU" and iopz 3 to xs.\n', 'A shard has no "iopz". Did you mean "iops"?'),
                           ('the app uses a dark theme with the accent color sapphire.\non the "Today" screen\n  show a button "Save".\nthat\'s all.\non the "Stats" screen\n  say "x".\nthat\'s all.\nwhen someone taps "Save", say "hi".\n', '"sapphire". Did you mean "blue"?'),
                           ('the app uses a dark theme with the accent color bleu.\non the "Today" screen\n  show a button "Save".\nthat\'s all.\non the "Stats" screen\n  say "x".\nthat\'s all.\nwhen someone taps "Save", say "hi".\n', '"bleu". Did you mean "blue"?'),
                           ('the navigation bar has "Todya" and "Stats".\non the "Today" screen\n  show a button "Save".\nthat\'s all.\non the "Stats" screen\n  say "x".\nthat\'s all.\nwhen someone taps "Save", say "hi".\n', 'no "Todya" screen. Did you mean "Today"?'),
                           ('on the "Today" screen\n  show a button "Save".\nthat\'s all.\non the "Stats" screen\n  say "x".\nthat\'s all.\nwhen someone taps "Save"\n  go to the "Stat" screen.\nthat\'s all.\n', 'There is no "Stat" screen. Did you mean "Stats"?'),
                           ('on the "Today" screen\n  show a button "Save".\nthat\'s all.\non the "Stats" screen\n  say "x".\nthat\'s all.\nwhen someone taps "Sav", say "hi".\nwhen someone taps "Save", say "hi".\n', 'There is no button "Sav" on any screen. Did you mean "Save"?')):
            with self.subTest(text=text):
                with self.assertRaises(EngError) as e:
                    engc.compile_source(text)
                self.assertIn(part, e.exception.message)


def browse(command, steps, cwd, raw=False):
    """Start a site, follow steps (method, path, form) with one visitor's cookies, return the answers
    (the bodies as bytes when raw). A step ("NEW", "", {}) makes the next steps another visitor's (its answer is None)."""
    import http.cookiejar
    import re
    import urllib.error
    import urllib.parse
    import urllib.request
    total, fresh = 0, True
    for verb, _, _ in steps:
        if verb == "NEW":
            fresh = True
        else:
            total += 1 + (verb == "POST" and fresh)
            fresh = False
    env = dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER=str(total),
               NO_PROXY="127.0.0.1,localhost",
               no_proxy="127.0.0.1,localhost")
    p = subprocess.Popen(command, cwd=cwd, env=env, stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    line = p.stderr.readline()
    port = line.strip().rsplit(":", 1)[-1]
    jar = http.cookiejar.CookieJar()

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect,
                                         urllib.request.ProxyHandler({}))
    out = []
    token = None

    def body_of(response):
        body = response.read()
        if raw:
            return body
        body = re.sub(r' nonce="[0-9a-f]{32}"', "", body.decode())
        return re.sub(r'(name="_csrf" value=")[0-9a-f]{64}', r'\g<1>[csrf]', body)

    for method, path, form in steps:
        if method == "NEW":
            jar.clear()
            token = None
            out.append(None)
            continue
        data = urllib.parse.urlencode(form).encode() if method == "POST" else None
        if method == "POST" and token is None:
            try:
                response = opener.open(f"http://127.0.0.1:{port}/", timeout=10)
            except urllib.error.HTTPError as err:
                response = err
            with response:
                token = response.headers["X-Plain-CSRF"]
        headers = {"X-Plain-CSRF": token} if method == "POST" and token else {}
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers)
        try:
            with opener.open(request, timeout=10) as r:
                token = r.headers.get("X-Plain-CSRF")
                out.append((r.status, r.headers.get("Content-Type"), body_of(r)))
        except urllib.error.HTTPError as e:
            with e:
                token = e.headers.get("X-Plain-CSRF")
                out.append((e.code, e.headers.get("Location") or e.headers.get("Content-Type"), body_of(e)))
    p.wait(timeout=10)
    return out


class ServedFiles(unittest.TestCase):
    PICTURE = bytes(range(256)) * 3      # not text: every byte, NUL included
    STEPS = [("GET", "/", {}), ("GET", "/style.css", {}), ("GET", "/pictures/logo.png", {}), ("GET", "/docs/", {}),
             ("GET", "/docs", {}), ("GET", "/My%20Notes.txt", {}), ("GET", "/%2e%2e/secret.txt", {}),
             ("GET", "/.hidden", {}), ("GET", "/out.txt", {}), ("POST", "/style.css", {}), ("GET", "/none.css", {})]

    def make_site(self):
        folder = tempfile.mkdtemp(dir=BUILD)
        public = os.path.join(folder, "public")
        os.makedirs(os.path.join(public, "pictures"))
        os.makedirs(os.path.join(public, "docs"))
        files = {"style.css": b"body { color: teal; }\n", "pictures/logo.png": self.PICTURE,
                 "docs/index.html": b"<h1>Docs</h1>", "My Notes.txt": b"notes", ".hidden": b"no"}
        for name, data in files.items():
            with open(os.path.join(public, name), "wb") as f:
                f.write(data)
        with open(os.path.join(folder, "secret.txt"), "w") as f:
            f.write("secret")
        os.symlink(os.path.join(folder, "secret.txt"), os.path.join(public, "out.txt"))
        with open(os.path.join(folder, "site.eng"), "w") as f:
            f.write('serve the files in the folder "public".\n'
                    'when someone opens "/", reply "<link rel=\\"stylesheet\\" href=\\"/style.css\\">Hi".\n')
        return folder

    def test_files_in_every_mode(self):
        folder = self.make_site()
        program = os.path.join(folder, "site.eng")
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], self.STEPS, folder, raw=True)
        self.assertEqual(got[0][:2], (200, "text/html; charset=utf-8"))
        self.assertEqual(got[1], (200, "text/css; charset=utf-8", b"body { color: teal; }\n"))
        self.assertEqual(got[2], (200, "image/png", self.PICTURE))
        self.assertEqual(got[3][2], b"<h1>Docs</h1>")
        self.assertEqual(got[4][2], b"<h1>Docs</h1>")
        self.assertEqual(got[5][2], b"notes")
        for refused in got[6:]:
            self.assertEqual(refused[0], 404, refused)
        exe = os.path.join(BUILD, "files-site")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(browse([exe], self.STEPS, folder, raw=True), got)
        if os.path.exists(PLAIN_RS):
            exe2 = os.path.join(BUILD, "files-site-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe2], check=True, capture_output=True)
            self.assertEqual(browse([exe2], self.STEPS, folder, raw=True), got)

    def test_only_in_a_site(self):
        for tool in [[sys.executable, os.path.join(ROOT, "engc.py")]] + ([[PLAIN_RS]] if os.path.exists(PLAIN_RS) else []):
            path = os.path.join(tempfile.mkdtemp(dir=BUILD), "p.eng")
            with open(path, "w") as f:
                f.write('serve the files in the folder "public".\nsay 1.\n')
            p = subprocess.run([*tool, "check", path], capture_output=True, text=True)
            self.assertIn('"Serve the files in the folder" works in a site', p.stderr)


class LoadedLibraries(unittest.TestCase):
    """runtime/libs.h loads libcurl and SQLite when a program first needs them; its numbers must be theirs."""
    ABI = """/* the numbers in runtime/libs.h are the libraries' own */
#include <curl/curl.h>
#include <sqlite3.h>
#define A(x, v) _Static_assert((long)(x) == (long)(v), #x);
A(CURLE_OK, 0) A(CURL_GLOBAL_DEFAULT, 3) A(CURLOPT_WRITEDATA, 10001) A(CURLOPT_URL, 10002) A(CURLOPT_TIMEOUT, 13)
A(CURLOPT_POSTFIELDS, 10015) A(CURLOPT_HTTPHEADER, 10023) A(CURLOPT_FOLLOWLOCATION, 52) A(CURLOPT_POSTFIELDSIZE, 60)
A(CURLOPT_NOSIGNAL, 99) A(CURLOPT_WRITEFUNCTION, 20011) A(CURLINFO_RESPONSE_CODE, 0x200002)
A(SQLITE_OK, 0) A(SQLITE_ROW, 100) A(SQLITE_DONE, 101) A(SQLITE_INTEGER, 1) A(SQLITE_FLOAT, 2) A(SQLITE_TEXT, 3)
A(SQLITE_BLOB, 4) A(SQLITE_NULL, 5)
int main(void) { return SQLITE_TRANSIENT == ((void (*)(void *)) - 1) ? 0 : 1; }
"""

    def test_numbers_are_the_libraries_own(self):
        path = os.path.join(BUILD, "abi.c")
        with open(path, "w") as f:
            f.write(self.ABI)
        p = subprocess.run(["clang", "-c", path, "-o", path + ".o"], capture_output=True, text=True)
        if "file not found" in p.stderr:
            self.skipTest("needs the headers of libcurl and SQLite to compare with")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_programs_link_neither_library(self):
        program = os.path.join(BUILD, "fetching.eng")
        with open(program, "w") as f:
            f.write('fetch "http://127.0.0.1:9/" into page.\nrun the query "select 1" on "x.db".\n')
        exe = os.path.join(BUILD, "fetching")
        engc.build(engc.compile_file(program), exe)
        if shutil.which("ldd"):
            linked = subprocess.run(["ldd", exe], capture_output=True, text=True).stdout
            self.assertNotIn("libcurl", linked)
            self.assertNotIn("libsqlite3", linked)


class Apps(unittest.TestCase):
    def test_plain_app_tests_in_interpreter_and_native(self):
        source = '''set total to 0.
remember everything in "tests-state.json".
on the "Home" screen
  show a text box "Entry" as their entry.
  show a button "Commit".
  say their entry.
  say total.
that's all.
when someone taps "Commit"
  if their entry is ""
    show a popup "Write an entry.".
  otherwise
    add 1 to total.
    show a popup "Saved.".
  that's all.
that's all.

test "empty is refused": tap "Commit" with their entry "" and expect the popup "Write an entry.".

test "entry is saved"
  open the "Home" screen.
  fill their entry with "milk & honey".
  tap "Commit".
  expect the popup "Saved.".
  expect the screen to show "milk & honey".
  expect total to be 1.
that's all.

test "a fresh visitor"
  expect total to be 0.
  expect their entry to be "".
that's all.
'''
        py = [sys.executable, os.path.join(ROOT, "engc.py")]
        tools = [py] + ([[PLAIN_RS]] if os.path.exists(PLAIN_RS) else [])
        with tempfile.TemporaryDirectory(dir=BUILD) as cwd:
            filename = os.path.join(cwd, "test-sites.eng")
            with open(filename, "w") as f:
                f.write(source)
            passing = "PASS empty is refused\nPASS entry is saved\nPASS a fresh visitor\n3 tests, 3 passed, 0 failed.\n"
            for tool in tools:
                result = subprocess.run([*tool, "test", filename], cwd=cwd, text=True, capture_output=True, timeout=60)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, passing, ""))
                subprocess.run([*tool, "fmt", filename, "--check"], cwd=cwd, check=True, capture_output=True)
            self.assertFalse(os.path.exists(os.path.join(cwd, "tests-state.json")))
            for command in ("core", "ir", "explain", "check"):
                expected = subprocess.check_output([*py, command, filename], cwd=cwd)
                for tool in tools[1:]:
                    self.assertEqual(subprocess.check_output([*tool, command, filename], cwd=cwd), expected, command)
            line = next(i for i, s in enumerate(source.splitlines(), 1) if "expect total to be 1." in s)
            with open(filename, "w") as f:
                f.write(source.replace("expect total to be 1.", "expect total to be 9."))
            failure = (f"PASS empty is refused\nFAIL entry is saved\n  line {line}: Expected 9, got 1.\n"
                       "PASS a fresh visitor\n3 tests, 2 passed, 1 failed.\n")
            for tool in tools:
                result = subprocess.run([*tool, "test", filename], cwd=cwd, text=True, capture_output=True, timeout=60)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (1, failure, ""))
            with open(filename, "w") as f:
                f.write(source.replace("expect total to be 1.", 'expect total to be (the form token plus 1).'))
            diagnostics = []
            for tool in tools:
                result = subprocess.run([*tool, "test", filename], cwd=cwd, text=True, capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"test-sites.eng, line {line}:", result.stderr)
                diagnostics.append(result.stderr)
            self.assertTrue(all(text == diagnostics[0] for text in diagnostics))

    """An app is written as what it is: screens, their parts and what a tap does. It runs as a site."""
    STEPS = [("GET", "/", {}), ("GET", "/dashboard", {}), ("GET", "/add-workout", {}),
             ("POST", "/tap/save-workout", {"_back": "/add-workout", "f-entry": "", "f-category": "Cardio",
                                            "f-minutes": "20", "f-burn": "150"}),
             ("GET", "/add-workout", {}),
             ("POST", "/tap/save-workout", {"_back": "/add-workout", "f-entry": "Swim", "f-category": "Cardio",
                                            "f-minutes": "40", "f-burn": "350"}),
             ("GET", "/dashboard", {}), ("GET", "/analytics", {}), ("GET", "/manifest.webmanifest", {}),
             ("GET", "/icon.svg", {})]
    FOLDER = os.path.join(EX, "apps")

    @staticmethod
    def masked(got):
        import re
        return [(a, b, re.sub(r"\d\d:\d\d", "hh:mm", c)) for a, b, c in got]

    def test_upload_limits_and_visitor_access(self):
        import http.cookiejar
        import re
        from urllib.error import HTTPError
        from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

        path = os.path.join(self.FOLDER, "uploads.eng")
        py = [sys.executable, os.path.join(ROOT, "engc.py")]
        commands = [[*py, "run", path]]
        for i, compiler in enumerate((py, [PLAIN_RS])):
            exe = os.path.join(BUILD, f"uploads-{i}")
            subprocess.run([*compiler, "build", path, "-o", exe], check=True, capture_output=True)
            commands.append([exe])
        self.assertEqual(subprocess.check_output([*py, "ir", path]), subprocess.check_output([PLAIN_RS, "ir", path]))
        chosen = b"\x89PNG\r\n\x1a\n\0test"
        boundary = "plain-test"
        media = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        for cmd in commands:
            with self.subTest(command=cmd), tempfile.TemporaryDirectory(dir=BUILD) as folder, subprocess.Popen(
                    cmd, cwd=folder, env=dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="7"),
                    stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True) as process:
                try:
                    port = process.stderr.readline().strip().rsplit(":", 1)[-1]
                    url = f"http://127.0.0.1:{port}"
                    guest = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))
                    other = build_opener(ProxyHandler({}))

                    def post(data):
                        payload = (f'--{boundary}\r\nContent-Disposition: form-data; name="_back"\r\n\r\n/home\r\n'
                                   f'--{boundary}\r\nContent-Disposition: form-data; name="f-photo"; filename="../chosen.png"\r\n'
                                   'Content-Type: image/png\r\n\r\n').encode() + data + f"\r\n--{boundary}--\r\n".encode()
                        return guest.open(Request(url + "/tap/save", payload, dict(media, **{"X-Plain-CSRF": token})), timeout=5)

                    with guest.open(url + "/home", timeout=5) as page:
                        token = page.headers["X-Plain-CSRF"]
                        self.assertIn(b'enctype="multipart/form-data"', page.read())
                    with post(chosen) as page:
                        html = page.read().decode()
                        address = re.search(r'src="(/__plain_upload/[A-Z0-9]{16}\.png)"', html).group(1)
                        self.assertIn("chosen.png", html)
                        self.assertNotIn("../chosen.png", html)
                    with guest.open(url + address, timeout=5) as saved:
                        self.assertEqual(saved.headers["Content-Type"], "image/png")
                        self.assertEqual(saved.read(), chosen)
                    with self.assertRaises(HTTPError) as error:
                        other.open(url + address, timeout=5)
                    with error.exception as response:
                        self.assertEqual(response.code, 404)
                    for payload, message in ((b"<html>wrong", b"not one of the allowed kinds"),
                                             (chosen + b"x" * 1_000_000, b"too large")):
                        with self.assertRaises(HTTPError) as error:
                            post(payload)
                        with error.exception as response:
                            self.assertEqual(response.code, 400)
                            self.assertIn(message, response.read())
                    self.assertEqual(process.wait(timeout=5), 0)
                    self.assertEqual(len(glob.glob(os.path.join(folder, ".plain-uploads", "*", "*"))), 1)
                finally:
                    if process.poll() is None:
                        process.kill()

    def test_form_token_headers_and_choice_validation(self):
        import http.cookiejar
        import re
        from urllib.error import HTTPError
        from urllib.parse import urlencode
        from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request, build_opener

        source = ('on the "Home" screen\n  show a choice "Colour" of "Blue" and "Green" as their colour.\n'
                  '  show a button "Save".\n  say their colour.\nthat\'s all.\n'
                  'when someone taps "Save", show a popup "Saved.".\n')
        filename = os.path.join(BUILD, "secure-form.eng")
        with open(filename, "w") as f:
            f.write(source)
        py = [sys.executable, os.path.join(ROOT, "engc.py")]
        commands = [[*py, "run", filename]]
        for i, compiler in enumerate((py, [PLAIN_RS])):
            exe = os.path.join(BUILD, f"secure-form-{i}")
            subprocess.run([*compiler, "build", filename, "-o", exe], check=True, capture_output=True)
            commands.append([exe])

        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        def guest():
            return build_opener(ProxyHandler({}), NoRedirect(), HTTPCookieProcessor(http.cookiejar.CookieJar()))

        for cmd in commands:
            with self.subTest(command=cmd), subprocess.Popen(
                    cmd, cwd=BUILD, env=dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="7"),
                    stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True) as proc:
                try:
                    url = "http://127.0.0.1:" + proc.stderr.readline().strip().rsplit(":", 1)[-1]
                    a, b = guest(), guest()
                    with a.open(url + "/home", timeout=5) as response:
                        page = response.read().decode()
                        token = response.headers["X-Plain-CSRF"]
                        nonce = re.search(r'<script nonce="([0-9a-f]{32})">', page).group(1)
                        self.assertIn(f'name="_csrf" value="{token}"', page)
                        self.assertIn(f"'nonce-{nonce}'", response.headers["Content-Security-Policy"])
                        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                    with b.open(url + "/home", timeout=5) as response:
                        self.assertNotEqual(response.headers["X-Plain-CSRF"], token)
                    cases = [(a, "", "Blue", 403), (b, token, "Blue", 403),
                             (a, token, "Yellow", 400), (a, token, "Green", 303)]
                    for visitor, submitted, colour, code in cases:
                        data = urlencode({"_csrf": submitted, "_back": "/home", "f-colour": colour}).encode()
                        with self.assertRaises(HTTPError) as error:
                            visitor.open(Request(url + "/tap/save", data), timeout=5)
                        with error.exception as response:
                            self.assertEqual(response.code, code)
                    with a.open(url + "/home", timeout=5) as response:
                        self.assertIn(b"<p>Green</p>", response.read())
                    self.assertEqual(proc.wait(timeout=5), 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()

    def test_json_api_in_every_mode(self):
        program = os.path.join(self.FOLDER, "api.eng")
        steps = [("GET", "/api/label", {}), ("POST", "/tap/mark", {"_back": "/home"}),
                 ("GET", "/api/label", {}), ("NEW", "", {}), ("GET", "/api/label", {}),
                 ("GET", "/api/shards", {}), ("GET", "/api/latest", {}), ("GET", "/api", {}),
                 ("GET", "/openapi.json", {}), ("POST", "/api/shards", {})]
        python = [sys.executable, os.path.join(ROOT, "engc.py")]
        got = browse([*python, "run", program], steps, self.FOLDER)
        media = "application/json; charset=utf-8"
        self.assertEqual(got[0], (200, media, '"New visitor"'))
        self.assertEqual(got[2], (200, media, '"Marked"'))
        self.assertEqual(got[4], got[0])
        self.assertEqual(got[5][:2], (200, media))
        self.assertEqual(json.loads(got[5][2]), [{"name": "Alpha", "size": 12}])
        self.assertEqual(got[6], (404, media, '{"error":"Not found"}'))
        self.assertIn('<a href="/api/shards">/api/shards</a>', got[7][2])
        self.assertEqual(got[8][:2], (200, media))
        spec = json.loads(got[8][2])
        self.assertEqual(spec["openapi"], "3.1.0")
        self.assertEqual(spec["components"]["schemas"]["shard"]["properties"],
                         {"name": {"type": "string"}, "size": {"type": "integer"}})
        responses = spec["paths"]["/api/shards"]["get"]["responses"]
        self.assertEqual(responses["200"]["content"]["application/json"]["schema"]["type"], "array")
        self.assertIn("404", spec["paths"]["/api/latest"]["get"]["responses"])
        self.assertEqual(got[9][0], 404)
        for index, compiler in enumerate((python, [PLAIN_RS])):
            exe = os.path.join(BUILD, f"api-{index}")
            subprocess.run([*compiler, "build", program, "-o", exe], check=True, capture_output=True)
            self.assertEqual(browse([exe], steps, self.FOLDER), got)
        for command in ("core", "ir", "explain", "check", "fmt"):
            a = subprocess.check_output([*python, command, program])
            b = subprocess.check_output([PLAIN_RS, command, program])
            self.assertEqual(a, b, command)

    def test_fitness_in_every_mode(self):
        program = os.path.join(self.FOLDER, "fitness.eng")
        got = self.masked(browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], self.STEPS,
                                 self.FOLDER))
        self.assertEqual(got[0][:2], (303, "/dashboard"))
        dashboard = got[1][2]
        self.assertIn("<h1>Welcome back, Alex</h1>", dashboard)
        self.assertIn("kcal burned today", dashboard)
        self.assertIn("Morning Run", dashboard)
        self.assertIn('<a href="/dashboard" class="here" aria-current="page">Dashboard</a>', dashboard)
        self.assertIn('<body class="dark has-nav" data-live="0">', dashboard)
        self.assertIn('<b class="brand">Fit</b>', dashboard)
        self.assertIn('name="f-category"', got[2][2])
        self.assertEqual(got[3][:2], (303, "/add-workout"))
        self.assertIn("Please name the workout.", got[4][2])
        self.assertIn('value="150"', got[4][2])          # what was typed is kept
        self.assertEqual(got[5][:2], (303, "/dashboard"))
        self.assertIn("Workout saved successfully", got[6][2])
        self.assertIn("Swim", got[6][2])
        self.assertNotIn("Workout saved successfully", got[7][2])     # a popup is shown once
        self.assertIn("<span>Cardio</span><b>650 kcal</b>", got[7][2])     # 300 + 350
        self.assertIn("<b>115 min</b>", got[7][2])      # 30 + 45 + 40
        self.assertIn('"name": "Fit"', got[8][2])        # the app's name, not the file's, on the home screen
        self.assertIn(">F</text>", got[9][2])
        exe = os.path.join(BUILD, "fitness")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(self.masked(browse([exe], self.STEPS, self.FOLDER)), got)
        if os.path.exists(PLAIN_RS):
            exe2 = os.path.join(BUILD, "fitness-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe2], check=True, capture_output=True)
            self.assertEqual(self.masked(browse([exe2], self.STEPS, self.FOLDER)), got)

    def test_own_style_and_files(self):
        program = os.path.join(self.FOLDER, "tip.eng")
        steps = [("GET", "/tip", {}), ("POST", "/tap/work-it-out", {"f-bill": "84.50", "f-percent": "10",
                                                                     "f-people": "3"}),
                 ("GET", "/tip", {}), ("GET", "/look.css", {}), ("GET", "/logo.svg", {}),
                 ("POST", "/tap/work-it-out", {"f-bill": "1", "f-percent": "10", "f-people": ""}), ("GET", "/tip", {})]
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], steps, self.FOLDER)
        self.assertIn('<link rel="stylesheet" href="/look.css"></head><body class="light" data-live="0">', got[0][2])
        self.assertIn('value="15"', got[0][2])
        self.assertIn('<img src="/logo.svg"', got[0][2])
        self.assertIn('inputmode="decimal"', got[0][2])
        self.assertIn("<span>Each pays</span><b>30.98</b>", got[2][2])
        self.assertEqual(got[3][1], "text/css; charset=utf-8")
        self.assertEqual(got[4][1], "image/svg+xml")
        self.assertIn("How many people?", got[6][2])
        exe = os.path.join(BUILD, "tip")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(browse([exe], steps, self.FOLDER), got)
        if os.path.exists(PLAIN_RS):
            exe2 = os.path.join(BUILD, "tip-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe2], check=True, capture_output=True)
            self.assertEqual(browse([exe2], steps, self.FOLDER), got)

    def test_layout(self):
        """side by side and in N columns become grids; the same page from every compiler."""
        program = os.path.join(self.FOLDER, "stratus.eng")
        steps = [("GET", "/overview", {}), ("GET", "/shards", {}), ("GET", "/new-shard", {}),
                 ("POST", "/tap/create-shard", {"_back": "/new-shard", "f-name": "shd-x", "f-zone": "us-east",
                                                "f-iops": "900"}), ("GET", "/shards", {}),
                 ("POST", "/tap/save-changes", {"_back": "/shard/SHD-AP-03", "f-edit-shard-state": "Healthy",
                                                "f-edit-shard-iops": "640"}), ("GET", "/shard/SHD-AP-03", {})]
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], steps, self.FOLDER)
        overview = got[0][2]
        self.assertIn('<div class="row">\n<div class="stat"><span><svg class="icon" viewBox="0 0 24 24" aria-hidden="true">'
                      '<rect width="20" height="8" x="2" y="2" rx="2" ry="2"/>', overview)
        self.assertIn('</svg>Shards</span><b>6</b></div>', overview)
        self.assertIn('<div class="cols cols-2">\n<a class="card link-card" href="/shard/SHD-EU-01"><strong>SHD-EU-01</strong>',
                      overview)
        self.assertNotIn("SHD-AP-03", overview)       # for every shard in their shards where ...
        self.assertIn('<div class="cols cols-3">', got[1][2])
        self.assertIn('<th scope="col"><button type="button">Name</button></th>', got[1][2])
        self.assertIn('<button type="button">IOPS</button>', got[1][2])
        self.assertIn('<tr class="opens-row"><td><a class="row-link" href="/shard/SHD-EU-01">SHD-EU-01</a></td>'
                      '<td>eu-west</td><td><b class="badge" data-v="Healthy">Healthy</b></td>'
                      '<td class="num">1,240</td></tr>', got[1][2])
        self.assertIn('.badge[data-v="Rebalancing"]{--b:#f59e0b;--bt:#f5b64d}', got[1][2])
        self.assertIn('<a class="card link-card" href="/shard/SHD-EU-01"><strong>eu-west</strong><b class="badge" '
                      'data-v="Healthy">Healthy</b><span>SHD-EU-01</span></a>', got[1][2])
        self.assertIn('<script>(function () {', got[1][2])
        self.assertIn('<div class="cols cols-2">\n<label>Name<input name="f-name"', got[2][2])
        self.assertEqual(got[3][:2], (303, "/shards"))
        self.assertIn("shd-x", got[4][2])
        self.assertEqual(got[5][:2], (303, "/shard/SHD-AP-03"))
        shard = got[6][2]
        self.assertIn('Changes saved</div>', shard)
        self.assertIn('<b class="badge" data-v="Healthy">Healthy</b>', shard)
        self.assertIn('<option selected>Healthy</option>', shard)
        self.assertIn('</svg>IOPS</span><b>640</b></div>', shard)
        exe = os.path.join(BUILD, "stratus")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(browse([exe], steps, self.FOLDER), got)
        if os.path.exists(PLAIN_RS):
            exe2 = os.path.join(BUILD, "stratus-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe2], check=True, capture_output=True)
            self.assertEqual(browse([exe2], steps, self.FOLDER), got)

    def test_charts(self):
        """Bars, a line and a pie, drawn on the server: values of the same label added up, money kept as money,
        many slices folded into "Other"; the same page from every compiler."""
        program = os.path.join(BUILD, "charts.eng")
        with open(program, "w") as f:
            f.write('a point has a name and a size (decimal).\na sale has a label and an amount.\n'
                    'when someone opens the app\n'
                    '  add a new point with name "<b>" and size -3.25 to their points.\n'
                    '  add a new point with name "b" and size 0.1 to their points.\n'
                    '  add a new point with name "c" and size 123456789.125 to their points.\n'
                    '  add a new point with name "b" and size 0.2 to their points.\n'
                    '  for every n from 1 to 12, add a new point with name ("p" and then n) and size n * 1.5 to their more.\n'
                    '  add a new sale with label "x" and amount (19.99 dollars) to their sales.\n'
                    '  add a new sale with label "y" and amount (0.01 dollars) to their sales.\n'
                    '  add a new sale with label "x" and amount (5.00 dollars) to their sales.\n'
                    "that's all.\n"
                    'on the "Home" screen\n'
                    '  show a bar chart "Sizes" of the size of p by the name of p for every p in their points.\n'
                    '  show a line chart of the size of p by the name of p for every p in their points.\n'
                    '  show a pie chart of the size of p by the name of p for every p in their more.\n'
                    '  show a line chart of x by x for every x in (0.001, 0.002 and 0.0035).\n'
                    '  show a line chart of n by n for every n in (5 and 5).\n'
                    '  show a pie chart of the amount of s by the label of s for every s in their sales.\n'
                    '  show a bar chart of the size of p by the name of p for every p in their points where the size of p is more than 1000000000.\n'
                    "that's all.\n")
        steps = [("GET", "/home", {})]
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], steps, BUILD)
        page = got[0][2]
        self.assertIn('<figure class="chart"><figcaption>Sizes</figcaption>\n<div class="bars"><div><span>&lt;b&gt;</span>'
                      '<span class="track"></span><b>-3.25</b></div><div><span>b</span><span class="track">'
                      '<i style="width:max(4px,0.00%)"></i></span><b>0.3</b></div>', page)
        self.assertIn('<b>123,456,789.125</b>', page)
        self.assertIn('<span class="tip">c <b>123,456,789.125</b></span>', page)
        self.assertIn('<span class="tick" style="top:0.00%">150M</span>', page)
        self.assertIn('<li><i class="c8"></i><span>Other</span><b>22.5</b><small>19%</small></li>', page)
        self.assertIn('<span class="tick" style="top:0.00%">0.004</span>', page)
        self.assertIn('<div class="total"><b>25.00 dollars</b>', page)
        self.assertIn('<li><i class="c1"></i><span>x</span><b>24.99 dollars</b><small>100%</small></li>', page)
        self.assertIn('<figure class="chart">\n<p class="chart-none">Nothing to show yet.</p>\n</figure>', page)
        exe = os.path.join(BUILD, "charts")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(browse([exe], steps, BUILD), got)
        if os.path.exists(PLAIN_RS):
            exe2 = os.path.join(BUILD, "charts-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe2], check=True, capture_output=True)
            self.assertEqual(browse([exe2], steps, BUILD), got)

    def test_looks(self):
        """Glass, outlined or flat cards, a compact or spacious layout, sharp corners and fonts are classes and CSS
        of the page, the same from every compiler."""
        program = os.path.join(BUILD, "looks.eng")
        with open(program, "w") as f:
            f.write('the app is called "Look".\nthe app uses a dark theme.\nthe app uses the accent color emerald.\n'
                    'the app uses glass cards.\nthe app uses a compact layout.\nthe app uses sharp corners.\n'
                    'the app uses the font "IBM Plex Sans".\n'
                    'on the "Home" screen\n  show a stat "Shards" with 6.\nthat\'s all.\n')
        steps = [("GET", "/home", {})]
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], steps, BUILD)
        self.assertIn("dialog.ask p{margin:0 0 var(--space-5);font-size:var(--text-m);", got[0][2])
        self.assertIn('<body class="dark cards-glass compact sharp" data-live="0">', got[0][2])
        self.assertIn(':root{--accent:#10b981;--ink:#000000}:root{--font:"IBM Plex Sans",var(--system)}</style>', got[0][2])
        if os.path.exists(PLAIN_RS):
            exe = os.path.join(BUILD, "looks-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe], check=True, capture_output=True)
            self.assertEqual(browse([exe], steps, BUILD), got)

    def test_icons(self):
        """with the icon "..." puts an icon from the built-in set before the words of a heading, title, card, stat,
        link, button or a screen in the navigation bar; screen readers skip it. The same page from every compiler."""
        program = os.path.join(BUILD, "icons.eng")
        with open(program, "w") as f:
            f.write('the navigation bar has "Home" with the icon "home" and "Help".\n'
                    'on the "Home" screen\n  show a heading "Hi" with the icon "sun".\n'
                    '  show a title "Soon" with the icon "clock".\n'
                    '  show a card with "Disk", "eu" with the icon "disk".\n'
                    '  show a stat "Load" with 7 with the icon "gauge".\n'
                    '  show a link "Docs" to "/docs" with the icon "book".\n'
                    '  show a button "Go" with the icon "check".\nthat\'s all.\n'
                    'on the "Help" screen\n  show a heading "Help".\nthat\'s all.\n'
                    'when someone taps "Go", go to the "Help" screen.\n')
        steps = [("GET", "/home", {}), ("GET", "/help", {})]
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], steps, BUILD)
        page = got[0][2]
        svg = '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">'
        self.assertIn('<h1>' + svg + '<circle cx="12" cy="12" r="4"/>', page)
        self.assertIn('</svg>Hi</h1>', page)
        self.assertIn('<h2>' + svg, page)
        self.assertIn('<div class="card"><strong>' + svg, page)
        self.assertIn('</svg>Disk</strong><span>eu</span></div>', page)
        self.assertIn('<div class="stat"><span>' + svg, page)
        self.assertIn('<a class="link" href="/docs">' + svg, page)
        self.assertIn('<button type="submit" formaction="/tap/go">' + svg, page)
        self.assertIn('<a href="/home" class="here" aria-current="page">' + svg, page)
        self.assertIn('<a href="/help">Help</a></nav>', page)
        self.assertIn('<h1>Help</h1>', got[1][2])
        exe = os.path.join(BUILD, "icons")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(browse([exe], steps, BUILD), got)
        if os.path.exists(PLAIN_RS):
            exe = os.path.join(BUILD, "icons-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe], check=True, capture_output=True)
            self.assertEqual(browse([exe], steps, BUILD), got)

    def test_empty_states(self):
        """when their shards are empty, ...: the parts in it are shown in an empty state; the same page from every
        compiler."""
        program = os.path.join(BUILD, "empty.eng")
        with open(program, "w") as f:
            f.write('on the "Home" screen\n  when their notes are empty\n'
                    '    show a title "No notes yet" with the icon "file".\n    show a button "Add".\n  that\'s all.\n'
                    '  for every note in their notes, say note.\nthat\'s all.\n'
                    'when someone taps "Add", add "milk" to their notes.\n')
        steps = [("GET", "/home", {}), ("POST", "/tap/add", {"_back": "/home"}), ("GET", "/home", {})]
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], steps, BUILD)
        self.assertIn('<div class="empty">\n<h2><svg class="icon"', got[0][2])
        self.assertIn('</svg>No notes yet</h2>\n<button type="submit" formaction="/tap/add">Add</button>\n</div>', got[0][2])
        self.assertNotIn('class="empty"', got[2][2])
        self.assertIn("<p>milk</p>", got[2][2])
        if os.path.exists(PLAIN_RS):
            exe = os.path.join(BUILD, "empty-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe], check=True, capture_output=True)
            self.assertEqual(browse([exe], steps, BUILD), got)

    def test_tabs_sections_dialogs(self):
        """Tabs, a section that opens and closes, a dialog, and a question asked before a tap; the same page from
        every compiler."""
        program = os.path.join(BUILD, "tabs.eng")
        with open(program, "w") as f:
            f.write('on the "Home" screen\n  in a dialog "New note" with the icon "plus"\n'
                    '    show a text box "Note" as their note.\n    show a button "Save".\n  that\'s all.\n'
                    '  in the "Notes" tab\n    for every n in their notes, say n.\n  that\'s all.\n'
                    '  in the "Settings" tab\n    in a section "Danger zone" that opens and closes\n'
                    '      show a button "Delete all".\n    that\'s all.\n  that\'s all.\nthat\'s all.\n'
                    'when someone taps "Save", add their note to their notes.\n'
                    'when someone taps "Delete all"\n'
                    '  ask "Delete " and then the number of items in their notes and then " notes?" first.\n'
                    '  set their notes to an empty list.\nthat\'s all.\n')
        steps = [("GET", "/home", {}), ("POST", "/tap/save", {"_back": "/home", "f-note": "milk"}),
                 ("GET", "/home", {}), ("POST", "/tap/delete-all", {"_back": "/home"}), ("GET", "/home", {})]
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], steps, BUILD)
        page = got[0][2]
        self.assertIn('<div class="tabs"><div class="tablist" role="tablist"><button type="button" role="tab" '
                      'aria-selected="true">Notes</button><button type="button" role="tab" aria-selected="false" '
                      'tabindex="-1">Settings</button></div>', page)
        self.assertIn('<section class="panel" role="tabpanel">\n</section>\n<section class="panel" role="tabpanel" '
                      'hidden>\n<details class="fold"><summary>Danger zone</summary><div class="fold-body">', page)
        self.assertIn('</svg>New note</button><dialog class="dialog" aria-label="New note"><header><h2>New note</h2>'
                      '<button type="button" class="close" aria-label="Close">', page)
        self.assertIn('<button type="submit" formaction="/tap/delete-all" data-ask="Delete 0 notes?">Delete all</button>',
                      page)
        self.assertIn('data-ask="Delete 1 notes?"', got[2][2])
        self.assertIn("<p>milk</p>", got[2][2])
        self.assertNotIn("<p>milk</p>", got[4][2])
        exe = os.path.join(BUILD, "tabs")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(browse([exe], steps, BUILD), got)
        if os.path.exists(PLAIN_RS):
            exe = os.path.join(BUILD, "tabs-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe], check=True, capture_output=True)
            self.assertEqual(browse([exe], steps, BUILD), got)

    def test_boxes_that_check(self):
        """required, like "...", from A to B (letters), or say "...": checked in the browser before a tap that uses the
        box, and again by the program, which keeps what was typed and shows the message under the box."""
        program = os.path.join(BUILD, "checks.eng")
        with open(program, "w") as f:
            f.write('on the "Add" screen\n'
                    '  show a text box "Code" as their code, required, like "SHD-[0-9]{2}", or say "Like SHD-12.".\n'
                    '  show a text box "Name" as their name, from 3 to 9 letters.\n'
                    '  show a decimal box "Size" as their size, from 0.5 to 2.5 and required.\n'
                    '  show a button "Save".\n  show a button "Reset".\n'
                    '  for every c in their codes, say c.\nthat\'s all.\n'
                    'when someone taps "Save", add their code and then " " and then their size to their codes.\n'
                    'when someone taps "Reset", set their codes to an empty list.\n')
        bad = {"_back": "/add", "f-code": "shd-1", "f-name": "Al", "f-size": "3"}
        good = {"_back": "/add", "f-code": "SHD-12", "f-name": "", "f-size": "1.5"}
        steps = [("GET", "/add", {}), ("POST", "/tap/save", bad), ("GET", "/add", {}), ("POST", "/tap/save", good),
                 ("GET", "/add", {}), ("POST", "/tap/reset", {"_back": "/add", "f-code": "", "f-size": ""}),
                 ("GET", "/add", {})]
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], steps, BUILD)
        self.assertIn('<input name="f-code" required data-required="Like SHD-12." data-like="SHD-[0-9]{2}" '
                      'data-like-message="Like SHD-12." aria-describedby="m-f-code" value=""></label>'
                      '<small class="problem" id="m-f-code" aria-live="polite"></small>', got[0][2])
        self.assertIn('minlength="3" maxlength="9" data-range="Name must have 3 to 9 letters."', got[0][2])
        self.assertIn('data-number="Size must be a number." min="0.5" max="2.5" data-range="Size must be from 0.5 to '
                      '2.5."', got[0][2])
        self.assertIn('<button type="submit" formaction="/tap/save" data-checks="f-code f-size">Save</button>', got[0][2])
        self.assertIn('<button type="submit" formaction="/tap/reset" formnovalidate>Reset</button>', got[0][2])
        wrong = got[2][2]
        self.assertIn('aria-invalid="true" value="shd-1"></label><small class="problem" id="m-f-code" '
                      'aria-live="polite">Like SHD-12.</small>', wrong)
        self.assertIn('aria-live="polite">Size must be from 0.5 to 2.5.</small>', wrong)
        self.assertIn('id="m-f-name" aria-live="polite"></small>', wrong)   # the tap doesn't use their name
        self.assertNotIn("<p>shd-1", wrong)
        self.assertIn("<p>SHD-12 1.5</p>", got[4][2])
        self.assertNotIn('aria-invalid="true" value', got[4][2])
        self.assertNotIn("<p>SHD-12", got[6][2])             # Reset checks nothing
        exe = os.path.join(BUILD, "checks")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(browse([exe], steps, BUILD), got)
        if os.path.exists(PLAIN_RS):
            exe = os.path.join(BUILD, "checks-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe], check=True, capture_output=True)
            self.assertEqual(browse([exe], steps, BUILD), got)

    def test_parts_of_your_own(self):
        """to show a notes block ... that's all: a part of your own, used on two screens, with a part, a box and a
        button in it; a version for each kind; the same page from every compiler."""
        program = os.path.join(BUILD, "own-parts.eng")
        with open(program, "w") as f:
            f.write('the navigation bar has "One" and "Two".\n'
                    'an animal has a name.\na dog is a kind of animal that has a breed.\na cat is a kind of animal.\n'
                    'to show a pet tile for an animal, show a card with the name of the animal.\n'
                    'to show a pet tile for a dog, show a card with the name of the dog and the breed of the dog.\n'
                    'to show a note form\n  show a text box "Note" as their note, required.\n'
                    '  show a button "Keep" with the icon "plus".\nthat\'s all.\n'
                    'to show a notes block\n  show a title "Notes".\n  for every n in their notes, say n.\n'
                    '  when their notes are empty, say "Nothing yet".\n  show a note form.\nthat\'s all.\n'
                    'when someone opens the app\n  add a new dog with name "Rex" and breed "beagle" to their pets.\n'
                    '  add a new cat with name "Tom" to their pets.\nthat\'s all.\n'
                    'on the "One" screen\n  for every pet in their pets, show a pet tile for pet.\n'
                    '  show a notes block.\nthat\'s all.\n'
                    'on the "Two" screen\n  show a text box "Other" as their other, required.\n  show a notes block.\n'
                    'that\'s all.\n'
                    'when someone taps "Keep", add their note to their notes.\n')
        steps = [("GET", "/one", {}), ("POST", "/tap/keep", {"_back": "/two", "f-note": "", "f-other": ""}),
                 ("GET", "/two", {}), ("POST", "/tap/keep", {"_back": "/one", "f-note": "hi"}), ("GET", "/one", {})]
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], steps, BUILD)
        self.assertIn('<div class="card"><strong>Rex</strong><span>beagle</span></div>\n'
                      '<div class="card"><strong>Tom</strong></div>\n<h2>Notes</h2>\n<div class="empty">\n'
                      '<p>Nothing yet</p>\n</div>\n<label>Note<input name="f-note" required', got[0][2])
        self.assertIn('formaction="/tap/keep" data-checks="f-note"><svg', got[0][2])
        self.assertEqual(got[1][:2], (303, "/two"))
        self.assertIn('aria-invalid="true" value=""></label><small class="problem" id="m-f-note" aria-live="polite">'
                      'Note is needed.</small>', got[2][2])
        self.assertIn('id="m-f-other" aria-live="polite"></small>', got[2][2])     # the tap doesn't use it
        self.assertEqual(got[3][:2], (303, "/one"))
        self.assertIn("<h2>Notes</h2>\n<p>hi</p>\n<label>", got[4][2])
        exe = os.path.join(BUILD, "own-parts")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(browse([exe], steps, BUILD), got)
        if os.path.exists(PLAIN_RS):
            subprocess.run([PLAIN_RS, "build", program, "-o", exe + "-rs"], check=True, capture_output=True)
            self.assertEqual(browse([exe + "-rs"], steps, BUILD), got)

    def test_record_screens(self):
        """on the "Shard" screen for a shard in their shards by its code: one shard at its own address, opened from a
        card, a table's row and a link; its boxes change it (checked first), a tap removes it, an address with no
        shard is a page that says so (404); the same pages from every compiler."""
        program = os.path.join(BUILD, "records.eng")
        with open(program, "w") as f:
            f.write('the app is called "Ops".\na shard has a code, a name and iops (number).\n'
                    'when someone opens the app\n'
                    '  add a new shard with code "s-1", name "alpha" and iops 5 to their shards.\n'
                    '  add a new shard with code "s 2/x", name "beta" and iops 7 to their shards.\nthat\'s all.\n'
                    'on the "Shards" screen\n  show a heading "Shards".\n'
                    '  for every shard in their shards, show a card with the name of shard and the iops of shard, '
                    'opening the "Shard" screen for shard.\n'
                    '  show a table of their shards with the columns name and iops, opening the "Shard" screen.\n'
                    'that\'s all.\n'
                    'on the "Shard" screen for a shard in their shards by its code\n'
                    '  show a heading the name of the shard.\n'
                    '  show a text box "Name" as the name of the shard, required.\n'
                    '  show a number box "IOPS" as the iops of the shard, from 1 to 100.\n'
                    '  show a link "All shards" to the "Shards" screen.\n'
                    '  show a button "Save".\n  show a button "Delete".\nthat\'s all.\n'
                    'when someone taps "Save", show a popup "Saved.".\n'
                    'when someone taps "Delete"\n  ask "Delete this shard?" first.\n'
                    '  remove the shard from their shards.\n  show a popup "Deleted.".\nthat\'s all.\n')
        boxes = lambda name, iops: {"_back": "/shard/s-1", "f-edit-shard-name": name, "f-edit-shard-iops": iops}
        steps = [("GET", "/", {}), ("GET", "/shards", {}), ("GET", "/shard/s%202%2Fx", {}), ("GET", "/shard/nope", {}),
                 ("POST", "/tap/save", boxes("", "500")), ("GET", "/shard/s-1", {}), ("GET", "/shard/s%202%2Fx", {}),
                 ("POST", "/tap/save", boxes("gamma", "50")), ("GET", "/shard/s-1", {}),
                 ("POST", "/tap/delete", {"_back": "/shard/s-1"}), ("GET", "/shards", {}), ("GET", "/shard/s-1", {})]
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], steps, BUILD)
        self.assertEqual(got[0][:2], (303, "/shards"))
        self.assertIn('<a class="card link-card" href="/shard/s-1"><strong>alpha</strong><span>5</span></a>\n'
                      '<a class="card link-card" href="/shard/s%202%2Fx"><strong>beta</strong><span>7</span></a>', got[1][2])
        self.assertIn('<tr class="opens-row"><td><a class="row-link" href="/shard/s-1">alpha</a></td>'
                      '<td class="num">5</td></tr>', got[1][2])
        beta = got[2][2]
        self.assertIn('<form method="post" action="/shard/s%202%2Fx"><input type="hidden" name="_back" '
                      'value="/shard/s%202%2Fx"><input type="hidden" name="_csrf" value="[csrf]">\n<h1>beta</h1>', beta)
        self.assertIn('<input name="f-edit-shard-name" required data-required="Name is needed." '
                      'aria-describedby="m-f-edit-shard-name" value="beta">', beta)
        self.assertIn('formaction="/tap/save" data-checks="f-edit-shard-name f-edit-shard-iops">Save', beta)
        self.assertIn('<a class="link" href="/shards">All shards</a>', beta)
        self.assertIn('formaction="/tap/delete" data-ask="Delete this shard?" formnovalidate class="danger">', beta)
        self.assertEqual(got[3][:2], (404, "text/html; charset=utf-8"))
        self.assertIn('<h1>Not found</h1>\n<p>There is no shard at this address. It may have been removed.</p>\n'
                      '<a class="link" href="/shards">Back to Shards</a>', got[3][2])
        self.assertEqual(got[4][:2], (303, "/shard/s-1"))
        self.assertIn('aria-invalid="true" value=""></label><small class="problem" id="m-f-edit-shard-name" '
                      'aria-live="polite">Name is needed.</small>', got[5][2])     # what was typed, and why it is wrong
        self.assertIn('value="500"></label><small class="problem" id="m-f-edit-shard-iops" aria-live="polite">IOPS must '
                      'be from 1 to 100.</small>', got[5][2])
        self.assertIn("<h1>alpha</h1>", got[5][2])                                    # nothing was changed
        self.assertIn('value="beta"', got[6][2])                                      # another shard: its own values
        self.assertEqual(got[7][:2], (303, "/shard/s-1"))
        self.assertIn('Saved.</div>', got[8][2])
        self.assertIn('<h1>gamma</h1>', got[8][2])
        self.assertIn('value="50"></label>', got[8][2])
        self.assertEqual(got[9][:2], (303, "/shards"))
        self.assertIn('Deleted.</div>', got[10][2])
        self.assertNotIn('/shard/s-1"', got[10][2])
        self.assertEqual(got[11][0], 404)
        exe = os.path.join(BUILD, "records")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(browse([exe], steps, BUILD), got)
        if os.path.exists(PLAIN_RS):
            subprocess.run([PLAIN_RS, "build", program, "-o", exe + "-rs"], check=True, capture_output=True)
            self.assertEqual(browse([exe + "-rs"], steps, BUILD), got)

    def test_data_the_app_keeps(self):
        """the app keeps notes: one list every visitor sees and changes (their note stays each visitor's own); with
        remember everything it is there again after a restart; the same pages from every compiler."""
        folder = tempfile.mkdtemp(dir=BUILD)
        program = os.path.join(folder, "board.eng")
        with open(program, "w") as f:
            f.write('the app is called "Board".\nthe app keeps notes.\nremember everything in "board.json".\n'
                    'on the "Notes" screen\n  show a heading "Notes".\n  for every note in the notes, say note.\n'
                    '  when the notes are empty, say "No notes yet".\n'
                    '  show a text box "Note" as their note, required.\n  show a button "Add".\nthat\'s all.\n'
                    'when someone taps "Add", add their note to the notes.\n')
        steps = [("GET", "/notes", {}), ("POST", "/tap/add", {"_back": "/notes", "f-note": "from Ana"}),
                 ("NEW", "", {}), ("POST", "/tap/add", {"_back": "/notes", "f-note": "from Bob"}),
                 ("GET", "/notes", {})]
        again = [("GET", "/notes", {})]

        def run(command):
            if os.path.exists(os.path.join(folder, "board.json")):
                os.remove(os.path.join(folder, "board.json"))
            return browse(command, steps, folder), browse(command, again, folder)
        got, later = run([sys.executable, os.path.join(ROOT, "engc.py"), "run", program])
        self.assertIn("No notes yet", got[0][2])
        self.assertIn("<p>from Ana</p>\n<p>from Bob</p>", got[4][2])       # Bob sees Ana's note
        self.assertIn('name="f-note" required data-required="Note is needed." aria-describedby="m-f-note" '
                      'value="from Bob">', got[4][2])                         # his own box is his
        self.assertIn("<p>from Ana</p>\n<p>from Bob</p>", later[0][2])     # kept between runs
        self.assertIn('value="">', later[0][2])                               # a new visitor's box is empty
        exe = os.path.join(BUILD, "board")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(run([exe]), (got, later))
        if os.path.exists(PLAIN_RS):
            subprocess.run([PLAIN_RS, "build", program, "-o", exe + "-rs"], check=True, capture_output=True)
            self.assertEqual(run([exe + "-rs"]), (got, later))

    def test_kinds_kept_in_a_database(self):
        """the app keeps shards in the database "ops.db": a row for each shard, a column for each field. A restart
        reads them back; a change writes only the rows that changed (a changed shard keeps its id); a field the kind
        gains becomes a new column, and old rows read it as empty. The same rows and pages from every compiler."""
        import sqlite3
        folder = tempfile.mkdtemp(dir=BUILD)
        program = os.path.join(folder, "ops.eng")
        app = ('the app is called "Ops".\na shard has a name, a zone and iops (number){more}.\n'
               'the app keeps shards in the database "ops.db".\nremember everything in "ops.json".\n'
               'add a new shard with name "alpha", zone "eu" and iops 10 to the shards.\n'
               'on the "Home" screen\n  for every shard in the shards, show a card with the name of shard, '
               'the zone of shard and the iops of shard{line}.\n'
               '  show a text box "Name" as their name.\n  show a button "Add".\n  show a button "Grow".\n'
               '  show a button "Drop first".\nthat\'s all.\n'
               'when someone taps "Add", add a new shard with name their name, zone "us" and iops 5{set} to the shards.\n'
               'when someone taps "Grow"\n  for every shard in the shards, add 1 to the iops of shard.\nthat\'s all.\n'
               'when someone taps "Drop first", remove item 1 of the shards from the shards.\n')
        first = app.format(more="", line="", set="")
        second = app.format(more=" and a tier (text)", line=", the tier of shard", set=" and tier \"gold\"")
        steps = [("GET", "/home", {}), ("POST", "/tap/add", {"_back": "/home", "f-name": "beta"}),
                 ("POST", "/tap/add", {"_back": "/home", "f-name": "gamma"}),
                 ("POST", "/tap/drop-first", {"_back": "/home"}), ("GET", "/home", {})]
        again = [("GET", "/home", {}), ("POST", "/tap/grow", {"_back": "/home"}),
                 ("POST", "/tap/add", {"_back": "/home", "f-name": "delta"}), ("GET", "/home", {})]

        def rows():
            con = sqlite3.connect(os.path.join(folder, "ops.db"))
            try:
                return con.execute("SELECT * FROM shards ORDER BY _order").fetchall()
            finally:
                con.close()

        def run(command, build):
            for name in ("ops.db", "ops.json"):
                if os.path.exists(os.path.join(folder, name)):
                    os.remove(os.path.join(folder, name))
            with open(program, "w") as f:
                f.write(first)
            got = browse(build(), steps, folder)
            kept = rows()
            with open(program, "w") as f:
                f.write(second)
            later = browse(build(), again, folder)
            return got, kept, later, rows()
        python = lambda: [sys.executable, os.path.join(ROOT, "engc.py"), "run", program]
        got, kept, later, grown = run("python", python)
        self.assertEqual(kept, [(2, 2.0, "beta", "us", 5), (3, 3.0, "gamma", "us", 5)])   # alpha's row was deleted
        self.assertIn("beta", got[4][2])
        self.assertNotIn("alpha", got[4][2])
        self.assertIn("gamma", later[0][2])                                  # read back after a restart
        self.assertEqual(grown, [(2, 2.0, "beta", "us", 6, ""), (3, 3.0, "gamma", "us", 6, ""),
                                 (4, 4.0, "delta", "us", 5, "gold")])          # the same ids; a new column
        self.assertIn("delta", later[3][2])
        with open(os.path.join(folder, "ops.json")) as f:
            self.assertNotIn("shards", f.read())                              # the database keeps them, not the file

        def native():
            exe = os.path.join(BUILD, "ops")
            engc.build(engc.compile_file(program), exe)
            return [exe]
        self.assertEqual(run("native", native), (got, kept, later, grown))
        if os.path.exists(PLAIN_RS):
            def rust():
                subprocess.run([PLAIN_RS, "build", program, "-o", os.path.join(BUILD, "ops-rs")], check=True,
                               capture_output=True)
                return [os.path.join(BUILD, "ops-rs")]
            self.assertEqual(run("rust", rust), (got, kept, later, grown))

    def test_accounts_and_roles(self):
        """the app has accounts with the roles "admin" and "member": screens to sign up and in (the first account is
        an admin), a new cookie when someone signs in, screens and buttons only for some roles (a 403 page, a popup),
        no password kept anywhere; the same pages from every compiler."""
        folder = tempfile.mkdtemp(dir=BUILD)
        program = os.path.join(folder, "team.eng")
        with open(program, "w") as f:
            f.write('the app is called "Team".\nthe app has accounts with the roles "admin" and "member".\n'
                    'the app keeps notes.\nremember everything in "team.json".\n'
                    'only someone signed in can open the "Notes" screen.\n'
                    'only someone whose role is "admin" can open the "Admin" screen.\n'
                    'only someone whose role is "admin" can tap "Clear".\n'
                    'on the "Notes" screen\n  show a heading "Notes".\n'
                    '  say "Hello," and then their email and then "(" and then their role and then ")".\n'
                    '  for every note in the notes, say note.\n  show a text box "Note" as their note.\n'
                    '  show a button "Add".\n  show a button "Clear".\nthat\'s all.\n'
                    'on the "Admin" screen\n  show a heading "Admin".\n'
                    '  show a table of the accounts with the columns email and role.\nthat\'s all.\n'
                    'when someone taps "Add", add their note to the notes.\n'
                    'when someone taps "Clear", set the notes to an empty list.\n')
        ana = {"_back": "/sign-up", "f-newemail": " Ana@X.io ", "f-newpassword": "secret-12"}
        steps = [("GET", "/notes", {}), ("GET", "/sign-up", {}), ("POST", "/tap/create-account", ana),
                 ("GET", "/notes", {}), ("POST", "/tap/add", {"_back": "/notes", "f-note": "hi"}), ("GET", "/admin", {}),
                 ("NEW", "", {}),
                 ("POST", "/tap/create-account", {"_back": "/sign-up", "f-newemail": "bob@x.io", "f-newpassword": "short"}),
                 ("GET", "/sign-up", {}),
                 ("POST", "/tap/create-account", {"_back": "/sign-up", "f-newemail": "ana@x.io", "f-newpassword": "other-123"}),
                 ("GET", "/sign-up", {}),
                 ("POST", "/tap/create-account", {"_back": "/sign-up", "f-newemail": "bob@x.io", "f-newpassword": "hunter-22"}),
                 ("GET", "/notes", {}), ("GET", "/admin", {}), ("POST", "/tap/clear", {"_back": "/notes"}),
                 ("GET", "/notes", {}), ("POST", "/tap/sign-out", {"_back": "/sign-in"}), ("GET", "/notes", {}),
                 ("POST", "/tap/sign-in", {"_back": "/sign-in", "f-login": "ana@x.io", "f-password": "wrong-one"}),
                 ("GET", "/sign-in", {}),
                 ("POST", "/tap/sign-in", {"_back": "/sign-in", "f-login": "ANA@x.io", "f-password": "secret-12"}),
                 ("GET", "/admin", {}), ("POST", "/tap/clear", {"_back": "/notes"}), ("GET", "/notes", {})]

        def run(command):
            if os.path.exists(os.path.join(folder, "team.json")):
                os.remove(os.path.join(folder, "team.json"))
            got = browse(command, steps, folder)
            with open(os.path.join(folder, "team.json")) as f:
                return got, f.read()
        got, kept = run([sys.executable, os.path.join(ROOT, "engc.py"), "run", program])
        self.assertEqual((got[0][0], got[0][1]), (303, "/sign-in"))                  # not signed in
        self.assertIn('type="password" autocomplete="new-password"', got[1][2])
        self.assertEqual(got[2][1], "/notes")                                          # back where they were going
        self.assertIn("Hello, ana@x.io (admin)", got[3][2])                            # the first account: an admin
        self.assertIn('formaction="/tap/clear"', got[3][2])
        self.assertIn("<td>ana@x.io</td>", got[5][2])
        self.assertIn("A password has at least 8 letters.", got[8][2])
        self.assertIn("There is already an account with this email", got[10][2])
        self.assertIn("Hello, bob@x.io (member)", got[12][2])
        self.assertNotIn('formaction="/tap/clear"', got[12][2])                       # only for admins
        self.assertEqual(got[13][0], 403)
        self.assertIn("Your account can&#39;t do this.", got[15][2])
        self.assertIn("<p>hi</p>", got[15][2])                                         # a member can't clear
        self.assertEqual(got[17][1], "/sign-in")                                       # signed out
        self.assertIn("The email or the password is wrong.", got[19][2])
        self.assertEqual(got[20][1], "/notes")
        self.assertEqual(got[21][0], 200)
        self.assertNotIn("<p>hi</p>", got[23][2])                                      # an admin can
        self.assertNotIn("secret-12", kept)                                            # only the hash is kept
        self.assertIn("pbkdf2-sha256$600000$", kept)
        exe = os.path.join(BUILD, "team")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(run([exe])[0], got)
        if os.path.exists(PLAIN_RS):
            subprocess.run([PLAIN_RS, "build", program, "-o", exe + "-rs"], check=True, capture_output=True)
            self.assertEqual(run([exe + "-rs"])[0], got)

    def test_accessible_by_default(self):
        """Text in the accent and on buttons is readable (4.5 : 1), badges too; a screen without a heading gets one
        for screen readers; a picture says what it shows; the same page from every compiler."""
        program = os.path.join(BUILD, "a11y.eng")
        with open(program, "w") as f:
            f.write('the app uses a light theme with the accent color blue.\n'
                    'a badge saying "Slow" is yellow.\n'
                    'on the "Home" screen\n  show a picture "logo.png" described as "The Shop logo".\n'
                    '  show a picture "wave.png" as decoration.\n  show "Slow" as a badge.\n'
                    '  show a link "Pricing" to "/pricing".\nthat\'s all.\n'
                    'on the "About" screen\n  show a heading "About us".\nthat\'s all.\n')
        steps = [("GET", "/home", {}), ("GET", "/about", {})]
        got = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], steps, BUILD)
        home = got[0][2]
        self.assertIn(':root{--accent-text:#326dcf;--accent-fill:#3472d8}.badge[data-v="Slow"]{--b:#eab308;--bt:#83670d}',
                      home)
        self.assertIn('<h1 class="sr">Home</h1>\n<img src="/logo.png" alt="The Shop logo">\n<img src="/wave.png" alt="">',
                      home)
        self.assertNotIn('class="sr">About', got[1][2])
        from plainc.app import contrast
        for text, under in [("#326dcf", "#f5f6f8"), ("#326dcf", "#ffffff"), ("#ffffff", "#3472d8"), ("#676d7b", "#eef0f3")]:
            self.assertGreaterEqual(contrast(text, under), 4.5, (text, under))
        exe = os.path.join(BUILD, "a11y")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(browse([exe], steps, BUILD), got)
        if os.path.exists(PLAIN_RS):
            subprocess.run([PLAIN_RS, "build", program, "-o", exe + "-rs"], check=True, capture_output=True)
            self.assertEqual(browse([exe + "-rs"], steps, BUILD), got)

    def test_one_stylesheet(self):
        """runtime/app.css is the one copy of the design system; web.c holds it as made by tools/make_app_files.py."""
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_app_files.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_tools_read_it(self):
        program = os.path.join(self.FOLDER, "fitness.eng")
        p = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "fmt", program, "--check"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "explain", program],
                           capture_output=True, text=True)
        self.assertIn('when someone posts to "/tap/save-workout":', p.stdout)

    def test_mistakes(self):
        for text, message in APP_ERRORS:
            with self.subTest(program=text), self.assertRaises(EngError) as e:
                engc.compile_source(text)
            self.assertIn(message, e.exception.message)


class Sites(unittest.TestCase):
    def test_operations_and_graceful_shutdown_in_every_mode(self):
        import concurrent.futures
        import http.client
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        entered, finish = threading.Event(), threading.Event()

        class Slow(BaseHTTPRequestHandler):
            def do_GET(self):
                entered.set()
                if finish.wait(10):
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            try:
                filename = os.path.join(folder, "operations.eng")
                with open(filename, "w") as f:
                    f.write('run the query "create table if not exists note (text text)" on "operations.db".\n'
                            'set progress to "starting".\nremember everything in "state.json".\n'
                            'on the "Home" screen, say "Welcome".\n'
                            'when someone opens "/fast"\n  say "recorded".\n  reply "fast".\nthat\'s all.\n'
                            'when someone opens "/slow"\n'
                            f'  fetch "http://127.0.0.1:{server.server_port}/" into fetched.\n'
                            '  set progress to "finished".\n  reply fetched.\nthat\'s all.\n')
                py = [sys.executable, os.path.join(ROOT, "engc.py")]
                commands = [[*py, "run", filename], [PLAIN_RS, "run", filename]]
                for i, compiler in enumerate((py, [PLAIN_RS])):
                    exe = os.path.join(folder, f"ops-{i}")
                    subprocess.run([*compiler, "build", filename, "-o", exe], check=True, capture_output=True)
                    commands.append([exe])
                for i, cmd in enumerate(commands):
                    entered.clear()
                    finish.clear()
                    cwd = os.path.join(folder, str(i))
                    os.mkdir(cwd)
                    env = dict(os.environ, PORT="0", PLAIN_LOG_FORMAT="json", PLAIN_LOG_LEVEL="info",
                               PLAIN_METRICS_TOKEN="test-token", PLAIN_WEB_EXIT_AFTER="0")
                    with self.subTest(command=cmd), subprocess.Popen(
                            cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True) as proc:
                        try:
                            startup = proc.stderr.readline().strip()
                            self.assertIn("http://localhost:", startup)
                            port = int(startup.rsplit(":", 1)[-1])

                            def get(path, headers=None):
                                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
                                try:
                                    conn.request("GET", path, headers=headers or {})
                                    with conn.getresponse() as response:
                                        return response.status, response.read().decode(), response.getheader("Content-Type")
                                finally:
                                    conn.close()

                            self.assertEqual(get("/health")[:2], (200, "ok\n"))
                            self.assertEqual(get("/fast?secret=hidden")[:2], (200, "fast"))
                            self.assertEqual(get("/metrics")[0], 404)
                            status, metrics, media = get("/metrics", {"Authorization": "Bearer test-token"})
                            self.assertEqual(status, 200)
                            self.assertIn("version=0.0.4", media)
                            self.assertIn('plain_requests_total{line="5",status="200"} 1', metrics)
                            self.assertIn('plain_request_duration_seconds_bucket{le="+Inf"} 3', metrics)
                            self.assertIn("plain_rule_threads_busy 1", metrics)
                            db = os.path.join(cwd, "operations.db")
                            os.rename(db, db + ".offline")
                            self.assertEqual(get("/health")[:2], (503, "Database unavailable.\n"))
                            self.assertFalse(os.path.exists(db))
                            os.rename(db + ".offline", db)
                            self.assertEqual(get("/health")[0], 200)
                            self.assertEqual(get("/home")[0], 200)
                            live = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
                            try:
                                live.request("GET", "/events")
                                with live.getresponse() as stream, concurrent.futures.ThreadPoolExecutor() as executor:
                                    self.assertEqual(stream.getheader("Content-Type"), "text/event-stream")
                                    future = executor.submit(get, "/slow")
                                    try:
                                        self.assertTrue(entered.wait(5), "the request reaches its slow rule")
                                        proc.terminate()
                                    finally:
                                        finish.set()
                                    self.assertEqual(future.result(timeout=6)[:2], (200, "ok"))
                                    self.assertIn(b"retry:", stream.read())
                            finally:
                                live.close()
                            out, err = proc.communicate(timeout=6)
                            self.assertEqual(proc.returncode, 0, err)
                            self.assertNotIn("hidden", out)
                            self.assertNotIn("test-token", out)
                            records = [json.loads(line) for line in out.splitlines()]
                            self.assertIn({"level": "info", "event": "say", "line": 6, "message": "recorded"}, records)
                            self.assertTrue(any(r.get("status") == 503 and r["level"] == "error" for r in records))
                            with open(os.path.join(cwd, "state.json")) as f:
                                self.assertEqual(json.load(f)["globals"]["progress"], "finished")
                        finally:
                            finish.set()
                            if proc.poll() is None:
                                proc.kill()
            finally:
                server.shutdown()
                server.server_close()
                server_thread.join()

    def test_deploy_uses_ssh_scp_systemd_and_health_check(self):
        import configparser

        if not os.path.exists(PLAIN_RS):
            self.skipTest("needs the Rust compiler")
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            filename = os.path.join(folder, "site.eng")
            with open(filename, "w") as f:
                f.write('when someone opens "/", reply "ready".\n')
            for name, script in {
                "ssh": '''printf 'ssh %s\n' "$*" >> "$DEPLOY_TEST_DIR/calls"
case "$*" in
  *mktemp*) printf '/tmp/plain-1234AbCD\n' ;;
  *"sh -s"*) cat > "$DEPLOY_TEST_DIR/install" ;;
esac
''',
                "scp": '''printf 'scp %s\n' "$*" >> "$DEPLOY_TEST_DIR/calls"
test -x "$4" || exit 1
cp "$5" "$DEPLOY_TEST_DIR/unit"
''',
            }.items():
                executable = os.path.join(folder, name)
                with open(executable, "w") as f:
                    f.write("#!/bin/sh\n" + script)
                os.chmod(executable, 0o755)
            env = dict(os.environ, PATH=folder + os.pathsep + os.environ["PATH"], DEPLOY_TEST_DIR=folder)
            result = subprocess.run([PLAIN_RS, "deploy", filename, "user@host.example"], cwd=folder, env=env,
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "Deployed plain-site to user@host.example.\n")
            with open(os.path.join(folder, "calls")) as f:
                ssh_stage, scp, ssh_install = f.read().splitlines()
            self.assertTrue(ssh_stage.endswith("user@host.example mktemp -d /tmp/plain-XXXXXXXX"))
            self.assertTrue(scp.endswith("user@host.example:/tmp/plain-1234AbCD/"))
            self.assertTrue(ssh_install.endswith("user@host.example sh -s -- /tmp/plain-1234AbCD plain-site"))
            unit = configparser.ConfigParser(interpolation=None)
            with open(os.path.join(folder, "unit")) as f:
                unit.read_file(f)
            self.assertEqual(unit.sections(), ["Unit", "Service", "Install"])
            self.assertEqual(unit["Service"]["ExecStart"], "/opt/plain-site/app")
            self.assertTrue(unit["Service"].getboolean("DynamicUser"))
            self.assertIn("http://127.0.0.1:$${PORT:-8080}/health", unit["Service"]["ExecStartPost"])
            self.assertEqual(unit["Install"]["WantedBy"], "multi-user.target")
            with open(os.path.join(folder, "install")) as f:
                install = f.read()
            subprocess.run(["sh", "-n"], text=True, input=install, check=True, capture_output=True)
            self.assertIn('systemctl restart "$service.service"', install)
            self.assertIn("previous-unit", install)
            rejected = subprocess.run([PLAIN_RS, "deploy", filename, "user@host;exit"], cwd=folder, env=env,
                                      text=True, capture_output=True)
            self.assertEqual(rejected.returncode, 1)
            self.assertIn("user@host", rejected.stderr)

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a test certificate")
    def test_https_redirect_and_secure_cookie_in_every_mode(self):
        import http.client
        import ssl

        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                            "-keyout", "key.pem", "-out", "cert.pem"],
                           cwd=folder, check=True, capture_output=True)
            filename = os.path.join(folder, "serve.eng")
            with open(filename, "w") as f:
                f.write('the site uses HTTPS with the certificate "cert.pem" and the key "key.pem".\n'
                        'when someone opens "/home", reply the form token.\n')
            py = [sys.executable, os.path.join(ROOT, "engc.py")]
            commands = [[*py, "run", filename]]
            for i, compiler in enumerate((py, [PLAIN_RS])):
                exe = os.path.join(folder, f"serve-{i}")
                subprocess.run([*compiler, "build", filename, "-o", exe], check=True, capture_output=True)
                subprocess.run([*compiler, "fmt", filename, "--check"], check=True, capture_output=True)
                commands.append([exe])
            for command in ("core", "ir", "explain", "check"):
                self.assertEqual(subprocess.check_output([*py, command, filename]),
                                 subprocess.check_output([PLAIN_RS, command, filename]), command)

            trust = ssl.create_default_context(cafile=os.path.join(folder, "cert.pem"))
            for cmd in commands:
                with self.subTest(command=cmd), subprocess.Popen(
                        cmd, cwd=folder, env=dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="1", PLAIN_PUBLIC_ORIGIN=""),
                        stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True) as proc:
                    try:
                        startup = proc.stderr.readline().strip()
                        self.assertIn("https://localhost:", startup)
                        port = int(startup.rsplit(":", 1)[-1])
                        conn = http.client.HTTPConnection("localhost", port, timeout=5)
                        conn.request("GET", "/home?x=1", headers={"Host": "untrusted.example"})
                        with conn.getresponse() as response:
                            self.assertEqual(response.status, 308)
                            self.assertEqual(response.getheader("Location"), f"https://localhost:{port}/home?x=1")
                            self.assertIsNone(response.getheader("Strict-Transport-Security"))
                        conn.close()
                        conn = http.client.HTTPSConnection("localhost", port, timeout=5, context=trust)
                        conn.request("GET", "/home?x=1")
                        with conn.getresponse() as response:
                            self.assertEqual(response.status, 200)
                            self.assertEqual(response.read().decode(), response.getheader("X-Plain-CSRF"))
                            self.assertEqual(response.getheader("Strict-Transport-Security"), "max-age=31536000")
                            self.assertIn("; Secure", response.getheader("Set-Cookie"))
                        conn.close()
                        self.assertEqual(proc.wait(timeout=5), 0)
                    finally:
                        if proc.poll() is None:
                            proc.kill()

    def test_app_signin_audit_and_lockout_in_every_mode(self):
        import http.client
        from urllib.parse import urlencode

        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            filename = os.path.join(folder, "accounts.eng")
            with open(filename, "w") as f:
                f.write('the app has accounts.\non the "Home" screen, say "Welcome".\n')
            py = [sys.executable, os.path.join(ROOT, "engc.py")]
            commands = [[*py, "run", filename]]
            for i, compiler in enumerate((py, [PLAIN_RS])):
                exe = os.path.join(folder, f"accounts-{i}")
                subprocess.run([*compiler, "build", filename, "-o", exe], check=True, capture_output=True)
                commands.append([exe])
            for cmd in commands:
                with self.subTest(command=cmd), subprocess.Popen(
                        cmd, cwd=folder, env=dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="12"),
                        stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True) as proc:
                    try:
                        startup = proc.stderr.readline().strip()
                        self.assertIn("http://localhost:", startup)
                        port = int(startup.rsplit(":", 1)[-1])
                        cookie, token = "", ""

                        def request(path, form=None):
                            nonlocal cookie, token
                            conn = http.client.HTTPConnection("localhost", port, timeout=5)
                            try:
                                headers = {"Cookie": cookie, "X-Plain-CSRF": token,
                                           "Content-Type": "application/x-www-form-urlencoded"}
                                conn.request("GET" if form is None else "POST", path,
                                             body=None if form is None else urlencode(form), headers=headers)
                                with conn.getresponse() as response:
                                    if response.getheader("Set-Cookie"):
                                        cookie = response.getheader("Set-Cookie").split(";", 1)[0]
                                    token = response.getheader("X-Plain-CSRF")
                                    return response.status, response.getheader("Location"), response.read()
                            finally:
                                conn.close()

                        self.assertEqual(request("/sign-up")[0], 200)
                        self.assertEqual(request("/tap/create-account", {"_back": "/sign-up", "f-newemail": "foo@example.com",
                                                                         "f-newpassword": "fresh password"})[0], 303)
                        self.assertEqual(request("/tap/sign-out", {"_back": "/sign-in"})[0], 303)
                        signin = {"_back": "/sign-in", "f-login": "FOO@example.com", "f-password": "fresh password"}
                        self.assertEqual(request("/tap/sign-in", signin)[:2], (303, "/"))
                        self.assertEqual(request("/tap/sign-out", {"_back": "/sign-in"})[0], 303)
                        for password in ["wrong password"] * 5 + ["fresh password"]:
                            self.assertEqual(request("/tap/sign-in", dict(signin, **{"f-password": password}))[:2],
                                             (303, "/sign-in"))
                        self.assertIn(b"The email or the password is wrong.", request("/sign-in")[2])
                        _, audit = proc.communicate(timeout=5)
                        self.assertEqual(proc.returncode, 0)
                        self.assertNotIn("password", audit)
                        records = [json.loads(line) for line in audit.splitlines()]
                        self.assertEqual([r["result"] for r in records], ["success"] + ["failure"] * 5 + ["locked"])
                        for record in records:
                            self.assertEqual((record["event"], record["account"], record["address"]),
                                             ("signin", "foo@example.com", "127.0.0.1"))
                            self.assertRegex(record["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
                    finally:
                        if proc.poll() is None:
                            proc.kill()

    def test_signed_webhook_in_every_mode(self):
        import hmac
        from urllib.error import HTTPError
        from urllib.request import ProxyHandler, Request, build_opener

        source = os.path.join(BUILD, "webhook.eng")
        with open(source, "w") as f:
            f.write('when someone posts to "/hooks" verifying the signature in "X-Signature" '
                    'with the setting "PLAIN_TEST_WEBHOOK_KEY"\n'
                    '  set data to the body of the request.\n'
                    '  reply with status 202.\n'
                    '  reply (the text at the path "event" in data) and then (the header "X-Source").\n'
                    'that\'s all.\n')
        python = [sys.executable, os.path.join(ROOT, "engc.py")]
        commands = [[*python, "run", source]]
        for i, compiler in enumerate((python, [PLAIN_RS])):
            exe = os.path.join(BUILD, f"webhook-{i}")
            subprocess.run([*compiler, "build", source, "-o", exe], check=True, capture_output=True)
            commands.append([exe])
        for cmd in ("core", "ir", "explain", "check"):
            self.assertEqual(subprocess.check_output([*python, cmd, source]),
                             subprocess.check_output([PLAIN_RS, cmd, source]), cmd)
        for compiler in (python, [PLAIN_RS]):
            subprocess.run([*compiler, "fmt", source, "--check"], check=True, capture_output=True)
        payload = '{ "event" : "Café" }\n'.encode()
        signature = "sha256=" + hmac.digest(b"test signing key", payload, "sha256").hex()
        open_request = build_opener(ProxyHandler({})).open
        for cmd in commands:
            with self.subTest(command=cmd), subprocess.Popen(
                    cmd, cwd=BUILD, env=dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="3",
                                             PLAIN_TEST_WEBHOOK_KEY="test signing key"),
                    stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
                try:
                    port = process.stderr.readline().strip().rsplit(":", 1)[-1]
                    url = f"http://127.0.0.1:{port}/hooks"
                    with open_request(Request(url, payload, {"x-signature": signature, "X-Source": "Orders"}), timeout=5) as response:
                        self.assertEqual((response.status, response.read().decode()), (202, "Café Orders"))
                    for data, headers in ((payload, {}), (payload + b" ", {"X-Signature": signature})):
                        with self.assertRaises(HTTPError) as error:
                            open_request(Request(url, data, headers), timeout=5)
                        with error.exception as response:
                            self.assertEqual((response.code, response.read()), (403, b"Invalid request signature."))
                    self.assertEqual(process.wait(timeout=5), 0)
                finally:
                    if process.poll() is None:
                        process.kill()

    STEPS = [("GET", "/", {}), ("POST", "/add", {"text": "<b>milk</b>"}), ("POST", "/add", {"text": "tea"}),
             ("GET", "/", {}), ("GET", "/notes/2", {}), ("GET", "/notes/9", {}), ("GET", "/nowhere", {})]

    def run_site(self, command):
        folder = os.path.join(EX, "web")
        db = os.path.join(folder, "notes.db")
        if os.path.exists(db):
            os.remove(db)
        try:
            return browse(command, self.STEPS, folder)
        finally:
            if os.path.exists(db):
                os.remove(db)

    def test_notes_site_in_every_mode(self):
        program = os.path.join(EX, "web", "notes.eng")
        got = self.run_site([sys.executable, os.path.join(ROOT, "engc.py"), "run", program])
        self.assertEqual(got[1][:2], (303, "/"))
        self.assertIn("2 notes. You have added 2.", got[3][2])
        self.assertIn("&lt;b&gt;milk&lt;/b&gt;", got[3][2])
        self.assertEqual(got[3][1], "text/html; charset=utf-8")
        self.assertEqual(got[4][2], '{"id": 2, "text": "tea"}')
        self.assertEqual(got[5][2], "There is no such note.")
        self.assertEqual(got[6][:3], (404, "text/plain; charset=utf-8", "Not found"))
        exe = os.path.join(BUILD, "notes-site")
        engc.build(engc.compile_file(program), exe)
        self.assertEqual(self.run_site([exe]), got)
        if shutil.which("cargo") and os.path.exists(PLAIN_RS):
            exe2 = os.path.join(BUILD, "notes-site-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe2], check=True, capture_output=True)
            self.assertEqual(self.run_site([exe2]), got)

    def test_failing_rule_answers_500_and_keeps_serving(self):
        path = os.path.join(BUILD, "boom.eng")
        with open(path, "w") as f:
            f.write('set nought to 0.\nwhen someone opens "/boom", reply 1 / nought.\nwhen someone opens "/", reply "ok".\n')
        steps = [("GET", "/boom", {}), ("GET", "/", {})]
        a = browse([sys.executable, os.path.join(ROOT, "engc.py"), "run", path], steps, BUILD)
        exe = os.path.join(BUILD, "boom")
        engc.build(engc.compile_file(path), exe)
        b = browse([exe], steps, BUILD)
        self.assertEqual(a, b)
        self.assertEqual(a[0][2], "Something went wrong: Division by zero.")
        self.assertEqual(a[1][2], "ok")

    ACCOUNT_STEPS = [("GET", "/", {}), ("POST", "/signup", {"name": "ana", "password": "short"}),
                     ("POST", "/signup", {"name": "ana", "password": "long enough"}), ("GET", "/", {}),
                     ("GET", "/signout", {}), ("GET", "/", {}),
                     ("POST", "/signin", {"name": "ana", "password": "wrong password"}),
                     ("POST", "/signin", {"name": "ana", "password": "long enough"}), ("GET", "/", {}),
                     ("POST", "/signup", {"name": "ana", "password": "another one"})]

    def test_accounts_sign_up_in_and_out(self):
        program = os.path.join(EX, "web", "accounts.eng")
        folder = os.path.join(EX, "web")
        db = os.path.join(folder, "accounts.db")
        exe = os.path.join(BUILD, "accounts-site")
        engc.build(engc.compile_file(program), exe)
        commands = [[sys.executable, os.path.join(ROOT, "engc.py"), "run", program], [exe]]
        if shutil.which("cargo") and os.path.exists(PLAIN_RS):
            exe2 = os.path.join(BUILD, "accounts-site-rs")
            subprocess.run([PLAIN_RS, "build", program, "-o", exe2], check=True, capture_output=True)
            commands.append([exe2])
        try:
            results = []
            for command in commands:
                if os.path.exists(db):
                    os.remove(db)
                results.append(browse(command, self.ACCOUNT_STEPS, folder))
            got = results[0]
            self.assertIn("Hello, guest.", got[0][2])
            self.assertIn("at least 8 letters", got[1][2])
            self.assertEqual(got[2][:2], (303, "/"))
            self.assertIn("Hello, ana.", got[3][2])
            self.assertIn("Hello, guest.", got[5][2])
            self.assertIn("Wrong name or password.", got[6][2])
            self.assertEqual(got[7][:2], (303, "/"))
            self.assertIn("Hello, ana.", got[8][2])
            self.assertIn("That name is taken.", got[9][2])
            for other in results[1:]:
                self.assertEqual(other, got)
            # the hash the last binary kept is checked by the interpreter
            import sqlite3
            stored = sqlite3.connect(db).execute("select hash from people").fetchone()[0]
            self.assertRegex(stored, r"^pbkdf2-sha256\$600000\$[0-9a-f]{32}\$[0-9a-f]{64}$")
            check = ('set h to "' + stored + '".\nif "long enough" matches the password hash h, say "yes".\n'
                     'if "long enougH" matches the password hash h, say "no".\n')
            self.assertEqual(run_text(check), "yes\n")
        finally:
            if os.path.exists(db):
                os.remove(db)

    TODO_STEPS = [("GET", "/", {}), ("POST", "/add", {"task": "milk"}), ("POST", "/add", {"task": "<b>tea</b>"}),
                  ("GET", "/", {}), ("GET", "/manifest.webmanifest", {}), ("GET", "/icon.svg", {}),
                  ("GET", "/clear", {}), ("GET", "/", {})]

    PARALLEL = ('set hits to 0.\nset seen to an empty list.\n'
                'when someone opens "/hit"\n  add 1 to hits.\n  add hits to seen.\n  reply "ok".\nthat\'s all.\n'
                'when someone opens "/mine"\n  add 1 to their count.\n  set note to "visit" and then their count.\n'
                '  reply note.\nthat\'s all.\n'
                'when someone opens "/total", reply (hits and then "/" and then the number of items in seen).\n'
                'run the query "create table if not exists notes (text text)" on "parallel.db".\n'
                'when someone opens "/note"\n  run the query "insert into notes (text) values (?)" on "parallel.db" with "x".\n'
                '  reply "ok".\nthat\'s all.\n'
                'when someone opens "/notes"\n'
                '  run the query "select count(*) as n from notes" on "parallel.db" and remember the rows as rows.\n'
                '  reply rows.\nthat\'s all.\n')

    def test_rules_run_at_the_same_time(self):
        """Many visitors at once on a native site with several rule threads: no change to shared names is lost,
        each visitor's own values go up one by one, and every request is answered."""
        import http.client
        import threading
        path = os.path.join(BUILD, "parallel.eng")
        with open(path, "w") as f:
            f.write(self.PARALLEL)
        program = engc.compile_file(path)
        self.assertEqual(re.findall(r"pl_rules_lock\(i32 (\d)\)", engc.emit_llvm(program)), ["2", "1", "0", "0", "0"])
        exes = [os.path.join(BUILD, "parallel")]
        engc.build(program, exes[0])
        if shutil.which("cargo") and os.path.exists(PLAIN_RS):
            exes.append(os.path.join(BUILD, "parallel-rs"))
            subprocess.run([PLAIN_RS, "build", path, "-o", exes[1]], check=True, capture_output=True)
        visitors, each = 8, 40
        for exe, threads in [(e, t) for e in exes for t in ("8", "1")]:
            with self.subTest(exe=exe, threads=threads):
                db = os.path.join(BUILD, "parallel.db")
                if os.path.exists(db):
                    os.remove(db)
                env = dict(os.environ, PORT="0", PLAIN_WEB_THREADS=threads,
                           PLAIN_WEB_EXIT_AFTER=str(visitors * each * 3 + 2))
                p = subprocess.Popen([exe], env=env, stderr=subprocess.PIPE, text=True, cwd=BUILD)
                port = int(p.stderr.readline().strip().rsplit(":", 1)[-1])
                wrong = []

                def visitor(i):
                    cookie = None
                    for k in range(each):
                        for where in ("/hit", "/mine", "/note"):
                            c = http.client.HTTPConnection("127.0.0.1", port, timeout=20,
                                                           source_address=(f"127.0.0.{i + 2}", 0))
                            c.request("GET", where, headers={"Cookie": cookie} if cookie else {})
                            r = c.getresponse()
                            body = r.read().decode()
                            c.close()
                            if r.getheader("Set-Cookie") and where == "/mine":
                                cookie = r.getheader("Set-Cookie").split(";")[0]
                            if body != {"/mine": f"visit {k + 1}"}.get(where, "ok"):
                                wrong.append((i, k, body))
                ts = [threading.Thread(target=visitor, args=(i,)) for i in range(visitors)]
                for t in ts:
                    t.start()
                for t in ts:
                    t.join()
                answers = []
                for where in ("/total", "/notes"):
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
                    c.request("GET", where)
                    answers.append(c.getresponse().read().decode())
                    c.close()
                self.assertEqual(p.wait(timeout=20), 0)
                self.assertEqual(wrong, [])
                n = visitors * each
                self.assertEqual(answers, [f"{n} / {n}", f'[{{"n": {n}}}]'])
                os.remove(db)

    def test_installable_app_built_from_sentences(self):
        import json
        program = os.path.join(EX, "web", "todo.eng")
        folder = os.path.join(EX, "web")
        db = os.path.join(folder, "todo.db")
        exe = os.path.join(BUILD, "todo-app")
        engc.build(engc.compile_file(program), exe)
        commands = [[sys.executable, os.path.join(ROOT, "engc.py"), "run", program], [exe]]
        if shutil.which("cargo") and os.path.exists(PLAIN_RS):
            subprocess.run([PLAIN_RS, "build", program, "-o", exe + "-rs"], check=True, capture_output=True)
            commands.append([exe + "-rs"])
        try:
            results = []
            for command in commands:
                if os.path.exists(db):
                    os.remove(db)
                results.append(browse(command, self.TODO_STEPS, folder))
            got = results[0]
            for other in results[1:]:
                self.assertEqual(other, got)
            self.assertEqual(got[0][1], "text/html; charset=utf-8")
            self.assertIn('<meta name="viewport"', got[0][2])
            self.assertIn('<link rel="manifest" href="/manifest.webmanifest">', got[0][2])
            self.assertIn("<ul><li>milk</li><li>&lt;b&gt;tea&lt;/b&gt;</li></ul>", got[3][2])
            self.assertIn('<form method="post" action="/add"><input type="hidden" name="_csrf" value="[csrf]">'
                          '<label>task<input name="task" type="text"></label> '
                          '<button type="submit">Add</button></form>', got[3][2])
            self.assertEqual(got[4][1], "application/manifest+json")
            self.assertEqual(json.loads(got[4][2])["name"], "todo")
            self.assertEqual(got[5][1], "image/svg+xml")
            self.assertIn(">T</text>", got[5][2])
            self.assertIn("<ul></ul>", got[7][2])
        finally:
            if os.path.exists(db):
                os.remove(db)

    def test_a_stalled_visitor_holds_up_no_one(self):
        import socket
        import urllib.request
        path = os.path.join(BUILD, "quick.eng")
        with open(path, "w") as f:
            f.write('when someone opens "/", reply "quick".\n')
        exe = os.path.join(BUILD, "quick")
        engc.build(engc.compile_file(path), exe)
        commands = [[sys.executable, os.path.join(ROOT, "engc.py"), "run", path], [exe]]
        if shutil.which("cargo") and os.path.exists(PLAIN_RS):
            subprocess.run([PLAIN_RS, "build", path, "-o", exe + "-rs"], check=True, capture_output=True)
            commands.append([exe + "-rs"])
        for command in commands:
            with self.subTest(command=command[-1]):
                env = dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="1", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
                p = subprocess.Popen(command, cwd=BUILD, env=env, stderr=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True)
                port = int(p.stderr.readline().strip().rsplit(":", 1)[-1])
                stalled = socket.create_connection(("127.0.0.1", port))
                stalled.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n")       # and never finishes
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                self.assertEqual(opener.open(f"http://127.0.0.1:{port}/", timeout=5).read(), b"quick")
                stalled.close()
                p.wait(timeout=10)

    def test_templates_and_html(self):
        text = ('set page to "<p>{{name}} ({{age}}) {{missing}}</p>".\nset v to an empty table.\n'
                'set the v of "name" to "<Ann & Bob>".\nset the v of "age" to "7".\nsay page filled with v.\n'
                'say "a < b" as html.\n')
        expected = "<p>&lt;Ann &amp; Bob&gt; (7) {{missing}}</p>\na &lt; b\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_site_words_only_in_rules(self):
        for text in ('say the form field "x".\n', 'go to "/".\n',
                     'when someone opens "/", reply "a".\nwhen someone sends "/start", reply "b".\n'):
            with self.subTest(text=text), self.assertRaises(EngError):
                engc.compile_source(text)


class Errors(unittest.TestCase):
    def test_plus_times_is_ambiguous(self):
        with self.assertRaises(AmbiguityError) as cm:
            engc.compile_source(src("ambiguous.eng"))
        self.assertIn("1 plus (2 times 3)", cm.exception.message)
        self.assertIn("(1 plus 2) times 3", cm.exception.message)

    def test_typo_suggestion(self):
        with self.assertRaises(EngError) as cm:
            engc.compile_source(src("typo.eng"))
        self.assertIn('Did you mean "print"', cm.exception.message)

    def test_type_conflict(self):
        with self.assertRaises(EngError) as cm:
            engc.compile_source(src("type_error.eng"))
        self.assertEqual(cm.exception.line, 2)
        self.assertIn("whole number", cm.exception.message)

    def test_mixed_list(self):
        with self.assertRaises(EngError):
            engc.compile_source('set x to 1, "two" and 3.')

    def test_break_outside_loop(self):
        with self.assertRaises(EngError):
            engc.compile_source("stop the loop.")

    def test_runtime_errors_match(self):
        cases = ["set l to 1, 2 and 3.\nsay item 5 of l.\n",
                 "set x to 0.\nsay 5 / x.\n",
                 'say "abc" as a number.\n',
                 'the price of "tea" is 5.\nsay the price of "milk".\n',
                 'read the file "nowhere.txt" into t.\n']
        for text in cases:
            a, b = interpreted(text), native(text)
            self.assertEqual(a, b, text)
            self.assertEqual(a[2], 1, text)
            self.assertTrue(a[1].startswith("prog.eng, line "), a[1])


class Examples(unittest.TestCase):
    """Every example: interpreter, native binary and the recorded output agree."""

    def test_examples(self):
        paths = sorted(glob.glob(os.path.join(EX, "*.expected")) + glob.glob(os.path.join(EX, "*", "*.expected")))
        self.assertGreater(len(paths), 10)
        for expected_path in paths:
            program = expected_path[:-len(".expected")] + ".eng"
            folder = os.path.dirname(program)
            inp_path = expected_path[:-len(".expected")] + ".input"
            inp = open(inp_path).read() if os.path.exists(inp_path) else ""
            expected = open(expected_path, encoding="utf-8").read()
            with self.subTest(program=os.path.relpath(program, EX)):
                p = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "run", program], input=inp,
                                   capture_output=True, text=True, cwd=folder)
                self.assertEqual(p.stdout, expected)
                exe = os.path.join(BUILD, os.path.basename(program)[:-4])
                engc.build(engc.compile_file(program), exe)
                p = subprocess.run([exe], input=inp, capture_output=True, text=True, cwd=folder)
                self.assertEqual(p.stdout, expected)

    def test_todo_cli(self):
        work = tempfile.mkdtemp(prefix="plain-todo-")
        exe = os.path.join(BUILD, "todo")
        engc.build(engc.compile_file(os.path.join(EX, "todo.eng")), exe)
        steps = [(["add", "milk"], "Added: milk\n"), (["add", "bread"], "Added: bread\n"),
                 ([], "1. milk\n2. bread\n"), (["done", "1"], "Done: milk\n"), ([], "1. bread\n")]
        for args, expected in steps:
            out = subprocess.run([exe, *args], capture_output=True, text=True, cwd=work).stdout
            self.assertEqual(out, expected, args)


def bot_replies(name, script, backend, cwd=None):
    """Talk to a bot through the fake Telegram server, interpreted or compiled."""
    path = os.path.join(BOTS, name)
    mock = MockTelegram(script)
    if backend == "native":
        exe = os.path.join(BUILD, name[:-4] + "-bot")
        engc.build(engc.compile_file(path), exe)
        cmd = [exe]
    elif backend == "rust":
        exe = os.path.join(BUILD, name[:-4] + "-rs-bot")
        subprocess.run([PLAIN_RS, "build", path, "-o", exe], check=True, capture_output=True)
        cmd = [exe]
    else:
        cmd = [sys.executable, os.path.join(ROOT, "engc.py"), "run", path]
    old = os.getcwd()
    os.chdir(cwd or BUILD)
    try:
        return mock.run(cmd)
    finally:
        os.chdir(old)


STD = r"""a book has a title, a year (number), a price (decimal), some tags (a list of texts) and an author (a person).
a person has a name and an age (number).
set dune to a new book with title "Dune \"1\"", year 1965 and price 9.5.
add "sf" to the tags of dune.
set the author of dune to a new person with name "Frank" and age 60.
set data to dune as json.
say data.
set copy to data as a book.
say the title of copy and then the name of the author of copy and then the price of copy.
set many to "[{\"title\": \"A\", \"year\": 1}, {\"title\": \"B\"}]" as a list of books.
say the number of items in many and then the year of item 1 of many and then the price of item 2 of many.
set counts to "{\"a\": 1, \"b\": 2}" as a table of numbers.
say counts.
try to set bad to "{oops" as a book, and if that fails, say the error.
say pi with 3 decimals.
say the sine of 0 and then the logarithm of 1.
say the position of "lo" in "hello" and then the position of "z" in "hello".
say "[" and then "ab" padded to 5 and then "]" and then "ab" padded on the left to 5 and then "]".
say "ab" repeated 3 times.
say the code of "A" and then the letter with code 1046.
say 3.14159 with 2 decimals.
run "echo hi; exit 3" and remember the output as out.
say out and then the exit code.
say the environment variable "PLAIN_TEST_VAR".
set t to the current time.
if the year of t is more than 2020, say "year ok".
if the current timestamp is more than 1600000000, say "timestamp ok".
set start to the current time in milliseconds.
wait 50 milliseconds.
if the current time in milliseconds minus start is at least 40, say "wait ok".
set r to a random decimal from 0 to 1.
if r is at least 0 and r is less than 1, say "random ok".
"""

STD_OUT = """{"title": "Dune \\"1\\"", "year": 1965, "price": 9.5, "tags": ["sf"], "author": {"name": "Frank", "age": 60}}
Dune "1" Frank 9.5
2 1 0.0
a: 1, b: 2
The text is not valid JSON.
3.142
0.0 0.0
4 0
[ab   ]   ab]
ababab
65 Ж
3.14
hi
3
xyz
year ok
timestamp ok
wait ok
random ok
"""


class Library(unittest.TestCase):
    """The standard library: JSON, numbers, text, time and the system, in both modes."""

    def test_standard_library(self):
        os.environ["PLAIN_TEST_VAR"] = "xyz"
        self.assertEqual(interpreted(STD), (STD_OUT, "", 0))
        self.assertEqual(native(STD), (STD_OUT, "", 0))

    def test_field_types(self):
        with self.assertRaises(EngError) as e:
            engc.compile_source("a book has a title (colour).\n")
        self.assertIn('I don\'t know the type "colour"', str(e.exception))


class Email(unittest.TestCase):
    def programs(self, source):
        filename = os.path.join(BUILD, "email.eng")
        with open(filename, "w") as f:
            f.write(source)
        py = [sys.executable, os.path.join(ROOT, "engc.py")]
        commands = [[*py, "run", filename]]
        for i, compiler in enumerate((py, [PLAIN_RS])):
            exe = os.path.join(BUILD, f"email-{i}")
            subprocess.run([*compiler, "build", filename, "-o", exe], check=True, capture_output=True)
            commands.append([exe])
        for cmd in ("check", "ir", "explain"):
            self.assertEqual(subprocess.check_output([*py, cmd, filename]),
                             subprocess.check_output([PLAIN_RS, cmd, filename]), cmd)
        return commands

    def test_smtp_and_development_outbox(self):
        from email import policy
        from email.parser import BytesParser
        import queue
        import socketserver

        messages = queue.Queue()

        class Sink(socketserver.StreamRequestHandler):
            def handle(self):
                self.wfile.write(b"220 localhost test sink\r\n")
                envelope = []
                while line := self.rfile.readline(4096):
                    command = line.split(b" ", 1)[0].strip().upper()
                    if command in (b"MAIL", b"RCPT"):
                        parameter, value = line.split(b" ", 1)[1].strip().split(b":", 1)
                        envelope.append(command + b" " + parameter.upper() + b":" + value)
                    if command == b"DATA":
                        self.wfile.write(b"354 Send data\r\n")
                        parts = []
                        while (part := self.rfile.readline(4096)) not in (b".\r\n", b""):
                            parts.append(part)
                        messages.put((envelope, b"".join(parts)))
                    if command == b"QUIT":
                        self.wfile.write(b"221 Bye\r\n")
                        return
                    self.wfile.write(b"250 OK\r\n")

        source = 'send an email to "reader@example.com" with the subject "Café notice" saying "Welcome, reader.".\n'
        commands = self.programs(source)
        env = dict(os.environ, SMTP_URL="", SMTP_FROM="writer@example.com",
                   NO_PROXY="localhost,127.0.0.1", no_proxy="localhost,127.0.0.1")
        reference = None
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Sink)
        with server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for cmd in commands:
                    with tempfile.TemporaryDirectory(dir=BUILD) as folder:
                        run = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, text=True, timeout=10)
                        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "", "Email written to .plain-outbox.\n"))
                        out = glob.glob(os.path.join(folder, ".plain-outbox", "*.eml"))
                        self.assertEqual(len(out), 1)
                        with open(out[0], "rb") as f:
                            data = f.read()
                        parsed = BytesParser(policy=policy.default).parsebytes(data)
                        self.assertEqual((str(parsed["To"]), str(parsed["Subject"]), parsed.get_content()),
                                         ("reader@example.com", "Café notice", "Welcome, reader."))
                        if reference is not None:
                            self.assertEqual(data, reference)
                        reference = data
                        live = dict(env, SMTP_URL=f"smtp://127.0.0.1:{server.server_address[1]}")
                        sent = subprocess.run(cmd, cwd=folder, env=live, capture_output=True, text=True, timeout=10)
                        self.assertEqual((sent.returncode, sent.stdout, sent.stderr), (0, "", ""))
                        envelope, delivered = messages.get(timeout=5)
                        self.assertEqual(envelope, [b"MAIL FROM:<writer@example.com>", b"RCPT TO:<reader@example.com>"])
                        self.assertEqual(delivered, data)
                        self.assertEqual(glob.glob(os.path.join(folder, ".plain-outbox", "*.eml")), out)
            finally:
                server.shutdown()
                thread.join()

    def test_rejects_invalid_addresses_and_header_injection(self):
        source = ('try to send an email to "bad address" with the subject "Hello" saying "Hi", '
                  'and if that fails, say the error.\n'
                  'try to send an email to "reader@example.com" with the subject "Hi\\nBcc: other@example.com" saying "Hi", '
                  'and if that fails, say the error.\n')
        env = dict(os.environ, SMTP_URL="", SMTP_FROM="")
        for cmd in self.programs(source):
            with tempfile.TemporaryDirectory(dir=BUILD) as folder:
                run = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual((run.returncode, run.stderr), (0, ""))
                self.assertEqual(run.stdout, "The email recipient must be one valid address.\n"
                                            "An email subject must have at most 180 bytes and no control characters.\n")
                self.assertFalse(os.path.exists(os.path.join(folder, ".plain-outbox")))


class Web(unittest.TestCase):
    """fetch and send against a small server on this machine."""

    @classmethod
    def setUpClass(cls):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body=b""):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/setting-header":
                    if self.headers.get("Authorization") == "test credential":
                        self.reply(200, b"accepted")
                    else:
                        self.reply(401)
                elif self.path == "/setting-redirect":
                    self.send_response(302)
                    self.send_header("Location", "/setting-header")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path.startswith("/background-deadline/"):
                    with self.server.retry_lock:
                        self.server.retry_counts[self.path] = self.server.retry_counts.get(self.path, 0) + 1
                    # Keep the connection open without response headers.
                    # The one-attempt fetch must end by its own deadline.
                    self.connection.settimeout(5)
                    try:
                        self.connection.recv(1)
                    except (TimeoutError, ConnectionResetError):
                        pass
                elif self.path.startswith("/retry/"):
                    with self.server.retry_lock:
                        count = self.server.retry_counts.get(self.path, 0) + 1
                        self.server.retry_counts[self.path] = count
                    code = int(self.path.split("/")[2])
                    self.reply(code if count < 3 or code == 404 else 200, str(count).encode())
                elif self.path == "/wait":
                    self.server.release.wait(8)
                    try:
                        self.reply(200, b"late")
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                elif self.path.startswith("/slow/"):
                    import time
                    time.sleep(0.3)
                    self.reply(200, self.path[6:].encode())
                elif self.path == "/weather":
                    self.reply(200, json.dumps({"latitude": 43.25, "current_weather": {
                        "temperature": 21.44, "windspeed": 7.2, "weathercode": 0}}).encode())
                else:
                    self.reply(404)

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                if self.path.startswith(("/retry/", "/setting-")):
                    self.do_GET()
                else:
                    self.reply(200, f"{self.headers['Content-Type']} | {body}".encode())

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.retry_lock = threading.Lock()
        cls.server.retry_counts = {}
        cls.server.release = threading.Event()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.no_proxy = os.environ.get("NO_PROXY")
        os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"

    @classmethod
    def tearDownClass(cls):
        cls.server.release.set()
        cls.server.shutdown()
        if cls.no_proxy is None:
            os.environ.pop("NO_PROXY", None)
        else:
            os.environ["NO_PROXY"] = cls.no_proxy

    def test_weather_example(self):
        program = os.path.join(EX, "weather.eng")
        exe = os.path.join(BUILD, "weather")
        engc.build(engc.compile_file(program), exe)
        cases = [("/weather", "Lisbon: 21.4 °C, wind 7.2 km/h.\nClear sky.\n"),
                 ("/missing", f"Could not get the weather: The request to {self.url}/missing failed with status 404.\n")]
        for path, expected in cases:
            with self.subTest(path=path):
                p = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "run", program, self.url + path],
                                   capture_output=True, text=True)
                self.assertEqual(p.stdout, expected)
                p = subprocess.run([exe, self.url + path], capture_output=True, text=True)
                self.assertEqual(p.stdout, expected)

    def test_fetch_at_the_same_time(self):
        text = (f'to find the page at an address\n  fetch the address into page.\n  give back page.\nthat\'s all.\n'
                f'set links to ("{self.url}/slow/a" and "{self.url}/slow/b").\n'
                f'add "{self.url}/slow/c" to links.\nadd "{self.url}/slow/d" to links.\n'
                f'set pages to the page at link for every link in links, at the same time.\nsay pages.\n'
                f'try to say the page at link for every link in ("{self.url}/missing" and "{self.url}/slow/x") at the same time, '
                f'and if that fails, say the error.\n')
        expected = f"a, b, c and d\nThe request to {self.url}/missing failed with status 404.\n"
        self.assertEqual(interpreted(text)[0], expected)
        self.assertEqual(native(text), (expected, "", 0))

    def test_native_parallel_fetch_rendezvous(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        compilers = ([sys.executable, os.path.join(ROOT, "engc.py")], [PLAIN_RS])
        env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
        env.update(PLAIN_NO_UPDATE_CHECK="1", PLAIN_WORKERS="2", PLAIN_QUEUE_LIMIT="0")
        for compiler in compilers:
            with self.subTest(compiler=compiler), tempfile.TemporaryDirectory() as folder:
                both_arrived = threading.Barrier(2, timeout=5)
                paths = []
                paths_lock = threading.Lock()

                class Handler(BaseHTTPRequestHandler):
                    def do_GET(self):
                        with paths_lock:
                            paths.append(self.path)
                        if self.path not in ("/first", "/second"):
                            self.send_error(404)
                            return
                        # Neither request receives headers until both have
                        # reached independent handlers. Serial fetch fails.
                        try:
                            both_arrived.wait()
                        except threading.BrokenBarrierError:
                            self.send_error(503)
                            return
                        body = self.path[1:].encode()
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)

                    def log_message(self, *args):
                        pass

                with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                    url = f"http://127.0.0.1:{server.server_port}"
                    source = os.path.join(folder, "parallel.eng")
                    binary = os.path.join(folder, "parallel")
                    with open(source, "w", encoding="utf-8") as f:
                        f.write("to find the page at an address\n"
                                "  fetch the address into page.\n"
                                "  give back page.\nthat's all.\n"
                                f'set links to ("{url}/first" and "{url}/second").\n'
                                'say the page at link for every link in links, at the same time.\n')
                    options = dict(cwd=folder, env=env, capture_output=True, text=True)
                    subprocess.run([*compiler, "build", source, "-o", binary],
                                   check=True, timeout=60, **options)
                    peer = threading.Thread(target=server.serve_forever)
                    peer.start()
                    try:
                        result = subprocess.run([binary], timeout=8, **options)
                    finally:
                        both_arrived.abort()
                        server.shutdown()
                        peer.join()
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (0, "first and second\n", ""))
                    with paths_lock:
                        self.assertCountEqual(paths, ["/first", "/second"])

    def test_send(self):
        text = (f'a order has a dish and a count.\nset o to a new order with dish "plov" and count 2.\n'
                f'send o to "{self.url}/orders" and remember the reply as r.\nsay r.\n'
                f'send "hi" to "{self.url}/notes" and remember the reply as r.\nsay r.\n'
                f'try to send "x" to "http://127.0.0.1:1/", and if that fails, say the error.\n')
        expected = ('application/json | {"dish": "plov", "count": 2}\ntext/plain; charset=utf-8 | hi\n'
                    "I couldn't reach http://127.0.0.1:1/.\n")
        self.assertEqual(interpreted(text), (expected, "", 0))
        self.assertEqual(native(text), (expected, "", 0))

    def test_retries_on_transient_statuses_only(self):
        py = [sys.executable, os.path.join(ROOT, "engc.py")]
        for index, compiler in enumerate((None, py, [PLAIN_RS])):
            with self.subTest(compiler=compiler):
                fetch, post, missing = [f"{self.url}/retry/{code}/{index}" for code in (503, 429, 404)]
                program = os.path.join(BUILD, f"retry-{index}.eng")
                with open(program, "w") as f:
                    f.write(f'fetch "{fetch}" into data, waiting at most 1 second, trying 3 times.\nsay data.\n'
                            f'send "test" to "{post}" and remember the reply as data, trying 3 times.\nsay data.\n'
                            f'try to fetch "{missing}" into data, trying 3 times, and if that fails, say the error kind.\n')
                if compiler is None:
                    cmd = [*py, "run", program]
                else:
                    exe = os.path.join(BUILD, f"retry-{index}")
                    subprocess.run([*compiler, "build", program, "-o", exe], check=True, capture_output=True)
                    cmd = [exe]
                done = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "3\n3\nnetwork\n", ""))
                with self.server.retry_lock:
                    actual = [self.server.retry_counts[url.removeprefix(self.url)] for url in (fetch, post, missing)]
                self.assertEqual(actual, [3, 3, 1])

    def test_background_http_error_is_preserved_across_joins(self):
        compilers = ([sys.executable, os.path.join(ROOT, "engc.py")], [PLAIN_RS])
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "main.eng")
            with open(os.path.join(folder, "request.eng"), "w", encoding="utf-8") as f:
                f.write("to find the page at an address\n"
                        "  fetch the address into page.\n"
                        "  give back page.\nthat's all.\n")
            for index, compiler in enumerate(compilers):
                with self.subTest(compiler=compiler):
                    missing_path = f"/retry/404/background-{index}"
                    url = self.url + missing_path
                    with open(path, "w", encoding="utf-8") as f:
                        f.write('use "request.eng".\n'
                                f'set failing to the page at "{url}", in the background.\n'
                                'try to say the result of failing, and if that fails, say the error kind.\n'
                                'try to say the result of failing, and if that fails, say the error.\n'
                                f'set succeeding to the page at "{self.url}/slow/ready", in the background.\n'
                                'say the result of succeeding.\n')
                    binary = os.path.join(folder, "run")
                    options = dict(cwd=folder, env=dict(os.environ, PLAIN_WORKERS="1",
                                   PLAIN_QUEUE_LIMIT="0"), capture_output=True, text=True)
                    subprocess.run([*compiler, "build", path, "-o", binary], check=True, timeout=60, **options)
                    result = subprocess.run([binary], timeout=10, **options)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (0, f"network\nThe request to {url} failed with status 404.\nready\n", ""))
                    with self.server.retry_lock:
                        self.assertEqual(self.server.retry_counts.get(missing_path), 1)

    def test_background_http_503_and_timeout_repeat_join(self):
        compilers = ([sys.executable, os.path.join(ROOT, "engc.py")], [PLAIN_RS])
        env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
        env.update(PLAIN_NO_UPDATE_CHECK="1", PLAIN_WORKERS="1", PLAIN_QUEUE_LIMIT="0")
        with tempfile.TemporaryDirectory() as folder:
            source = os.path.join(folder, "fetch-errors.eng")
            binary = os.path.join(folder, "fetch-errors")
            for index, compiler in enumerate(compilers):
                with self.subTest(compiler=compiler):
                    status_path = f"/retry/503/background-parity-{index}"
                    deadline_path = f"/background-deadline/{index}"
                    unavailable, deadline = (self.url + p for p in (status_path, deadline_path))
                    with open(source, "w", encoding="utf-8") as f:
                        f.write("to find the ordinary page at an address\n"
                                "  fetch the address into page.\n"
                                "  give back page.\nthat's all.\n"
                                "to find the deadline page at an address\n"
                                "  fetch the address into page, waiting at most 1 second.\n"
                                "  give back page.\nthat's all.\n"
                                f'set unavailable to the ordinary page at "{unavailable}", in the background.\n'
                                f'set late to the deadline page at "{deadline}", in the background.\n'
                                + "".join(
                                    f"try the following.\n  say the result of {job}.\n"
                                    "on error\n  say the error kind.\n  say the error.\nthat's all.\n"
                                    for job in ("unavailable", "unavailable", "late", "late")))
                    options = dict(cwd=folder, env=env, capture_output=True, text=True)
                    subprocess.run([*compiler, "build", source, "-o", binary],
                                   check=True, timeout=60, **options)
                    result = subprocess.run([binary], timeout=8, **options)
                    expected = (f"network\nThe request to {unavailable} failed with status 503.\n" * 2
                                + f"network\nI couldn't reach {deadline}.\n" * 2)
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, ""))
                    with self.server.retry_lock:
                        self.assertEqual([self.server.retry_counts.get(p) for p in (status_path, deadline_path)],
                                         [1, 1])

    def test_request_timeout(self):
        source = os.path.join(BUILD, "deadline.eng")
        with open(source, "w") as f:
            f.write(f'try to fetch "{self.url}/wait" into data, waiting at most 1 second, '
                    'and if that fails, say the error kind.\n')
        py = [sys.executable, os.path.join(ROOT, "engc.py")]
        commands = [[*py, "run", source]]
        for i, compiler in enumerate((py, [PLAIN_RS])):
            exe = os.path.join(BUILD, f"deadline-{i}")
            subprocess.run([*compiler, "build", source, "-o", exe], check=True, capture_output=True)
            commands.append([exe])
        try:
            for cmd in commands:
                with self.subTest(command=cmd):
                    done = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
                    self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "network\n", ""))
        finally:
            self.server.release.set()

    def test_settings_and_headers_in_every_mode(self):
        program = os.path.join(BUILD, "settings.eng")
        with open(program, "w") as f:
            f.write('say "started".\n'
                    'if the setting "PLAIN_TEST_TOKEN" is the setting "PLAIN_TEST_OTHER", say "match".\n'
                    f'fetch "{self.url}/setting-header" into page, '
                    'with the header "Authorization" set to the setting "PLAIN_TEST_TOKEN".\n'
                    'say page.\n'
                    f'send "hello" to "{self.url}/setting-header" and remember the reply as page, '
                    'with the header "Authorization" set to the setting "PLAIN_TEST_TOKEN".\n'
                    'say page.\n'
                    f'try to fetch "{self.url}/setting-redirect" into page, '
                    'with the header "Authorization" set to the setting "PLAIN_TEST_TOKEN", '
                    'and if that fails, say the error.\n')
        py = [sys.executable, os.path.join(ROOT, "engc.py")]
        commands = [[*py, "run", program]]
        for i, compiler in enumerate((py, [PLAIN_RS])):
            exe = os.path.join(BUILD, f"settings-{i}")
            subprocess.run([*compiler, "build", program, "-o", exe], check=True, capture_output=True)
            commands.append([exe])
        for command in ("ir", "explain", "check"):
            ref = subprocess.check_output([*py, command, program])
            self.assertEqual(subprocess.check_output([PLAIN_RS, command, program]), ref, command)
            if command == "explain":
                self.assertIn(b"Settings required: PLAIN_TEST_OTHER, PLAIN_TEST_TOKEN.", ref)
        unset = {k: v for k, v in os.environ.items() if k not in ("PLAIN_TEST_TOKEN", "PLAIN_TEST_OTHER")}
        expected = "started\nmatch\naccepted\naccepted\nThe request with a custom header failed with status 302.\n"
        for cmd in commands:
            missing = subprocess.run(cmd, env=unset, capture_output=True, text=True, timeout=5)
            self.assertEqual((missing.returncode, missing.stdout, missing.stderr),
                             (1, "", "settings.eng:\nMissing settings: PLAIN_TEST_OTHER, PLAIN_TEST_TOKEN.\n"))
            good = dict(unset, PLAIN_TEST_OTHER="test credential", PLAIN_TEST_TOKEN="test credential")
            done = subprocess.run(cmd, env=good, capture_output=True, text=True, timeout=5)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, expected, ""))
            unsafe = dict(good, PLAIN_TEST_TOKEN="line one\nline two")
            rejected = subprocess.run(cmd, env=unsafe, capture_output=True, text=True, timeout=5)
            self.assertEqual(rejected.returncode, 1)
            self.assertIn("A request header value must use printable ASCII.", rejected.stderr)
            self.assertNotIn("line one", rejected.stdout + rejected.stderr)


TEXT_GROWTH = """set first to "x".
add "y" to first.
set b to first.
add "z" to first.
say first and then b.
set items to an empty list.
set s to "".
for every n from 1 to 3
  add n as text to s.
  add s to items.
that's all.
say items.
to mention some words, say the words.
add "!" to s.
mention s.
add "?" to s.
mention s.
add s to s.
say s.
set t to a new list.
set w to "q".
for every n from 1 to 3
  add "w" to w.
  add w to t.
  set item 1 of t to w.
that's all.
say t.
set total to "".
to grow by some piece
  add the piece to total.
that's all.
grow by "a".
set saved to total.
grow by "b".
say total and then saved.
if w is "qwww", say "same".
say the length of w.
"""


class Speed(unittest.TestCase):
    """Rules the faster native code must keep."""

    def test_text_grows_in_place_without_changing_copies(self):
        expected = "xyz xy\n1, 12 and 123\n123!\n123!?\n123!?123!?\nqwww, qww and qwww\nab a\nsame\n4\n"
        self.assertEqual(run_text(TEXT_GROWTH), expected)
        self.assertEqual(native(TEXT_GROWTH)[0], expected)

    def test_counting_direction(self):
        text = ("set n to 3.\nfor every i from n plus 1 to n, say i.\nfor every i from 3 to 1, say i.\n"
                "for every i from n down to 2, say i.\nset xs to 1, 2 and 3.\n"
                "for every i from 1 to 3\n  for every j from i plus 1 to 3, say item i of xs and then item j of xs.\n"
                "that's all.\n")
        expected = "3\n2\n1\n3\n2\n1 2\n1 3\n2 3\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_joined_values_in_brackets_and_add(self):
        text = 'set v to an empty list.\nadd ("w" and then 5) to v.\nadd "q" and then 6 to v.\nsay v.\n'
        self.assertEqual(run_text(text), "w 5 and q 6\n")

    def test_item_out_of_range_in_native_code(self):
        a, b = interpreted("set xs to 1 and 2.\nset item 3 of xs to 1.\n"), native("set xs to 1 and 2.\nset item 3 of xs to 1.\n")
        self.assertEqual(a, b)
        self.assertEqual(a[1], "prog.eng, line 2:\nThere is no item 3: the list has 2 items.\n")


def frame(msg):
    import json
    body = json.dumps(msg).encode()
    return f"Content-Length: {len(body)}\r\n\r\n".encode() + body


class Tools(unittest.TestCase):
    """explain, check --json, the MCP server, the language server and the guide for AI agents."""

    def test_guide_examples(self):
        import re
        with open(os.path.join(ROOT, "AGENTS.md"), encoding="utf-8") as f:
            blocks = re.findall(r"```plain\n(.*?)```", f.read(), re.S)
        self.assertGreater(len(blocks), 10)
        for k, text in enumerate(blocks):
            with self.subTest(block=k, text=text[:60]):
                engc.compile_source(text)
                if "when someone" not in text and not re.search(r'(?m)^\s*on (the )?"[^"]*" screen', text):
                    out, err, code = interpreted(text, cwd=BUILD, file=f"guide{k}.eng")
                    self.assertEqual((err, code), ("", 0))

    def test_explain_shows_grouping(self):
        path = os.path.join(BUILD, "explain.eng")
        with open(path, "w") as f:
            f.write("set price to 1999 euros.\nsay price * 3 and then (price * 0.15) rounded.\n"
                    "for every n in (1, 2 and 3)\n  if n is 2, say n.\nthat's all.\n")
        p = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "explain", path], capture_output=True,
                           text=True)
        self.assertEqual(p.stdout, "   1 | set price to 1999 euros.\n"
                                   "   2 | say (price times 3) and then ((price times 0.15) rounded).\n"
                                   "   3 | for every n in 1, 2, 3:\n   4 |   if n is 2:\n   4 |     say n.\n")

    def test_fmt_restores_the_layout(self):
        """Every example loses its indentation and gets trailing spaces; fmt gives the original back."""
        import re
        for program in sorted(glob.glob(os.path.join(EX, "**", "*.expected"), recursive=True)):
            program = program[:-len(".expected")] + ".eng"
            with open(program, encoding="utf-8") as f:
                original = f.read()
            folder = tempfile.mkdtemp(dir=BUILD)
            for other in glob.glob(os.path.join(os.path.dirname(program), "*")):
                if os.path.isfile(other):
                    shutil.copy(other, folder)
            path = os.path.join(folder, os.path.basename(program))
            with open(path, "w", encoding="utf-8") as f:
                f.write(re.sub(r"(?m)^[ \t]+", "", original).replace("\n", "  \n") + "\n\n\n")
            with self.subTest(program=os.path.relpath(program, EX)):
                for tool in ([sys.executable, os.path.join(ROOT, "engc.py")],
                             [PLAIN_RS] if os.path.exists(PLAIN_RS) else []):
                    if not tool:
                        continue
                    shutil.copy(path, path + ".work")
                    p = subprocess.run([*tool, "fmt", path], capture_output=True, text=True, cwd=folder)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    with open(path, encoding="utf-8") as f:
                        self.assertEqual(f.read(), original)
                    shutil.copy(path + ".work", path)

    def test_debugger(self):
        path = os.path.join(BUILD, "dbg.eng")
        with open(path, "w") as f:
            f.write("to find the factorial of a number\n  if the number is at most 1, give back 1.\n"
                    "  give back the number times the factorial of (the number minus 1).\nthat's all.\n"
                    "set total to 0.\nfor every n from 1 to 3\n  add n to total.\nthat's all.\n"
                    "say the factorial of 4.\nsay total.\nset names to \"Ana\" and \"Bob\".\nsay item 5 of names.\n")
        commands = "break 9\ncontinue\nshow total\nstep\nstep\nwhere\nshow number\ncontinue\nshow names\nquit\n"
        p = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "debug", path], input=commands,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.stdout, "24\n6\n")
        talk = p.stderr.replace("(plain) ", "")
        for part in ("line 5: set total to 0.", "I will stop at line 9.", "line 9: say the factorial of 4.",
                     "total: 6", "line 2: if the number is at most 1, give back 1.",
                     '  in "find the factorial of a number", called on line 9', "number: 4",
                     "dbg.eng, line 12:\nThere is no item 5: the list has 2 items.", "names: Ana and Bob"):
            self.assertIn(part, talk)
        self.assertEqual(p.returncode, 1)
        if os.path.exists(PLAIN_RS):
            compiled = subprocess.run([PLAIN_RS, "debug", path], input=commands, capture_output=True, text=True, timeout=60)
            self.assertEqual((compiled.stdout, compiled.stderr, compiled.returncode), (p.stdout, p.stderr, p.returncode))

    def test_debugger_next_imported_calls_and_caught_errors(self):
        if not os.path.exists(PLAIN_RS):
            self.skipTest("needs the Rust compiler")
        with tempfile.TemporaryDirectory(dir=BUILD) as folder:
            with open(os.path.join(folder, "work.eng"), "w") as f:
                f.write('to measure a number\n  set label to "count".\n'
                        '  say label and then the number.\nthat\'s all.\n'
                        'to reject the reading\n  fail with "broken".\nthat\'s all.\n')
            path = os.path.join(folder, "main.eng")
            with open(path, "w") as f:
                f.write('use "work.eng".\nset amount to 4.\nmeasure amount.\n'
                        'try the following\n  reject the reading.\n'
                        'if something goes wrong\n  say the error.\nthat\'s all.\n'
                        'say the arguments.\n')
            reference = [sys.executable, os.path.join(ROOT, "engc.py"), "debug", path, "sample"]
            built = [PLAIN_RS, "debug", path, "sample"]
            cases = [
                ("help\nnames\nstep\nexplain\nnext\nwhere\nbreak 7\ncontinue\nshow amount\nwhere\n"
                 "delete 7\ncontinue\n", "count 4\nbroken\nsample\n",
                 ["line 3: measure amount.", "line 4: try the following", "I will not stop at line 7."]),
                ("next\nstep\nwhere\nnames\nnext\nshow label\ncontinue\n", "count 4\nbroken\nsample\n",
                 ["work.eng, line 2: ", 'in "measure a number", called on line 3', "label: count"]),
                ("step\nquit\n", "", ["The program has finished."]),
            ]
            for commands, expected, parts in cases:
                with self.subTest(commands=commands):
                    options = dict(input=commands, cwd=folder, capture_output=True, text=True, timeout=60)
                    a = subprocess.run(reference, **options)
                    b = subprocess.run(built, **options)
                    self.assertEqual((a.stdout, a.returncode), (expected, 0), a.stderr)
                    self.assertEqual((b.stdout, b.stderr, b.returncode), (a.stdout, a.stderr, a.returncode))
                    for part in parts:
                        self.assertIn(part, b.stderr)

    def test_missing_assignment_value(self):
        for text, position in (("set score to", 13), ("set totalcost TO", 17)):
            with self.assertRaises(EngError) as caught:
                engc.compile_source(text)
            error = caught.exception
            report = json.loads(engc.check_report("score.eng", error))
            self.assertEqual(report["line"], 1)
            self.assertIn(f'Expected a value after "to" (character {position} of this sentence)', report["message"])
            self.assertIn(report["message"], error.report("score.eng"))

    def test_check_json(self):
        import json
        path = os.path.join(BUILD, "checkme.eng")
        for text, expected in (("say 1.\n", {"ok": True, "file": "checkme.eng"}),
                               ("say 1 plus 2 times 3.\n", {"ok": False, "file": "checkme.eng", "line": 1,
                                                            "ambiguous": True})):
            with open(path, "w") as f:
                f.write(text)
            p = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "check", path, "--json"],
                               capture_output=True, text=True)
            got = json.loads(p.stdout)
            got.pop("message", None)
            self.assertEqual(got, expected)
            self.assertEqual(p.returncode, 0 if expected["ok"] else 1)

    def test_mcp_session(self):
        import json
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "plain_check", "arguments": {"source": "say 1 plus 2 times 3.\n"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "plain_run", "arguments": {"source": "ask \"name?\" and remember the answer as "
                                                                         "name.\nsay \"hi\" and then name.\n",
                                                               "input": "Ana\n"}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                 "params": {"name": "plain_run", "arguments": {"source": "while 1 is 1, say 1.\n", "seconds": 1}}}]
        msgs.append({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                     "params": {"name": "plain_explain", "arguments": {"source": "set x to 2.\nsay x times 3.\n"}}})
        msgs.append({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                     "params": {"name": "plain_run", "arguments": {"source": "say the arguments.\nfail with \"no\".\n",
                                                                   "arguments": ["a", "b"]}}})
        msgs.append({"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "plain_guide"}})
        servers = [[sys.executable, os.path.join(ROOT, "engc.py"), "mcp"]] + ([[PLAIN_RS, "mcp"]]
                                                                           if os.path.exists(PLAIN_RS) else [])
        answers = []
        for command in servers:
            p = subprocess.run(command, input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True,
                               text=True, timeout=120)
            answers.append({r["id"]: r["result"] for r in map(json.loads, p.stdout.splitlines())})
        for replies in answers[1:]:      # plain mcp answers as engc.py mcp does
            self.assertEqual(replies, answers[0])
        replies = answers[0]
        self.assertEqual(sorted(replies), [1, 2, 3, 4, 5, 6, 7, 8])
        self.assertEqual(replies[1]["serverInfo"]["name"], "plain")
        self.assertEqual([t["name"] for t in replies[2]["tools"]],
                         ["plain_check", "plain_explain", "plain_run", "plain_guide"])
        self.assertTrue(replies[3]["isError"])
        self.assertIn("2) say (1 plus 2) times 3", replies[3]["content"][0]["text"])
        self.assertIn("name? hi Ana", replies[4]["content"][0]["text"])
        self.assertIn("stopped after 1 seconds", replies[5]["content"][0]["text"])

    def lsp_replies(self, msgs):
        servers = [[sys.executable, os.path.join(ROOT, "engc.py"), "lsp"]] + ([[PLAIN_RS, "lsp"]]
                                                                           if os.path.exists(PLAIN_RS) else [])
        answers = []
        for command in servers:
            p = subprocess.run(command, input=b"".join(frame(m) for m in msgs), capture_output=True, timeout=120)
            out, got = p.stdout, []
            while out:
                head, _, rest = out.partition(b"\r\n\r\n")
                n = int(head.split(b":")[1])
                got.append(json.loads(rest[:n]))
                out = rest[n:]
            answers.append(got)
        for other in answers[1:]:        # plain lsp answers as engc.py lsp does
            self.assertEqual(other, answers[0])
        return answers[0]

    def test_verified_field_quickfix(self):
        uri = "file://" + os.path.join(BUILD, "field.eng")
        prefix = 'a parcel has a weight (number).\nset box to a new parcel with weight 7.\n'
        row = 'say "\U0001f600". say the wieght of box.'
        requests = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}]
        cases = [(row, 2, 19, "quickfix", True),
                 (row, 0, 19, "quickfix", False),
                 (row, None, 19, "quickfix", False),
                 (row, 3, 3, "quickfix", False),
                 (row, 4, 19, "refactor", False),
                 ('say "wieght". say the wieght of box.', 5, 24, "quickfix", False),
                 (row + ' say (1 plus 2.', 6, 19, "quickfix", False)]
        for i, (text, version, col, kind, _) in enumerate(cases, 1):
            doc = {"uri": uri, "text": prefix + text}
            if version is not None:
                doc["version"] = version
            point = {"line": 2, "character": col}
            requests.extend([
                {"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": doc}},
                {"jsonrpc": "2.0", "id": i, "method": "textDocument/codeAction", "params": {
                    "textDocument": {"uri": uri}, "range": {"start": point, "end": point},
                    "context": {"diagnostics": [], "only": [kind]}}},
                {"jsonrpc": "2.0", "method": "textDocument/didClose", "params": {"textDocument": {"uri": uri}}},
            ])
        requests.append({"jsonrpc": "2.0", "method": "exit"})
        reports = {r["id"]: r["result"] for r in self.lsp_replies(requests) if "id" in r}
        for i, (_, version, _, _, offered) in enumerate(cases, 1):
            if not offered:
                self.assertEqual(reports[i], [])
                continue
            action, = reports[i]
            self.assertEqual(action["title"], 'Replace field "wieght" with "weight"')
            change, = action["edit"]["documentChanges"]
            self.assertEqual(change["textDocument"], {"uri": uri, "version": version})
            self.assertEqual(change["edits"], [{"newText": "weight", "range": {
                "start": {"line": 2, "character": 18}, "end": {"line": 2, "character": 24}}}])

    def test_verified_word_quickfix(self):
        uri = "file://" + os.path.join(BUILD, "word.eng")
        cases = [('prnit "Hi".', 0), ('say "😀". prnit "prnit".', 10),
                 ('prnit 1 plus 2 times 3.', None), ('say "prnit".', None),
                 ('prnit "Hi". prnit "Bye".', None)]
        msgs = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}]
        for k, (text, _) in enumerate(cases, 1):
            msgs += [{"jsonrpc": "2.0", "method": "textDocument/didOpen",
                      "params": {"textDocument": {"uri": uri, "text": text}}},
                     {"jsonrpc": "2.0", "id": k, "method": "textDocument/codeAction",
                      "params": {"textDocument": {"uri": uri}, "context": {"diagnostics": []},
                                 "range": {"start": {"line": 0, "character": 0},
                                           "end": {"line": 0, "character": len(text.encode("utf-16-le")) // 2}}}},
                     {"jsonrpc": "2.0", "method": "textDocument/didClose", "params": {"textDocument": {"uri": uri}}}]
        msgs.append({"jsonrpc": "2.0", "method": "exit"})
        replies = {m["id"]: m["result"] for m in self.lsp_replies(msgs) if "id" in m}
        self.assertTrue(replies[0]["capabilities"]["codeActionProvider"])
        for k, (text, start) in enumerate(cases, 1):
            if start is None:
                self.assertEqual(replies[k], [])
                continue
            action, = replies[k]
            self.assertEqual(action["kind"], "quickfix")
            edit, = action["edit"]["changes"][uri]
            self.assertEqual(edit, {"newText": "print", "range": {"start": {"line": 0, "character": start},
                                                                "end": {"line": 0, "character": start + 5}}})
            raw = text.encode("utf-16-le")
            fixed = (raw[:2 * start] + edit["newText"].encode("utf-16-le") + raw[2 * (start + 5):]).decode("utf-16-le")
            self.assertEqual(fixed, text.replace("prnit", "print", 1))
            engc.compile_source(fixed)

    def test_language_server(self):
        import json
        uri = "file://" + os.path.join(BUILD, "lsp.eng")
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "method": "textDocument/didOpen",
                 "params": {"textDocument": {"uri": uri, "text": "set x to 5.\nsay x plus 1 times 2.\n"}}},
                {"jsonrpc": "2.0", "method": "textDocument/didChange",
                 "params": {"textDocument": {"uri": uri}, "contentChanges": [{"text": "set x to 5.\nsay x plus (1 times 2).\n"}]}},
                {"jsonrpc": "2.0", "id": 2, "method": "textDocument/hover",
                 "params": {"textDocument": {"uri": uri}, "position": {"line": 1, "character": 0}}},
                {"jsonrpc": "2.0", "id": 4, "method": "textDocument/completion",
                 "params": {"textDocument": {"uri": uri}, "position": {"line": 1, "character": 0}}},
                {"jsonrpc": "2.0", "id": 3, "method": "shutdown"}, {"jsonrpc": "2.0", "method": "exit"}]
        got = self.lsp_replies(msgs)
        diags = [m["params"]["diagnostics"] for m in got if m.get("method") == "textDocument/publishDiagnostics"]
        self.assertEqual(len(diags), 2)
        self.assertEqual(diags[0][0]["range"]["start"]["line"], 1)
        self.assertIn("2 different things", diags[0][0]["message"])
        self.assertEqual(diags[1], [])
        hover = next(m for m in got if m.get("id") == 2)["result"]["contents"]["value"]
        self.assertIn("say x plus (1 times 2).", hover)
        items = next(m for m in got if m.get("id") == 4)["result"]["items"]
        self.assertEqual(items[0], {"label": "x", "kind": 6, "detail": "a name"})
        self.assertIn("for every", [i["label"] for i in items])

    def test_editor_grammar_is_made_from_the_vocabulary(self):
        import json
        import re
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import make_grammar
        path = os.path.join(ROOT, "editors", "vscode", "syntaxes", "plain.tmLanguage.json")
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), make_grammar.text(), "run python3 tools/make_grammar.py")
        for p in json.loads(make_grammar.text())["patterns"]:
            for k in ("match", "begin", "end"):
                if k in p:
                    re.compile(p[k])


class Packages(unittest.TestCase):
    """use "https://...": plain get downloads and locks, compiling checks the lock, both compilers agree."""

    def test_get_lock_and_check(self):
        import http.server
        import json
        import threading
        site = tempfile.mkdtemp(dir=BUILD)
        os.makedirs(os.path.join(site, "lib"))
        with open(os.path.join(site, "lib", "geometry.eng"), "w") as f:
            f.write('use "units.eng".\nto find the area of a width by a height, give back the width times the height.\n')
        with open(os.path.join(site, "lib", "units.eng"), "w") as f:
            f.write("to find a length in centimetres, give back the length times 100.\n")
        handler = lambda *a: http.server.SimpleHTTPRequestHandler(*a, directory=site)
        http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/lib/geometry.eng"
            tools = [[sys.executable, os.path.join(ROOT, "engc.py")]] + ([[PLAIN_RS]] if os.path.exists(PLAIN_RS) else [])
            locks = []
            for tool in tools:
                app = tempfile.mkdtemp(dir=BUILD)
                main = os.path.join(app, "main.eng")
                with open(main, "w") as f:
                    f.write(f'use "{url}".\nsay the area of 3 by 4.\nsay 2 in centimetres.\n')
                run = lambda: subprocess.run([*tool, "run", main], capture_output=True, text=True, cwd=app)
                p = run()
                self.assertEqual(p.returncode, 1)
                self.assertIn("is not downloaded yet. Run: plain get main.eng", p.stderr)
                p = subprocess.run([*tool, "get", main], capture_output=True, text=True, cwd=app)
                self.assertEqual(p.stdout, "got 2 packages; wrote plain.lock\n", p.stderr)
                with open(os.path.join(app, "plain.lock")) as f:
                    locks.append(f.read())
                self.assertEqual(run().stdout, "12\n200\n")
                with open(os.path.join(app, "plain-packages", f"127.0.0.1_{server.server_address[1]}", "lib",
                                       "units.eng"), "a") as f:
                    f.write("say 1.\n")
                self.assertIn("is not the one recorded in plain.lock", run().stderr)
            self.assertEqual(len(set(locks)), 1)
            packages = json.loads(locks[0])["packages"]
            self.assertEqual(sorted(packages), [url[:-len("geometry.eng")] + "geometry.eng",
                                                url[:-len("geometry.eng")] + "units.eng"])
        finally:
            server.shutdown()

    def test_registry_search_versions_and_lock(self):
        import hashlib
        import http.server
        import json
        import threading
        site = tempfile.mkdtemp(dir=BUILD)
        files = {"geometry/1.0.0/geometry.eng": "to find the area of a width by a height, give back the width times the height.\n",
                 "geometry/1.2.0/geometry.eng": 'use "units.eng".\nto find the area of a width by a height, give back '
                                                "the width times the height.\n",
                 "geometry/1.2.0/units.eng": "to find a length in centimetres, give back the length times 100.\n"}
        for name, text in files.items():
            os.makedirs(os.path.join(site, os.path.dirname(name)), exist_ok=True)
            with open(os.path.join(site, name), "w") as f:
                f.write(text)
        handler = lambda *a: http.server.SimpleHTTPRequestHandler(*a, directory=site)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        digest = lambda n: hashlib.sha256(files[n].encode()).hexdigest()
        index = {"packages": {"geometry": {"description": "Areas and lengths.", "versions": {
            v: {"url": f"{base}/geometry/{v}/geometry.eng", "sha256": digest(f"geometry/{v}/geometry.eng")}
            for v in ("1.0.0", "1.2.0")}}}}
        with open(os.path.join(site, "index.json"), "w") as f:
            json.dump(index, f)
        env = dict(os.environ, PLAIN_REGISTRY=f"{base}/index.json", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
        try:
            tools = [[sys.executable, os.path.join(ROOT, "engc.py")]] + ([[PLAIN_RS]] if os.path.exists(PLAIN_RS) else [])
            locks = []
            for tool in tools:
                run = lambda *a, cwd=None: subprocess.run([*tool, *a], capture_output=True, text=True, env=env, cwd=cwd)
                self.assertEqual(run("search", "area").stdout, "geometry 1.2.0: Areas and lengths.\n")
                self.assertEqual(run("search", "zebra").stdout, 'No packages match "zebra".\n')
                app = tempfile.mkdtemp(dir=BUILD)
                main = os.path.join(app, "main.eng")
                with open(main, "w") as f:
                    f.write('use the package "geometry" version "1.2".\nsay the area of 3 by 4.\nsay 2 in centimetres.\n')
                self.assertIn('"geometry" version "1.2" is not in plain.lock yet', run("run", main).stderr)
                self.assertEqual(run("get", main).stdout, "got 2 packages; wrote plain.lock\n")
                self.assertEqual(run("run", main).stdout, "12\n200\n")
                with open(os.path.join(app, "plain.lock")) as f:
                    locks.append(f.read())
                with open(main, "w") as f:
                    f.write('use the package "geometry" version "3".\n')
                self.assertIn('The registry has no version "3" of the package "geometry".', run("get", main).stderr)
            self.assertEqual(len(set(locks)), 1)
            self.assertEqual(json.loads(locks[0])["names"]["geometry"]["version"], "1.2.0")
        finally:
            server.shutdown()


class StarterPackages(unittest.TestCase):
    """The packages in registry/: the index is up to date, each works, and they come through the registry."""

    def test_index_is_up_to_date(self):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "registry.py"), "--check"], capture_output=True,
                           text=True)
        self.assertEqual(p.returncode, 0, p.stdout)

    def test_each_package_does_what_its_test_says(self):
        tests = os.path.join(ROOT, "registry", "tests")
        names = sorted(n[:-4] for n in os.listdir(tests) if n.endswith(".eng"))
        self.assertEqual(names, sorted(os.listdir(os.path.join(ROOT, "registry", "packages"))))
        for name in names:
            with self.subTest(package=name):
                path = os.path.join(tests, name + ".eng")
                with open(os.path.join(tests, name + ".expected"), encoding="utf-8") as f:
                    expected = f.read()
                with open(path, encoding="utf-8") as f:
                    screen = re.search(r'^on the "([^"]+)" screen', f.read(), re.MULTILINE)
                if screen:              # a package of parts: what the app's first screen shows
                    steps = [("GET", "/" + screen.group(1).lower(), {})]
                    shown = lambda command: re.search(r"<main>.*</main>", browse(command, steps, tests)[0][2],
                                                      re.S).group(0) + "\n"
                    self.assertEqual(shown([sys.executable, os.path.join(ROOT, "engc.py"), "run", path]), expected)
                    exe = os.path.join(BUILD, "package-" + name)
                    engc.build(engc.compile_file(path), exe)
                    self.assertEqual(shown([exe]), expected)
                    if os.path.exists(PLAIN_RS):
                        subprocess.run([PLAIN_RS, "build", path, "-o", exe + "-rs"], check=True, capture_output=True)
                        self.assertEqual(shown([exe + "-rs"]), expected)
                    continue
                p = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "run", path], capture_output=True,
                                   text=True, cwd=tests)
                self.assertEqual(p.stdout, expected, p.stderr)
                exe = os.path.join(BUILD, "package-" + name)
                engc.build(engc.compile_file(path), exe)
                self.assertEqual(subprocess.run([exe], capture_output=True, text=True).stdout, expected)
                if os.path.exists(PLAIN_RS):
                    p = subprocess.run([PLAIN_RS, "run", path], capture_output=True, text=True, cwd=tests)
                    self.assertEqual(p.stdout, expected, p.stderr)

    def test_through_the_registry(self):
        import http.server
        site = tempfile.mkdtemp(dir=BUILD)
        shutil.copytree(os.path.join(ROOT, "registry", "packages"), os.path.join(site, "packages"))
        handler = lambda *a: http.server.SimpleHTTPRequestHandler(*a, directory=site)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with open(os.path.join(ROOT, "registry", "index.json"), encoding="utf-8") as f:
            index = json.load(f)
        for name, package in index["packages"].items():
            for version, entry in package["versions"].items():
                entry["url"] = f"{base}/packages/{name}/{version}/{name}.eng"
        with open(os.path.join(site, "index.json"), "w", encoding="utf-8") as f:
            json.dump(index, f)
        env = dict(os.environ, PLAIN_REGISTRY=f"{base}/index.json", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
        collections_path = os.path.join(ROOT, "registry", "tests", "collections")
        with open(collections_path + ".eng", encoding="utf-8") as f:
            collections = f.read().split("\n", 1)[1]
        with open(collections_path + ".expected", encoding="utf-8") as f:
            expected_collections = f.read()
        collection_locks = []
        try:
            for tool in [[sys.executable, os.path.join(ROOT, "engc.py")]] + ([[PLAIN_RS]] if os.path.exists(PLAIN_RS) else []):
                run = lambda *a, cwd=None: subprocess.run([*tool, *a], capture_output=True, text=True, env=env, cwd=cwd)
                app = tempfile.mkdtemp(dir=BUILD)
                main = os.path.join(app, "collections.eng")
                with open(main, "w", encoding="utf-8") as f:
                    f.write('use the package "collections" version "1".\n' + collections)
                result = run("get", main)
                self.assertEqual(result.returncode, 0, result.stderr)
                with open(os.path.join(app, "plain.lock"), encoding="utf-8") as f:
                    lock = f.read()
                self.assertEqual(json.loads(lock)["names"]["collections"]["version"], "1.0.0")
                collection_locks.append(lock)
                result = run("run", main)
                self.assertEqual(result.stdout, expected_collections, result.stderr)
                found = run("search", "median").stdout
                self.assertTrue(found.startswith("stats 1.1.0: median"), found)
                for wanted, selected, stats in [
                    ("1.0.0", "1.0.0", 'say the median of (3, 1 and 2).\n'),
                    ("1", "1.1.0", 'say the median of (3, 1 and 2).\n'
                                     'say the sample variance of (3, 1 and 2).\n'),
                ]:
                    with self.subTest(tool=tool, wanted=wanted):
                        app = tempfile.mkdtemp(dir=BUILD)
                        main = os.path.join(app, "main.eng")
                        with open(main, "w") as f:
                            f.write(f'use the package "stats" version "{wanted}".\n'
                                    'use the package "validate".\n' + stats +
                                    'if "sample@example.invalid" is an email, say "an email".\n')
                        self.assertEqual(run("get", main).stdout, "got 2 packages; wrote plain.lock\n")
                        with open(os.path.join(app, "plain.lock"), encoding="utf-8") as f:
                            locked = json.load(f)
                        self.assertEqual(locked["names"]["stats"]["version"], selected)
                        expected = "2.0\n" + ("1.0\n" if wanted == "1" else "") + "an email\n"
                        self.assertEqual(run("run", main).stdout, expected)
            self.assertEqual(len(set(collection_locks)), 1)
        finally:
            server.shutdown()


class InTheBackground(unittest.TestCase):
    def test_uncaught_error_comes_out_where_the_program_waits(self):
        text = ("set numbers to 1 and 2.\nset job to item 5 of numbers, in the background.\nsay \"waiting\".\n"
                "say the result of job.\n")
        expected = ("waiting\n", "prog.eng, line 2:\nThere is no item 5: the list has 2 items.\n", 1)
        self.assertEqual(interpreted(text), expected)
        self.assertEqual(native(text), expected)

    def test_waiting_twice_and_nothing_to_wait_for(self):
        text = ("a task has a job (a number).\nset j to 6 times 7, in the background.\nwait for j.\n"
                "say the result of j and then the result of j.\n")
        self.assertEqual(run_text(text), "42 42\n")
        self.assertEqual(native(text)[0], "42 42\n")


class ExactNumbers(unittest.TestCase):
    def test_json_number_notation(self):
        text = ('say 500 yen as json.\n'
                'say -500 yen as json.\n'
                'say -0.0 as json.\n'
                'say 0.0001 as json.\n'
                'say 0.00001 as json.\n'
                'say 1000000000000000.0 as json.\n'
                'say 10000000000000000.0 as json.\n'
                'say 12345678901234568.0 as json.\n'
                'say (1500 euros / 2) rounded as json.\n'
                'say (1 exactly / 40) as json.\n')
        expected = ("500.0\n-500.0\n-0.0\n0.0001\n1e-05\n1000000000000000.0\n"
                    "1e+16\n1.2345678901234568e+16\n750.0\n0.025\n")
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text), (expected, "", 0))

    def test_long_terminating_decimals(self):
        text = src("exact-rendering.eng")
        expected = src("exact-rendering.expected")
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text), (expected, "", 0))

    def test_exact_arithmetic_text_and_json(self):
        text = ("say 0.1 exactly + 0.2 exactly and then 1 exactly / 3 and then (2 exactly / 3) with 3 decimals.\n"
                "set discount to 1999 * 0.1 exactly.\nsay discount and then discount rounded and then discount rounded down.\n"
                "set parts to 0.7 exactly, 0.1 exactly and 0.2 exactly.\nsort parts.\n"
                "say parts and then the sum of parts and then the average of parts.\n"
                "an item has a cost (exact number).\nset pen to a new item with cost (1.5 exactly).\n"
                "say pen as json and then (\"{\\\"cost\\\": 0.3}\" as an item).\n"
                "say (2 exactly / 3) to the power of -2 and then \" 2.50 \" exactly * 4.\n"
                "try to say \"abc\" exactly, and if that fails, say the error kind and then \":\" and then the error.\n"
                "try to say (10 exactly) to the power of 30, and if that fails, say the error.\n")
        expected = ("0.3 1/3 0.667\n199.9 200 199\n0.1, 0.2 and 0.7 1 1/3\n{\"cost\": 1.5} item (cost: 0.3)\n"
                    "2.25 10\nnumber: \"abc\" is not a number.\nThis exact number is too large.\n")
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)


class Patterns(unittest.TestCase):
    CASES = [("a|ab", "abab"), ("(?:ab)+?", "ababab"), ("a*", "baaac"), ("^a", "aa"), ("a$", "aa"), ("[^\\d ]+", "x1 yz2"),
             ("\\w+@\\w+", "me@here, you@there"), ("[a-]+", "a-b--a"), ("é+", "ééaé"), ("x{2,3}", "xxxxxxx"),
             ("(a|b)*c", "ababcabc"), ("\\s", "a b\tc"), ("", "ab"), (".", "a\nb"), ("[]a]+", "]a]b")]

    def test_interpreter_and_native_agree(self):
        q = lambda s: '"' + s.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t") + '"'
        text = "".join(f"set p to {q(p)}.\nset t to {q(t)}.\n"
                       "say (every match of the pattern p in t) joined with \"/\".\n"
                       "say t with every match of the pattern p replaced by \"_\".\n"
                       "if t matches the pattern p, say \"whole\".\n"
                       "if t contains a match for the pattern p, say \"part\".\n" for p, t in self.CASES)
        out = run_text(text)
        self.assertEqual(native(text)[0], out)
        self.assertEqual(out.split("\n")[:3], ["a/a", "_b_b", "part"])

    def test_bad_patterns(self):
        for p, why in [("(a", "a ( is not closed"), ("a)", "a ) has no ("), ("[b-a]", "a range in [ ] is the wrong way round"),
                       ("a**", "*, +, ? or { } has nothing to repeat"), ("(?=a)", "(? is only allowed as (?:"),
                       ("a{1001}", "a count is too large"), ("\\q", "it has an escape it does not know")]:
            text = f'set p to "{p.replace(chr(92), chr(92) * 2)}".\ntry to say every match of the pattern p in "a", and if that fails, say the error.\n'
            expected = f'The pattern "{p}" is not understood: {why}.\n'
            self.assertEqual(run_text(text), expected)
            self.assertEqual(native(text)[0], expected)

    def test_kept_pattern_outlives_collection(self):
        """The compiled pattern kept for the next use stays alive while the collector frees what was made meanwhile."""
        text = ('set kept to an empty list.\nfor every n from 1 to 3\n'
                '  if "SHD-12" matches the pattern "SHD-[0-9]{2}", say "yes".\n'
                '  for every k from 1 to 300000, add "x" and then k to kept.\n'
                '  set kept to an empty list.\nthat\'s all.\n')
        self.assertEqual(native(text)[0], "yes\nyes\nyes\n")


class Dates(unittest.TestCase):
    def test_time_zones_agree_with_zoneinfo(self):
        import random, zoneinfo, datetime
        from plainc import values
        rnd = random.Random(5)
        for name in sorted(zoneinfo.available_timezones())[::7]:
            zone, zi = values._load_zone(name), zoneinfo.ZoneInfo(name)
            for _ in range(40):
                t = rnd.randint(-2000000000, 4500000000)
                want = datetime.datetime.fromtimestamp(t, datetime.timezone.utc).astimezone(zi).utcoffset()
                self.assertEqual(values._zone_offset(zone, t), want.total_seconds(), (name, t))

    def test_interpreter_and_native_agree(self):
        lines = []
        for when in ["2024-02-29", "2026-03-29T01:30:00Z", "1970-01-01T00:00:00-03:30", "0001-01-01", "9999-12-31T23:59:59"]:
            for unit in ["seconds", "hours", "days", "months", "years"]:
                lines.append(f'set start to "{when}".\ntry to say 1 {unit} after start and then 25 {unit} before start, '
                             'and if that fails, say the error.\n')
            lines.append('say the months between start and "2026-12-01" and then the days between "2026-12-01" and start.\n'
                         if "T" not in when else 'say start in the time zone "Australia/Lord_Howe" and then '
                         '(start in the time zone "-09:30") and then (start written in the format "Weekday Month").\n')
        text = "".join(lines)
        out = run_text(text)
        self.assertEqual(native(text)[0], out)
        self.assertIn("2025-02-28", out)
        self.assertIn("The date is outside the years 1 to 9999.", out)


class JsonByPath(unittest.TestCase):
    def test_keys_use_the_full_decoded_name(self):
        text = (
            'set doc to "{\\"unit\\\\u0000price\\": 5, \\"unit\\": 8, \\"u\\\\u006eit\\": 13}".\n'
            'say the number at the path "unit" in doc.\n'
            'set doc to "{\\"unit\\\\u0000price\\": 5}".\n'
            'say the shape at the path "unit" in doc.\n'
        )
        expected = "8\nmissing\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text), (expected, "", 0))

    def test_interpreter_and_native_agree(self):
        docs = ['{"a": {"b": [1, 2.5, "x", true, null]}, "a": 0}', '[{"k": "\\ud83d\\ude00 \\ud800"}]',
                '{"n": 9223372036854775807, "m": 9223372036854775808, "e": 1e2}', '{"a": tru}', '[' * 501 + ']' * 501]
        paths = ["", "a", "a.b", "a.b.2", "a.b.6", "1.k", "n", "m", "e", "a.b.0"]
        wants = ["text", "number", "decimal", "yes or no", "json", "items", "keys", "shape", "texts", "numbers", "decimals"]
        q = lambda s: '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
        text = "".join(f"set doc to {q(d)}.\nset place to {q(p)}.\n" + "".join(
            f"try to say the {w} at the path place in doc, and if that fails, say the error.\n" for w in wants)
            for d in docs for p in paths)
        out = run_text(text)
        self.assertEqual(native(text)[0], out)
        for expected in ['1, 2.5, "x", true and null', "There is nothing at \"a.b.6\" in this JSON.", "\U0001F600 \uFFFD",
                         "9223372036854775807", "there is 9223372036854775808, which is not a whole number",
                         "The text is not valid JSON.", "The JSON is nested more than 500 deep."]:
            self.assertTrue(expected in out, expected)


class LiveUpdates(unittest.TestCase):
    """An app's open pages hear at /events when what every visitor shares changes."""

    APP = ('the app is called "Board".\nthe app keeps notes.\nadd "first" to the notes.\n'
           'on the "Board" screen\n  show a heading "Board".\n  for every note in the notes, say note.\n'
           '  show a text box "Note" as their note.\n  show a button "Add".\nthat\'s all.\n'
           'when someone taps "Add"\n  add their note to the notes.\nthat\'s all.\n')

    def stream(self, command):
        import http.client
        import http.cookiejar
        import urllib.parse
        import urllib.request
        env = dict(os.environ, PORT="0", NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        p = subprocess.Popen(command, env=env, stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=BUILD)
        try:
            port = int(p.stderr.readline().strip().rsplit(":", 1)[-1])
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            with opener.open(f"http://127.0.0.1:{port}/", timeout=10) as response:
                token = response.headers["X-Plain-CSRF"]
                seen = re.findall(r'data-live="(\d+)"', response.read().decode())
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", "/events")
            r = c.getresponse()
            seen.append(r.getheader("Content-Type"))

            def data():
                while True:
                    line = r.fp.readline().decode()
                    if line.startswith("data:"):
                        return line.strip()
            seen.append(data())
            form = urllib.parse.urlencode({"f-note": "second", "_back": "/board", "_csrf": token}).encode()
            page = opener.open(f"http://127.0.0.1:{port}/tap/add", data=form, timeout=10).read().decode()
            seen += re.findall(r'data-live="(\d+)"', page) + [data()]
            c.close()
            return seen
        finally:
            p.terminate()
            p.communicate(timeout=10)

    def test_events_in_every_mode(self):
        path = os.path.join(BUILD, "board.eng")
        with open(path, "w") as f:
            f.write(self.APP)
        expected = ["0", "text/event-stream", "data: 0", "1", "data: 1"]
        self.assertEqual(self.stream([sys.executable, os.path.join(ROOT, "engc.py"), "run", path]), expected)
        exe = os.path.join(BUILD, "board")
        engc.build(engc.compile_file(path), exe)
        self.assertEqual(self.stream([exe]), expected)
        if shutil.which("cargo") and os.path.exists(PLAIN_RS):
            subprocess.run([PLAIN_RS, "build", path, "-o", exe + "-rs"], check=True, capture_output=True)
            self.assertEqual(self.stream([exe + "-rs"]), expected)


class Schedules(unittest.TestCase):
    """every 5 minutes, …: work a site does on a schedule."""

    def test_times_of_day_are_text(self):
        self.assertEqual(run_text('say 9:30 and then 23:59:01.\nset t to 07:05.\nif t starts with "07", say "yes".\n'),
                         "09:30 23:59:01\nyes\n")

    def test_first_run(self):
        from plainc.core import job_first_run
        monday_noon = 1796644800            # 2026-12-07T12:00:00Z, a Monday
        self.assertEqual(job_first_run((300, -1, -1), monday_noon), monday_noon + 300)
        self.assertEqual(job_first_run((86400, 3 * 3600, -1), monday_noon), monday_noon + 15 * 3600)
        self.assertEqual(job_first_run((86400, 13 * 3600, -1), monday_noon), monday_noon + 3600)
        self.assertEqual(job_first_run((604800, 9 * 3600, 0), monday_noon), monday_noon + 7 * 86400 - 3 * 3600)
        self.assertEqual(job_first_run((604800, 9 * 3600, 2), monday_noon), monday_noon + 2 * 86400 - 3 * 3600)

    def test_explain(self):
        text = ('set ticks to 0.\nevery 2 minutes, add 1 to ticks.\nat 3:00 every day, set ticks to 0.\n'
                'every sunday at 21:15:30\n  set ticks to 0.\nthat\'s all.\nwhen someone opens "/", reply ticks.\n')
        program = engc.compile_source(text)
        from plainc.explain import explain
        got = explain(program.prog, program.types, program.file)
        for line in ("every 2 minutes:", "every day at 03:00:", "every sunday at 21:15:30:"):
            self.assertIn(line, got)

    def test_work_on_a_schedule_in_every_mode(self):
        """A job every second, one at a time of day two seconds from now, and one that fails each time: the site
        keeps answering, the failure is reported, and every mode gives the same."""
        import datetime
        import time
        import urllib.request
        at = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=3)).strftime("%H:%M:%S")
        text = ('set ticks to 0.\nset rang to "no".\nset nought to 0.\n'
                'every second, add 1 to ticks.\n'
                f'at {at} every day\n  set rang to "yes".\nthat\'s all.\n'
                'every 2 seconds, say 1 / nought.\n'
                'when someone opens "/state", reply ticks and then rang.\n')
        path = os.path.join(BUILD, "jobs.eng")
        with open(path, "w") as f:
            f.write(text)
        commands = [[sys.executable, os.path.join(ROOT, "engc.py"), "run", path]]
        exe = os.path.join(BUILD, "jobs")
        engc.build(engc.compile_file(path), exe)
        commands.append([exe])
        if shutil.which("cargo") and os.path.exists(PLAIN_RS):
            subprocess.run([PLAIN_RS, "build", path, "-o", exe + "-rs"], check=True, capture_output=True)
            commands.append([exe + "-rs"])
        env = dict(os.environ, PORT="0", NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        procs = [subprocess.Popen(c, env=env, stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=BUILD)
                 for c in commands]
        try:
            ports = [p.stderr.readline().strip().rsplit(":", 1)[-1] for p in procs]
            seen = {}
            end = time.time() + 20
            while len(seen) < len(procs) and time.time() < end:
                time.sleep(0.25)
                for k, port in enumerate(ports):
                    if k not in seen:
                        ticks, rang = opener.open(f"http://127.0.0.1:{port}/state", timeout=10).read().decode().split()
                        if rang == "yes" and int(ticks) >= 4:
                            seen[k] = True
            self.assertEqual(len(seen), len(procs), "every job ran in every mode")
        finally:
            outs = []
            for p in procs:
                p.terminate()
                outs.append(p.communicate(timeout=10)[1])
        for err in outs:
            self.assertIn("jobs.eng, line 8:\nDivision by zero.\n", err)


class Ids(unittest.TestCase):
    TEXT = (
        'a ticket has a code and a title.\n'
        'set code to a new id.\n'
        'set ticket to a new ticket with code a new id like "ZK-" and title "Door".\n'
        'say the length of code and then the length of the code of ticket.\n'
        'if code matches the pattern "[0-9A-HJKMNP-TV-Z]{16}", say "base 32".\n'
        'if the code of ticket starts with "ZK-", say "with its prefix".\n'
        'set ids to an empty list.\n'
        'repeat 3000 times: add a new id to ids.\n'
        'set numbers to an empty list.\n'
        'for every n from 1 to 2000, add n to numbers.\n'
        'set more to a new id like "P-" for every n in numbers, at the same time.\n'
        'for every x in more, add x to ids.\n'
        'set made to every x in ids where x is not "".\n'
        'sort ids.\n'
        'set rising to 0.\n'
        'for every n from 2 to 3000\n'
        '  if item n of ids is item n of made and item n of ids is not item (n minus 1) of ids, add 1 to rising.\n'
        "that's all.\n"
        'set seen to an empty table.\n'
        'for every x in more, set the seen of x to 1.\n'
        'say rising and then "rising," and then (the number of items in seen) and then "different".\n')

    def test_never_the_same_twice_and_sorted_by_when(self):
        want = "16 19\nbase 32\nwith its prefix\n2999 rising, 2000 different\n"
        self.assertEqual(run_text(self.TEXT), want)
        self.assertEqual(native(self.TEXT)[0], want)
        path = os.path.join(BUILD, "ids.eng")
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.TEXT)
        self.assertEqual(subprocess.run([PLAIN_RS, "run", path], capture_output=True, text=True).stdout, want)

    def test_explained_and_checked(self):
        from plainc.explain import explain
        program = engc.compile_source('set code to a new id like "ORD-".\nsay code.\n')
        self.assertIn('set code to a new id like "ORD-".', explain(program.prog, program.types, program.file))
        with self.assertRaises(EngError) as e:
            engc.compile_source('set code to a new id like 5.\nsay code.\n')
        self.assertIn('What comes before a new id is text, like "ZK-", but "5" is a whole number.', e.exception.message)


class AsOneChange(unittest.TestCase):
    """do the following as one change: if anything in it fails, every change it made is undone, in place."""
    PROGRAMS = ['a shard has a name and a load (number).\nset shards to (a new shard with name "A" and load 1) and (a new shard with name "B" and load 2).\nset totals to an empty table.\nthe totals of "all" is 3.\nset moved to 0.\nset first to item 1 of shards.\nto move some load from a shard to a target\n  do the following as one change.\n    set the load of the shard to the load of the shard minus the load.\n    add the load to moved.\n    set the totals of "moved" to moved.\n    if the load of the shard is less than 0, fail with "Not enough load on" and then the name of the shard.\n    set the load of the target to the load of the target plus the load.\n  that\'s all.\nthat\'s all.\nmove 1 from (item 1 of shards) to (item 2 of shards).\nsay the load of first and then moved and then the totals of "moved".\ntry to move 5 from (item 1 of shards) to (item 2 of shards), and if that fails, say the error.\nsay the load of first and then (the load of item 2 of shards) and then moved and then the totals of "moved".\nset name to "x".\ntry the following.\n  do the following as one change.\n    add (a new shard with name "C" and load 0) to shards.\n    remove item 1 from shards.\n    add "yz" to name.\n    set the name of item 1 of shards to "changed".\n    fail with "stop" as "mine".\n  that\'s all.\nif something goes wrong\n  say the error kind and then the error.\nthat\'s all.\nsay the number of items in shards and then the name of item 1 of shards and then (the name of item 2 of shards) and then name.\ndo the following as one change.\n  add 5 to moved.\nthat\'s all.\nsay moved.\nfail with "the end".\n', "set xs to 1 and 2.\nto find the first big of some items\n  for every x in the items\n    do the following as one change.\n      add x to xs.\n      if x is more than 1, give back x.\n    that's all.\n  that's all.\n  give back 0.\nthat's all.\nsay the first big of (5 and 7) and then xs.\nfor every n from 1 to 3\n  do the following as one change.\n    add n to xs.\n    if n is 2, stop the loop.\n  that's all.\nthat's all.\nsay xs.\ndo the following as one change.\n  add 9 to xs.\n  say item 10 of xs.\nthat's all.\n"]

    def test_undone_in_place_everywhere(self):
        wants = ["0 1 1\nNot enough load on A\n0 3 1 1\nmine stop\n2 A B x\n6\n",
                 "5 1, 2 and 5\n1, 2, 5, 1 and 2\n"]
        lines = [37, 21]
        for k, text in enumerate(self.PROGRAMS):
            with self.subTest(program=k):
                a = interpreted(text, file="one.eng")
                self.assertEqual(a[0], wants[k])
                self.assertTrue(a[1].startswith(f"one.eng, line {lines[k]}:"), a[1])
                self.assertEqual(native(text, file="one.eng"), a)
                path = os.path.join(BUILD, "one.eng")
                b = subprocess.run([PLAIN_RS, "run", path], capture_output=True, text=True, cwd=BUILD)
                self.assertEqual((b.stdout, b.stderr, b.returncode), a)

    def test_explained(self):
        from plainc.explain import explain
        program = engc.compile_source(self.PROGRAMS[0])
        self.assertIn("  as one change:\n", explain(program.prog, program.types, program.file))


def has_playwright():
    if not shutil.which("node"):
        return False
    return subprocess.run(["node", "-e", "require('playwright')"], capture_output=True).returncode == 0


@unittest.skipUnless(has_playwright(), "needs node and playwright")
class InTheBrowser(unittest.TestCase):
    """What an app does in a real browser (app.js): screens that come without loading, checks before a tap."""

    APP = ('the app is called "Shop".\nthe navigation bar has "List" and "Add".\n'
           'on the "List" screen\n  show a heading "List".\n  for every x in their things, say x.\n'
           '  show a link "Help" to "/help.txt".\nthat\'s all.\n'
           'on the "Add" screen\n  show a heading "Add".\n'
           '  show a text box "Thing" as their thing, required, from 2 to 8 letters.\n  show a button "Save".\nthat\'s all.\n'
           'when someone taps "Save"\n  add their thing to their things.\n  go to the "List" screen.\nthat\'s all.\n')

    SCRIPT = r"""
const { chromium } = require("playwright");
(async () => {
  const B = process.argv[2], b = await chromium.launch(), p = await b.newPage(), seen = [];
  p.on("pageerror", e => seen.push("error " + e.message));
  p.on("load", () => seen.push("load"));
  const say = async (what) => seen.push(what + " " + p.url().slice(B.length) + " " + await p.title());
  await p.goto(B + "/list");
  await p.evaluate(() => window.kept = "yes");
  await p.click("nav.bar a:has-text('Add')");
  await p.waitForURL(B + "/add");
  await say("link");
  seen.push("focus " + await p.evaluate(() => document.activeElement.tagName));
  await p.fill("input[name=f-thing]", "x");
  await p.click("button:has-text('Save')");
  seen.push("checked " + await p.textContent("#m-f-thing"));
  await p.fill("input[name=f-thing]", "pears");
  await p.click("button:has-text('Save')");
  await p.waitForURL(B + "/list");
  await say("tap");
  seen.push("shows " + await p.textContent("main p"));
  await p.goBack();
  await p.waitForSelector("h1:has-text('Add')");
  await say("back");
  seen.push("kept " + await p.evaluate(() => window.kept));
  await b.close();
  process.stdout.write(JSON.stringify(seen));
})();
"""

    def drive(self, name, app, script, mode="default"):
        """Run the app and the browser script against it: what the script saw."""
        program = os.path.join(BUILD, name + ".eng")
        with open(program, "w") as f:
            f.write(app)
        path = os.path.join(BUILD, name + ".js")
        with open(path, "w") as f:
            f.write(script)
        command = [sys.executable, os.path.join(ROOT, "engc.py"), "run", program]
        if mode == "native":
            command = [os.path.join(BUILD, name)]
            engc.build(engc.compile_file(program), command[0])
        elif mode in ("default", "rust") and os.path.exists(PLAIN_RS):
            command = [os.path.join(BUILD, name)]
            subprocess.run([PLAIN_RS, "build", program, "-o", command[0]], check=True, capture_output=True)
        env = dict(os.environ, PORT="0", NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        server = subprocess.Popen(command, cwd=BUILD, env=env, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True)
        try:
            port = server.stderr.readline().strip().rsplit(":", 1)[-1]
            run = subprocess.run(["node", path, f"http://127.0.0.1:{port}"], capture_output=True, text=True,
                                 timeout=60, env=env)
        finally:
            server.kill()
            server.wait()
        return json.loads(run.stdout or "null"), run.stderr

    def test_visitor_time_zone_in_every_mode(self):
        app = ('on the "Clock" screen\n  say their time zone.\n'
               '  say "2026-07-01T12:00:00Z" in their time zone.\nthat\'s all.\n')
        script = r"""
const { chromium } = require("playwright");
(async () => {
  const base = process.argv[2], browser = await chromium.launch(), result = [];
  try {
    for (const timezoneId of ["America/New_York", "Asia/Tokyo"]) {
      const context = await browser.newContext({ timezoneId }), page = await context.newPage();
      await page.goto(base + "/clock");
      await page.locator("main p").first().filter({ hasText: timezoneId }).waitFor();
      result.push(await page.locator("main p").allTextContents());
      result.push((await context.cookies()).find(c => c.name === "plain_tz").value);
      await context.close();
    }
    const noScript = await browser.newContext({ javaScriptEnabled: false });
    const page = await noScript.newPage();
    await page.goto(base + "/clock");
    result.push(await page.locator("main p").allTextContents());
    for (const value of ["Asia/Unknown", "../etc/passwd", "+05:00"]) {
      await noScript.addCookies([{ name: "plain_tz", value, url: base }]);
      await page.reload();
      result.push(await page.locator("main p").first().textContent());
    }
    process.stdout.write(JSON.stringify(result));
  } finally { await browser.close(); }
})().catch(err => { process.stderr.write(String(err)); process.exitCode = 1; });
"""
        expected = [["America/New_York", "2026-07-01T08:00:00-04:00"], "America/New_York",
                    ["Asia/Tokyo", "2026-07-01T21:00:00+09:00"], "Asia/Tokyo",
                    ["UTC", "2026-07-01T12:00:00Z"], "UTC", "UTC", "UTC"]
        for mode in ("interpreter", "native", "rust"):
            if mode == "rust" and not os.path.exists(PLAIN_RS):
                continue
            with self.subTest(mode=mode):
                result, errors = self.drive("visitor-zone-" + mode, app, script, mode)
                self.assertEqual(result, expected, errors)
        if os.path.exists(PLAIN_RS):
            path = os.path.join(BUILD, "visitor-zone-rust.eng")
            py = [sys.executable, os.path.join(ROOT, "engc.py")]
            for command in ("core", "ir", "explain", "check", "fmt"):
                args = [command, path] + (["--check"] if command == "fmt" else [])
                self.assertEqual(subprocess.check_output([*py, *args]), subprocess.check_output([PLAIN_RS, *args]), command)

    LIVE_SCRIPT = r"""
const { chromium } = require("playwright");
(async () => {
  const B = process.argv[2], b = await chromium.launch(), seen = [];
  const a = await (await b.newContext()).newPage(), c = await (await b.newContext()).newPage();
  for (const p of [a, c]) p.on("pageerror", e => seen.push("error " + e.message));
  await a.goto(B + "/"); await c.goto(B + "/");
  await c.evaluate(() => window.kept = "yes");
  await c.waitForTimeout(300);
  await a.fill("input[name=f-note]", "hello");
  await a.click("button:has-text('Add')");
  await c.waitForSelector("main p:has-text('hello')", {timeout: 5000}).then(() => seen.push("other sees hello"),
    () => seen.push("other missed hello"));
  seen.push("kept " + await c.evaluate(() => window.kept));
  await c.fill("input[name=f-note]", "typing");
  await a.fill("input[name=f-note]", "again");
  await a.click("button:has-text('Add')");
  await c.waitForTimeout(1000);
  seen.push("while typing " + (await c.locator("main p:has-text('again')").count()) + " " +
    await c.inputValue("input[name=f-note]"));
  await c.click("button:has-text('Add')");
  await c.waitForSelector("main p:has-text('typing')");
  seen.push("after its own tap " + (await c.locator("main p:has-text('again')").count()));
  await b.close();
  process.stdout.write(JSON.stringify(seen));
})();
"""

    def test_live_screens(self):
        """Another visitor's tap shows on an open screen without loading it, but not while someone types there."""
        seen, why = self.drive("board", LiveUpdates.APP, self.LIVE_SCRIPT)
        self.assertEqual(seen, ["other sees hello", "kept yes", "while typing 0 typing", "after its own tap 1"], why)

    def test_upload_from_browser(self):
        script = r"""
const { chromium } = require("playwright");
(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage(), base = process.argv[2];
    await page.goto(base + "/home");
    const buffer = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jXxkAAAAASUVORK5CYII=", "base64");
    await page.locator("input[type=file]").setInputFiles({name:"photo.png", mimeType:"image/png", buffer});
    await page.getByRole("button", {name:"Save"}).click();
    const photo = page.getByRole("img", {name:"Uploaded photo"});
    await photo.waitFor({timeout:5000});
    const address = await photo.getAttribute("src");
    const stored = await page.request.get(base + address);
    process.stdout.write(JSON.stringify([stored.status(), (await stored.body()).equals(buffer)]));
  } finally {
    await browser.close();
  }
})();
"""
        seen, why = self.drive("upload-browser", src("apps/uploads.eng"), script)
        self.assertEqual(seen, [200, True], why)

    def test_screens_without_loading(self):
        seen, why = self.drive("shop", self.APP, self.SCRIPT)
        self.assertEqual(seen, [
            "load", "link /add Add · Shop", "focus H1",
            "checked Thing must have 2 to 8 letters.", "tap /list List · Shop", "shows pears",
            "back /add Add · Shop", "kept yes"], why)

    RECORDS = ('the app is called "Ops".\na shard has a code, a name and iops (number).\n'
               'when someone opens the app\n'
               '  add a new shard with code "s-1", name "alpha" and iops 5 to their shards.\n'
               '  add a new shard with code "s 2", name "beta" and iops 7 to their shards.\nthat\'s all.\n'
               'on the "Shards" screen\n  show a heading "Shards".\n'
               '  for every shard in their shards, show a card with the name of shard, opening the "Shard" screen for shard.\n'
               '  show a table of their shards with the columns name and iops, opening the "Shard" screen.\nthat\'s all.\n'
               'on the "Shard" screen for a shard in their shards by its code\n  show a heading the name of the shard.\n'
               '  show a text box "Name" as the name of the shard, required.\n'
               '  show a link "All shards" to the "Shards" screen.\n  show a button "Save".\nthat\'s all.\n'
               'when someone taps "Save", show a popup "Saved.".\n')

    RECORDS_SCRIPT = r"""
const { chromium } = require("playwright");
(async () => {
  const B = process.argv[2], b = await chromium.launch(), p = await b.newPage(), seen = [];
  p.on("pageerror", e => seen.push("error " + e.message));
  p.on("load", () => seen.push("load"));
  const say = async (what) => seen.push(what + " " + p.url().slice(B.length) + " " + await p.title());
  await p.goto(B + "/shards");
  await p.click("tr.opens-row:nth-child(2) td.num", {force: true});   // the row's link covers the row
  await p.waitForURL(B + "/shard/s%202");
  await say("row");
  await p.fill("input[name=f-edit-shard-name]", "");
  await p.click("button:has-text('Save')");
  seen.push("checked " + await p.textContent("#m-f-edit-shard-name"));
  await p.fill("input[name=f-edit-shard-name]", "gamma");
  await p.click("button:has-text('Save')");
  await p.waitForSelector("h1:has-text('gamma')");
  await say("saved");
  await p.click("a:has-text('All shards')");
  await p.waitForURL(B + "/shards");
  await p.click("a.link-card:has-text('alpha')");
  await p.waitForURL(B + "/shard/s-1");
  await say("card");
  await b.close();
  process.stdout.write(JSON.stringify(seen));
})();
"""

    def test_record_screens(self):
        seen, why = self.drive("ops", self.RECORDS, self.RECORDS_SCRIPT)
        self.assertEqual(seen, ["load", "row /shard/s%202 Shard · Ops", "checked Name is needed.",
                                "saved /shard/s%202 Shard · Ops", "card /shard/s-1 Shard · Ops"], why)


@unittest.skipUnless(shutil.which("node") and os.path.exists("/usr/lib/wasm32-wasi/libc.a"),
                     "the playground needs wasi-libc and node")
class Playground(unittest.TestCase):
    """The site's playground: the server compiles, site/runner.js runs the program as a browser worker would."""

    HARNESS = """
import { readFileSync } from "node:fs";
let out = "";
globalThis.postMessage = (m) => { if (m.out) out += m.out; if (m.err) out += m.err;
  if ("done" in m) process.stdout.write(out + "[exit " + m.done + "]"); };
globalThis.XMLHttpRequest = class { open() {} send() { this.status = 404; } };
(0, eval)(readFileSync(process.argv[2], "utf8"));
const wasm = Buffer.from(readFileSync(0, "utf8"), "base64");
globalThis.onmessage({ data: { wasm: wasm.buffer.slice(wasm.byteOffset, wasm.byteOffset + wasm.length), input: process.argv[3] } });
"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        from http.server import ThreadingHTTPServer
        spec = importlib.util.spec_from_file_location("playground", os.path.join(ROOT, "tools", "playground.py"))
        cls.pg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.pg)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), cls.pg.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.harness = os.path.join(tempfile.mkdtemp(), "harness.mjs")
        with open(cls.harness, "w") as f:
            f.write(cls.HARNESS)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def ask(self, source, action):
        import urllib.request
        req = urllib.request.Request(self.base + "/api/compile", json.dumps({"source": source, "action": action}).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())

    def run_in_worker(self, source, given=""):
        answer = self.ask(source, "build")
        self.assertTrue(answer["ok"], answer)
        done = subprocess.run(["node", self.harness, os.path.join(ROOT, "site", "runner.js"), given],
                              input=answer["wasm"], capture_output=True, text=True, timeout=60)
        return done.stdout

    def test_programs_run_in_the_worker(self):
        self.assertEqual(self.run_in_worker('say "Hello" and then 1 + 2.\n'), "Hello 3\n[exit 0]")
        quiz = src("quiz.eng")
        with open(os.path.join(EX, "quiz.input")) as f:
            given = f.read()
        with open(os.path.join(EX, "quiz.expected")) as f:
            self.assertEqual(self.run_in_worker(quiz, given), f.read() + "[exit 0]")
        self.assertIn("[exit 1]", self.run_in_worker("say item 5 of (1 and 2).\n"))

    def test_check_explain_and_limits(self):
        answer = self.ask("say 1 plus 2 times 3.\nprnit 4.\n", "check")
        self.assertEqual([e["line"] for e in answer["errors"]], [1, 2])
        self.assertIn("say (price times 3) and then 1", self.ask("set price to 2.\nsay price times 3 and then 1.\n", "explain")["explain"])
        self.assertIn("can't use other files", self.ask('use "secret.eng".\n', "build")["message"])
        self.assertIn("can't", self.ask('fetch "http://example.com" into page.\nsay page.\n', "build")["message"])

    def test_pages(self):
        import urllib.request, urllib.error
        for path in ["/", "/playground", "/guide", "/spec", "/runner.js", "/api/examples", "/zoneinfo/Europe/Berlin"]:
            with urllib.request.urlopen(self.base + path) as r:
                self.assertEqual(r.status, 200, path)
        for path in ["/page.html", "/zoneinfo/../passwd", "/nothing"]:
            with self.assertRaises(urllib.error.HTTPError, msg=path):
                urllib.request.urlopen(self.base + path)


class LargePrograms(unittest.TestCase):
    def test_a_large_program_compiles_the_same_in_both(self):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "big.eng")
        with open(path, "w") as f:
            f.write(subprocess.run([sys.executable, os.path.join(ROOT, "bench", "compile", "make_big.py"), "60"],
                                   capture_output=True, text=True, check=True).stdout)
        plain = os.path.join(ROOT, "compiler-rs", "target", "release", "plain")
        if not os.path.exists(plain):
            self.skipTest("plain is not built")
        for cmd in ("core", "explain"):
            a = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), cmd, path], capture_output=True, text=True)
            b = subprocess.run([plain, cmd, path], capture_output=True, text=True)
            self.assertEqual(a.returncode, 0, a.stderr)
            self.assertEqual(a.stdout, b.stdout)


class AllProblems(unittest.TestCase):
    def test_every_unreadable_sentence_is_reported(self):
        path = os.path.join(tempfile.mkdtemp(), "broken.eng")
        with open(path, "w") as f:
            f.write("say \"hi\".\nprnit 5.\nwhile 1 is 1\n  pritn 3.\nthat's all.\nsay 1 plus 2 times 3.\nthat's all.\n"
                    "if \"a, b\" is \"x\"\n  sya 1.\nthat's all.\n")
        report = json.loads(subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "check", path, "--json"], capture_output=True,
                                           text=True).stdout)
        self.assertEqual([e["line"] for e in report["errors"]], [2, 4, 6, 7, 9])
        self.assertEqual(report["line"], 2)
        self.assertTrue(report["errors"][2]["ambiguous"])
        text = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "check", path], capture_output=True, text=True).stderr
        self.assertEqual(text.count("broken.eng, line"), 5)


class MaybeValues(unittest.TestCase):
    def test_every_type_can_be_nothing(self):
        text = ("a box has a count (number or nothing), a weight (decimal or nothing), a label (text or nothing), "
                "a flag (yes/no or nothing), a price (dollars or nothing), a marks (a list of numbers or nothing).\n"
                "set empty to a new box.\nset ok to 1 is 1.\nset full to a new box with count 1, weight 2, label \"x\", flag ok, price 1.50 dollars and marks (1 and 2).\n"
                "say empty and then full.\nsay (empty as json) and then (full as json).\n"
                "say (the count of empty defaulting to 7) + (the weight of full defaulting to 0.5).\n"
                "say (the price of empty defaulting to (2 dollars)) and then (the marks of empty defaulting to (3 and 4)).\n"
                "set copy to (full as json) as a box.\nsay copy.\nset the label of copy to nothing.\n"
                "if the label of copy is nothing and the label of full is something, say \"separate\".\n"
                "set parts to the count of empty, the count of full and nothing.\nsay parts.\n")
        out = run_text(text)
        self.assertEqual(native(text)[0], out)
        self.assertIn("box (count: nothing, weight: nothing, label: nothing, flag: nothing, price: nothing, marks: nothing)", out)
        self.assertIn('{"count": 1, "weight": 2.0, "label": "x", "flag": true, "price": 1.5, "marks": [1, 2]}', out)
        self.assertIn("separate\nnothing, 1 and nothing\n", out)


class CommandWordsAsNames(unittest.TestCase):
    def test_command_words_can_be_names(self):
        text = ("set output to 5.\nset double to output times 2.\nsay output and then double.\ndouble double.\n"
                "say double.\nfor every show in (\"a\" and \"b\"), say show.\nset keep to 1, 2 and 3.\n"
                "say the sum of keep.\n")
        expected = "5 10\n20\na\nb\n6\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)


@unittest.skipUnless(shutil.which("node") and os.path.exists(
    os.getenv("PLAIN_TEST_WASI_LIBC", "/usr/lib/wasm32-wasi/libc.a")),
    "WebAssembly needs wasi-libc and node")
class WebAssembly(unittest.TestCase):
    NAMES = ["exact", "kinds", "functions", "errors", "parallel", "background", "quiz", "wordcount", "money", "patterns", "dates", "anyjson", "choices"]

    def test_examples_run_the_same(self):
        tools = [[sys.executable, os.path.join(ROOT, "engc.py")]] + ([[PLAIN_RS]] if os.path.exists(PLAIN_RS) else [])
        for name in self.NAMES:
            for tool in tools:
                with self.subTest(example=name, compiler=tool[-1]):
                    out = os.path.join(BUILD, f"{name}-{len(tool)}.wasm")
                    p = subprocess.run([*tool, "build", f"{name}.eng", "-o", out, "--target", "wasm"], cwd=EX,
                                       capture_output=True, text=True)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    inp = os.path.join(EX, f"{name}.input")
                    run = subprocess.run(["node", "--no-warnings", os.path.join(ROOT, "tools", "run-wasm.mjs"), out],
                                         cwd=EX, capture_output=True, text=True,
                                         input=open(inp).read() if os.path.exists(inp) else "")
                    with open(os.path.join(EX, f"{name}.expected")) as f:
                        self.assertEqual(run.stdout, f.read())

    @unittest.skipUnless(sys.platform == "linux", "native application cache is Linux-only")
    def test_cross_target_keeps_native_cache_and_block_copy_is_unsupported(self):
        from pathlib import Path

        binary = os.environ.get("PLAIN_TEST_BINARY", PLAIN_RS)
        tools = [[sys.executable, os.path.join(ROOT, "engc.py")]]
        if os.path.isfile(binary):
            tools.append([os.path.abspath(binary)])
        for tool in tools:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cache = root / "cache"
                cache.mkdir(mode=0o700)
                path = root / "demo.eng"
                path.write_text("say 42.\n", encoding="utf-8")
                env = dict(os.environ, PLAIN_OBJECT_CACHE=str(cache), PLAIN_NO_UPDATE_CHECK="1")
                env.pop("PLAIN_HOME", None)
                env.pop("PLAIN_LIST_PROFILE_LINE", None)

                def run(args, code=0):
                    process = subprocess.run(args, cwd=tmp, env=env, capture_output=True,
                                             text=True, timeout=90)
                    self.assertEqual(process.returncode, code, process.stderr)
                    return process

                native = root / "native"
                wasm = root / "cross.wasm"
                for outcome in ("miss", "hit"):
                    result = run([*tool, "build", path, "--profile", "debug", "-o", native])
                    self.assertIn(f"application object cache: {outcome}", result.stderr)
                    self.assertEqual(run([native]).stdout, "42\n")

                def records():
                    return {file.name: (file.stat().st_mtime_ns, file.read_bytes())
                            for file in cache.glob("*.objcache")}

                before = records()
                self.assertEqual(len(before), 1)
                # Exercise actual cross links and target output, not a compiler double.
                def build_wasm(code=0):
                    wasm.unlink(missing_ok=True)
                    result = run([*tool, "build", path, "--target", "wasm", "-o", wasm])
                    self.assertNotIn("application object cache:", result.stderr)
                    self.assertEqual(wasm.read_bytes()[:4], b"\x00asm")
                    return run(["node", "--no-warnings", os.path.join(ROOT, "tools/run-wasm.mjs"), wasm], code)

                self.assertEqual(build_wasm().stdout, "42\n")
                (root / "input.bin").write_bytes(b"original")
                path.write_text('copy file "input.bin" to new file "out.bin" in blocks of 4 bytes.\n',
                                encoding="utf-8")
                self.assertIn("I can't copy the file.", build_wasm(code=1).stderr)
                self.assertFalse((root / "out.bin").exists())
                self.assertEqual(list(root.glob(".plain-copy-*")), [])
                self.assertEqual(records(), before)

                path.write_text("say 42.\n", encoding="utf-8")
                self.assertIn("application object cache: hit",
                              run([*tool, "build", path, "--profile", "debug", "-o", native]).stderr)

    def test_what_webassembly_cannot_do_is_refused(self):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "build", "bridge.eng", "--target", "wasm"],
                           cwd=EX, capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("it would call Python, and WebAssembly programs can't", p.stderr)


@unittest.skipUnless(os.environ.get("PLAIN_WINDOWS_GC") and os.path.isdir("/usr/x86_64-w64-mingw32"),
                     "Windows builds need MinGW-w64 and PLAIN_WINDOWS_GC")
class WindowsBuild(unittest.TestCase):
    def test_builds_a_windows_program(self):
        for tool in [[sys.executable, os.path.join(ROOT, "engc.py")]] + ([[PLAIN_RS]] if os.path.exists(PLAIN_RS) else []):
            out = os.path.join(BUILD, f"errors-{len(tool)}.exe")
            p = subprocess.run([*tool, "build", "errors.eng", "-o", out, "--target", "windows"], cwd=EX,
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            with open(out, "rb") as f:
                self.assertEqual(f.read(2), b"MZ")


# Each fixture isolates one spelling so a changed Core tree points to the source phrase.
LEGACY_2026 = (
    ("bare_name", "name", "orchard total"),
    ("condition", "condition", "is more than"),
    ("false_name", "name", "false"),
    ("function_name", "function", "unicode nfc"),
    ("true_name", "name", "true"),
)


def legacy_name_cases():
    for stem, category, phrase in LEGACY_2026:
        path = os.path.join(ROOT, "tests", "fixtures", "editions", "2026", stem + ".eng")
        with open(path, encoding="utf-8") as f:
            source = f.read()
        with open(path[:-4] + ".core", encoding="utf-8") as f:
            expected = f.read().rstrip("\n")
        yield path, source, expected, f'{path}: legacy {category} "{phrase}"'


def check_legacy_name(vocabulary, case):
    from plainc.parser import parse_program
    from plainc.syntax import Lexicon
    from plainc.types import check
    path, source, expected, context = case
    try:
        prog, funcs = parse_program(source, path, lx=Lexicon(vocabulary))
        check(prog, funcs)
    except EngError as exc:
        raise AssertionError(f"{context}: {exc}") from exc
    actual = dump_program(prog)
    if actual != expected:
        raise AssertionError(f"{context}: expected {expected}, got {actual}")


class Editions(unittest.TestCase):
    """Within an edition the meaning of words never changes: phrases may be added, never changed or removed."""

    def test_legacy_name_core(self):
        for vocabulary in ("editions/2026.json", "lexicon.json"):
            for case in legacy_name_cases():
                with self.subTest(vocabulary=vocabulary, case=case[-1]):
                    check_legacy_name(os.path.join(ROOT, vocabulary), case)

    def test_synonym_collision_reports_legacy_phrase(self):
        with open(os.path.join(ROOT, "editions", "2026.json"), encoding="utf-8") as f:
            frozen = json.load(f)
        with tempfile.TemporaryDirectory() as directory:
            candidate = os.path.join(directory, "lexicon.json")
            for (stem, category, phrase), case in zip(LEGACY_2026, legacy_name_cases()):
                for synonym in ("is no greater than", phrase):
                    with self.subTest(fixture=stem, synonym=synonym):
                        words = {k: list(v) for k, v in frozen["words"].items()}
                        if synonym == "is more than":
                            words["GT"].remove(synonym)  # still valid syntax, now a different comparison
                        words["LE"].append(synonym)
                        with open(candidate, "w", encoding="utf-8") as f:
                            json.dump(dict(frozen, words=words), f)
                        if synonym == phrase:
                            with self.assertRaises(AssertionError) as error:
                                check_legacy_name(candidate, case)
                            self.assertIn(f'{stem}.eng: legacy {category} "{phrase}"', str(error.exception))
                        else:
                            check_legacy_name(candidate, case)

    def test_vocabulary_of_the_edition(self):
        import json
        with open(os.path.join(ROOT, "lexicon.json"), encoding="utf-8") as f:
            now = json.load(f)
        path = os.path.join(ROOT, "editions", f"{now['edition']}.json")
        self.assertTrue(os.path.exists(path), f"a new edition needs its snapshot in editions/{now['edition']}.json")
        with open(path, encoding="utf-8") as f:
            frozen = json.load(f)
        meaning = {form: kw for kw, forms in now["words"].items() for form in forms}
        for kw, forms in frozen["words"].items():
            for form in forms:
                with self.subTest(phrase=form):
                    self.assertEqual(meaning.get(form), kw)
        for table in frozen:
            if table not in ("words", "edition"):
                with self.subTest(table=table):
                    self.assertEqual(now[table], frozen[table])


BRIDGE_ERRORS = [
    'set f to the C function "strlen" taking a list of numbers and giving back a number.\n',
    'set f to the Python function "math.gcd" taking a colour and giving back a number.\n',
    'set f to the C function "a;b" taking a number and giving back a number.\n',
    'set f to the C function "labs" taking a number and giving back a number.\nsay f applied to "x".\n',
    'use "https://example.com/../x.eng".\n',
    'set seen to 0.\nto find the marked of a number, give back number plus seen.\n'
    'set j to the marked of 1, in the background.\n',
    'set j to 5.\nsay the result of j.\n',
    'say 0.1 exactly + 0.5.\n',
    'set x to 0.5.\nsay x * 2 exactly.\nsay (x * 2) exactly.\n',
    'say 5 exactly mod 2.\n',
    'say (1 exactly / 2) to the power of (1 exactly / 2).\n',
    'to find the noisy of a number\n  say number.\n  give back number.\nthat\'s all.\n'
    'set j to the noisy of 1, in the background.\n',
    'use "https://example.com/lib/missing.eng".\n',
    'use the package "bad name!".\n',
    'use the package "geometry" version "1.a".\n',
    'use the package "geometry".\n',
]


class Bridge(unittest.TestCase):
    """C and Python functions: the interpreter and native code agree, errors included."""

    def test_uncaught_python_error(self):
        text = ('set root to the Python function "math.sqrt" taking a decimal and giving back a decimal.\n'
                'say root applied to 16.0.\nsay root applied to -1.0.\n')
        expected = ("4.0\n", 'prog.eng, line 3:\nThe Python function "math.sqrt" failed: ValueError: math domain error\n', 1)
        self.assertEqual(interpreted(text), expected)
        self.assertEqual(native(text), expected)

    def test_text_and_yes_no_from_c(self):
        text = ('set digit check to the C function "isdigit" taking a number and giving back yes/no.\n'
                'if digit check applied to 55, say "digit".\nif not digit check applied to 65, say "letter".\n'
                'set setting to the C function "getenv" taking text and giving back text.\n'
                'say setting applied to "PLAIN_BRIDGE_TEST" and then "!".\n')
        os.environ["PLAIN_BRIDGE_TEST"] = "on"
        expected = "digit\nletter\non!\n"
        self.assertEqual(run_text(text), expected)
        self.assertEqual(native(text)[0], expected)

    def test_bad_bridges(self):
        for text in BRIDGE_ERRORS:
            with self.subTest(text=text), self.assertRaises(EngError):
                engc.compile_source(text)


PLAIN_RS = os.path.join(ROOT, "compiler-rs", "target", "release", "plain")

CHART_SHARDS = ('a shard has a zone and iops (number).\n'
                'when someone opens the app, add a new shard with zone "x" and iops 3 to their shards.\n')

RECORD = ('a shard has a code and a name.\non the "Shards" screen\n  show a heading "Shards".\nthat\'s all.\n'
          'on the "Shard" screen for a shard in their shards by its code\n  show a heading the name of the shard.\n')
APP_ERRORS = [
    ('on the "Home" screen, show a file box "Photo" as their photo, at most 7 MB, of the kinds "png".\n',
     "A file box allows 1 to 5 MB"),
    ('on the "Home" screen, show a file box "Photo" as their photo, at most 5 MB, of the kinds "svg".\n',
     "A file box allows 1 to 5 MB"),
    ('on the "Home" screen, show a file box "Photo" as their photo.\n',
     "Write it like: show a file box"),
    ('set n to 1.\non the "Home" screen, say "Home".\nthe app answers "/data" with n as json.\n',
     "An app API address starts with /api/"),
    ('set n to 1.\non the "Home" screen, say "Home".\nthe app answers "/api/data" with n.\n',
     'Write it like: the app answers "/api/shards" with the shards as json.'),
    ('set n to 1.\non the "Home" screen, say "Home".\nthe app answers "/api/data" with 42 as json.\n',
     "An app API answers with a name"),
    ('set n to 1.\non the "Home" screen\n  the app answers "/api/data" with n as json.\nthat\'s all.\n',
     "An app API is declared outside screens, taps and commands."),
    ('set n to 1.\non the "Home" screen, say "Home".\nthe app answers "/api/data" with n as json.\n'
     'the app answers "/api/data" with n as json.\n', 'The app API address "/api/data" already has a GET rule.'),
    ('set n to 1.\non the "API" screen, say "API".\nthe app answers "/api/data" with n as json.\n',
     'The app API address "/api" already has a GET rule.'),
    ('the app has accounts.\non the "Home" screen, say "Home".\n'
     'the app answers "/api/data" with the accounts as json.\n', "An app API can't publish the accounts list."),
    ('set work to 42, in the background.\non the "Home" screen, say "Home".\n'
     'the app answers "/api/data" with work as json.\n', "An app API answers with data"),
    ('the app keeps notes.\non the "A" screen\n  for every n in their notes, say n.\nthat\'s all.\n',
     'The app keeps notes for every visitor, so they are no one\'s own: write the notes, not their notes.'),
    ('the app keeps notes and notes.\non the "A" screen\n  say "a".\nthat\'s all.\n', 'The app already keeps notes.'),
    ('only someone signed in can open the "A" screen.\non the "A" screen\n  say "a".\nthat\'s all.\n',
     'Only someone signed in can do it, so the app needs accounts: write the app has accounts'),
    ('the app has accounts.\nonly someone whose role is "admin" can open the "A" screen.\non the "A" screen\n  say "a".\n'
     'that\'s all.\n', 'There is no role "admin": the roles are "member". Name them like: the app has accounts with the '
     'roles "admin" and "member".'),
    ('the app has accounts.\nonly someone signed in can open the "A" screen.\nonly someone signed in can open the "A" '
     'screen.\non the "A" screen\n  say "a".\nthat\'s all.\n', 'Who can open the "A" screen is said twice: keep one.'),
    ('the app has accounts.\nonly someone signed in can open the "Sign in" screen.\non the "A" screen\n  say "a".\n'
     'that\'s all.\n', 'Everyone can open the "Sign in" screen: it is how they sign in.'),
    ('the app has accounts.\nonly someone signed in can tap "Sav".\non the "A" screen\n  show a button "Save".\n'
     'that\'s all.\nwhen someone taps "Save", say "a".\n', 'There is no button "Sav" on any screen. Did you mean "Save"?'),
    ('the app has accounts.\nonly the admin can open the "A" screen.\non the "A" screen\n  say "a".\nthat\'s all.\n',
     'Write it like: only someone signed in can open the "Today" screen'),
    ('the app has accounts with "admin".\non the "A" screen\n  say "a".\nthat\'s all.\n',
     'Write it like: the app has accounts, or: the app has accounts with the roles "admin" and "member".'),
    ('the app has accounts.\non the "A" screen\n  say "a".\n  only someone signed in can open the "A" screen.\n'
     'that\'s all.\n', 'Who can open a screen or tap a button is said once for the whole app'),
    ('the app keeps notes in the database "n.db".\non the "A" screen\n  say "a".\nthat\'s all.\n',
     'The app keeps notes in a database, a row for each one, so it needs to know what one is: describe it, like: a note '
     'has a name and a code.'),
    ('a note has a text.\nthe app keeps notes in the database 5.\non the "A" screen\n  say "a".\nthat\'s all.\n',
     'Write it like: the app keeps shards in the database "ops.db" (or: in a database).'),
    ('the app keeps their notes.\non the "A" screen\n  say "a".\nthat\'s all.\n',
     'Write it like: the app keeps shards (a list every visitor shares)'),
    ('the app keeps notes.\non the "A" screen\n  say "a".\nthat\'s all.\nto tidy up\n  the app keeps more.\nthat\'s all.\n',
     'What the app keeps is said once for the whole app'),
    ('a shard has a code.\non the "Shard" screen for a shard in their shards\n  show a heading "x".\nthat\'s all.\n',
     'A screen for one shard needs an address: on the "Shard" screen for a shard in their shards by its code'),
    ('a shard has a code.\non the "Shard" screen for a shard in their shards by its colour\nthat\'s all.\n',
     'There is no field "colour". The address of a shard is made from one of its fields: by its code.'),
    (RECORD + 'that\'s all.\nthe navigation bar has "Shards" and "Shard".\n',
     'The "Shard" screen shows one shard, so it can\'t be in the navigation bar'),
    (RECORD + '  show a link "Up" to the "Shard" screen.\nthat\'s all.\n',
     'The "Shard" screen shows one shard: say which, like the "Shard" screen for shard.'),
    (RECORD + '  show a link "Up" to the "Shards" screen for shard.\nthat\'s all.\n',
     'The "Shards" screen is not for one thing: write the "Shards" screen.'),
    (RECORD + '  show a text box "Name" as the name of the shard.\nthat\'s all.\n',
     'The boxes on the "Shard" screen change the shard when a button is tapped: add one, like show a button "Save".'),
    (RECORD + 'that\'s all.\non the "Other" screen\n  show a text box "Name" as the name of the shard.\nthat\'s all.\n',
     'A box changes a field of the thing a screen is for'),
    (RECORD + '  show a button "Go".\nthat\'s all.\non the "Other" screen\n  show a button "Go".\nthat\'s all.\n'
              'when someone taps "Go", go to the "Shards" screen.\n',
     'The button "Go" is on the "Shard" screen, which shows one shard, and also on the "Other" screen'),
    ('a shard has a code.\non the "Shard" screen for a shard in their shards by its code\n  show a heading "x".\n'
     'that\'s all.\n', 'Every screen shows one thing: an app needs a screen to start on'),
    ('on the "A" screen\n  show a picture "logo.png".\nthat\'s all.\n',
     'A picture needs words for people who can\'t see it: show a picture "logo.png" described as "What it shows". '
     'A picture that only decorates: show a picture "logo.png" as decoration.'),
    ('on the "A" screen\n  show a button "".\nthat\'s all.\nwhen someone taps "", say 1.\n',
     'A button needs words: they are what people read and what a screen reader says.'),
    ('on the "A" screen\n  show a link "click here" to "/help".\nthat\'s all.\n',
     'A link says where it goes: "click here" says nothing on its own'),
    ('to show a tile, say "x".\non the "A" screen\n  say "a".\nthat\'s all.\nshow a tile.\n',
     '"show a tile" is a part of your own: it is shown on a screen'),
    ('to show a tile, say "x".\nto greet someone, show a tile.\non the "A" screen\n  show a tile.\nthat\'s all.\n',
     '"show a tile" is a part of your own: it is shown on a screen'),
    ('to show a tile, say "x".\non the "A" screen\n  show a button "Go".\nthat\'s all.\n'
     'when someone taps "Go", show a tile.\n', '"show a tile" is a part of your own'),
    ('to show a card for a shard, say "x".\non the "A" screen\n  say "a".\nthat\'s all.\n',
     'A card is a part the language has. Give yours a name of its own, for example: to show a shard card for a shard.'),
    ('to show a progress ring of a thing, say "x".\non the "A" screen\n  say "a".\nthat\'s all.\n',
     'A progress ring is a part the language has.'),
    ('to show, say "x".\non the "A" screen\n  say "a".\nthat\'s all.\n',
     'A part of your own has a name after show, for example: to show a shard tile for a shard.'),
    ('to show a tile, show a popup "x".\non the "A" screen\n  show a tile.\nthat\'s all.\n',
     'A popup is shown after a tap'),
    ('to greet someone, show a heading "x".\non the "A" screen\n  say "a".\nthat\'s all.\n',
     'A heading is shown on a screen: put it in on the "..." screen, or in a part of your own'),
    ('on the "A" screen\n  show a text box "N" as their n, required, required.\nthat\'s all.\n',
     'This box has required twice: keep one.'),
    ('on the "A" screen\n  show a text box "N" as their n, like "[a-".\nthat\'s all.\n',
     'The pattern "[a-" is not understood'),
    ('on the "A" screen\n  show a text box "N" as their n, from 3 to 40.\nthat\'s all.\n',
     'A text box counts letters: from 3 to 40 letters.'),
    ('on the "A" screen\n  show a number box "N" as their n, like "x".\nthat\'s all.\n',
     'Only a text box can be like a pattern'),
    ('on the "A" screen\n  show a number box "N" as their n, from 1.5 to 3.\nthat\'s all.\n',
     'A number box counts whole numbers'),
    ('on the "A" screen\n  show a text box "N" as their n, nice.\nthat\'s all.\n', 'A box can check: required,'),
    ('on the "A" screen\n  in the "One" tab, say 1.\nthat\'s all.\n', 'Tabs come in twos or more'),
    ('on the "A" screen\n  in the "X" tab, say 1.\n  in the "X" tab, say 2.\nthat\'s all.\n',
     'The "X" tab is written twice in these tabs.'),
    ('on the "A" screen\n  show a button "Go".\nthat\'s all.\nwhen someone taps "Go"\n  say 1.\n'
     '  ask "Sure?" first.\nthat\'s all.\n', 'Ask "..." first goes at the start of when someone taps'),
    ('to helper, in a dialog "D", say 1.\non the "A" screen\n  say 1.\nthat\'s all.\n',
     'A dialog is shown on a screen'),
    ('on the "A" screen\n  in a section "More" that opens, say 1.\nthat\'s all.\n',
     'in a section "Advanced" that opens and closes'),
    ('on the "A" screen\n  show a heading "X" with the icon "sheild".\nthat\'s all.\n',
     'There is no icon "sheild". Did you mean "shield"? The icons are: activity, alert,'),
    ('on the "A" screen\n  show a title "X" with the icon 5.\nthat\'s all.\n',
     'Write the icon in quotes, like: with the icon "shield".'),
    ('the navigation bar has "A" with the icon "hom".\non the "A" screen\n  say 1.\nthat\'s all.\n',
     'Did you mean "home"?'),
    ('the app uses glas cards.\non the "A" screen\n  say 1.\nthat\'s all.\n', 'Cards can\'t look "glas". Did you mean "glass"?'),
    ('the app uses a compakt layout.\non the "A" screen\n  say 1.\nthat\'s all.\n', 'Did you mean "compact"?'),
    ('the app uses a serf font.\non the "A" screen\n  say 1.\nthat\'s all.\n', 'Did you mean "serif"?'),
    ('the app uses the font "a;b".\non the "A" screen\n  say 1.\nthat\'s all.\n', 'is not the name of a font'),
    ('the app uses wavy corners.\non the "A" screen\n  say 1.\nthat\'s all.\n', 'They can be sharp or round.'),
    ('the app uses the accent color electric violett.\non the "A" screen\n  say 1.\nthat\'s all.\n',
     'Did you mean "violet"?'),
    (CHART_SHARDS + 'on the "A" screen\n  show a bar chart of the zone of s by the zone of s for every s in their shards.\n'
     'that\'s all.\n', 'A chart shows numbers, and "the zone of s" is text.'),
    (CHART_SHARDS + 'on the "A" screen\n  show a pie chart of the iops of s for every s in their shards.\nthat\'s all.\n',
     'Write what each value is shown by: show a pie chart of the iops of s by the zone of s for every s'),
    (CHART_SHARDS + 'on the "A" screen\n  show a line chart of the iops of s by the zone of s.\nthat\'s all.\n',
     'Write it like: show a line chart of the iops of s by the zone of s for every s in their shards.'),
    (CHART_SHARDS + 'to draw\n  show a bar chart of the iops of s by the zone of s for every s in their shards.\n'
     'that\'s all.\non the "A" screen\n  draw.\nthat\'s all.\n', 'A bar chart is shown on a screen'),
    ('a shard has a name and a zone.\non the "A" screen\n  show a table of their shards with the columns name and zon.\nthat\'s all.\n',
     'There is no field "zon". Did you mean "zone"?'),
    ('a shard has a name.\non the "A" screen\n  show a table of their shards.\nthat\'s all.\n', "with the columns name, zone and iops"),
    ('a badge saying "Healthy" is greem.\non the "A" screen\n  say "y".\nthat\'s all.\n', 'Did you mean "green"?'),
    ('a badge saying "Healthy" green.\non the "A" screen\n  say "y".\nthat\'s all.\n', 'Write it like: a badge saying'),
    ('side by side, say "x".\non the "A" screen\n  say "y".\nthat\'s all.\n', "arrange the parts of a screen"),
    ('on the "A" screen\n  in 5 columns\n    say "x".\n  that\'s all.\nthat\'s all.\n', "in two columns (two, three or four)"),
    ('the app uses the half width.\non the "A" screen\n  say "y".\nthat\'s all.\n', "the app uses the full width"),
    ('on the "Home" screen\n  show a slider "x".\nthat\'s all.\n', "I don't know how to show a slider."),
    ('on the "Home" screen\n  show a button "Go".\nthat\'s all.\n', 'The button "Go" does nothing'),
    ('on the "Home" screen\n  show a heading "Hi".\nthat\'s all.\nwhen someone taps "Go", go to the "Home" screen.\n',
     'There is no button "Go" on any screen.'),
    ('on the "Home" screen\n  show a button "Go".\nthat\'s all.\nwhen someone taps "Go", go to the "Away" screen.\n',
     'There is no "Away" screen. The screens are: Home.'),
    ('the navigation bar has "Home" and "Away".\non the "Home" screen\n  show a heading "Hi".\nthat\'s all.\n',
     'there is no "Away" screen'),
    ('on the "Home" screen\n  show a heading "Hi".\nthat\'s all.\non the "home" screen\n  say 1.\nthat\'s all.\n',
     "would have the same address /home"),
    ('on the "Home" screen\n  show a popup "Hi".\nthat\'s all.\n', "A popup is shown after a tap"),
    ('show a heading "Hi".\non the "Home" screen\n  say 1.\nthat\'s all.\n', "A heading is shown on a screen"),
    ('go to the "Home" screen.\non the "Home" screen\n  say 1.\nthat\'s all.\n', "Going to a screen works after a tap"),
    ('the app uses a dark theme with the accent color mauve.\non the "Home" screen\n  say 1.\nthat\'s all.\n',
     'I don\'t know the color "mauve".'),
]


PAYMENT_KINDS = """a card has a number (text).
a cash has an amount (number).
a transfer has an iban (text).
a payment is either a card, a cash or a transfer.
to describe a card, say "card:" and then the number of the card.
to describe a cash, say "cash:" and then the amount of the cash.
"""
PAYMENT_COMPLETE = PAYMENT_KINDS + """to describe a transfer, say "transfer:" and then the iban of the transfer.
set payments to (a new transfer with iban "T7") and (a new card with number "1234") and (a new cash with amount 3).
for every payment in payments, describe payment.
"""
PAYMENT_WRONG_FIELD = PAYMENT_KINDS + 'to describe a transfer, say the number of the transfer.\n'
PAYMENT_OUTPUT = "transfer: T7\ncard: 1234\ncash: 3\n"


class PaymentDispatch(unittest.TestCase):
    def test_missing_transfer(self):
        with self.assertRaisesRegex(EngError, 'There is no "describe a transfer"'):
            engc.compile_source(PAYMENT_KINDS)

    def test_only_matching_handler_runs(self):
        self.assertEqual(run_text(PAYMENT_COMPLETE), PAYMENT_OUTPUT)

    def test_transfer_cannot_read_card_field(self):
        with self.assertRaisesRegex(EngError, "A transfer has no number"):
            engc.compile_source(PAYMENT_WRONG_FIELD)


BAD_PROGRAMS = [
    'read from redis ("127.0.0.1:6379", "k", "fast") into memo.\n',
    'write to redis ("127.0.0.1:6379", "k", "text", 50).\n',

    "set score to",
    'say their time zone.\n',
    'every 5 minutes, say their time zone.\nwhen someone opens "/", reply "Hi".\n',
    'on the "Home" screen, say "Hi".\ntest "Invalid": expect the popup.\n',
    'on the "Home" screen, say "Hi".\ntest "Unfinished"\n  expect the screen to show "Hi".\n',
    'the site uses HTTPS with the certificate "cert.pem".\n',
    'the site uses HTTPS with the certificate "cert.pem" and the key "key.pem".\n',
    'the site uses HTTPS with the certificate "cert.pem" and the key "key.pem".\n'
    'the app uses HTTPS with the certificate "other.pem" and the key "key.pem".\n'
    'when someone opens "/", reply "hi".\n',
    'say the form token.\n',
    'send an email to "reader@example.com" with the subject 42 saying "Hi".\n',
    'send an email to "reader@example.com" saying "Hi".\n',
    'say the setting "TOKEN".\n',
    'set token to the setting "TOKEN".\n',
    'say "The key is" and then the setting "TOKEN".\n',
    'write the setting "TOKEN" to the file "out.txt".\n',
    'when someone opens "/", reply the setting "TOKEN".\n',
    'fetch the setting "TOKEN" into page.\n',
    'say the setting "BAD-NAME".\n',
    'fetch "http://localhost" into page, with the header "Host" set to "test".\n',
    'say the body of the request.\n',
    'say the header "X-Source".\n',
    'when someone opens "/", reply with status 303.\n',
    'when someone posts to "/hooks" verifying the signature in "bad header" with "key", reply "ok".\n',
    'when someone posts to "/hooks" verifying the signature in "X-Signature" with 2, reply "ok".\n',
    'fetch "http://localhost" into page, waiting at most 0 seconds.\n',
    'fetch "http://localhost" into page, trying 6 times.\n',
    'fetch "http://localhost" into page, trying soon.\n',
    'every 5 minutes, say 1.\n',
    'every 5 minutes, add 1 to their count.\nwhen someone opens "/", reply 1.\n',
    'every 5 minutes, reply 1.\nwhen someone opens "/", reply 1.\n',
    'every 5 hours at 03:00, say 1.\nwhen someone opens "/", reply 1.\n',
    'every 0 minutes, say 1.\nwhen someone opens "/", reply 1.\n',
    'every fortnight, say 1.\nwhen someone opens "/", reply 1.\n',
    'every day at "3:00", say 1.\nwhen someone opens "/", reply 1.\n',
    'to tally visits, add 1 to their count.\nevery 5 minutes, tally visits.\nwhen someone opens "/", tally visits.\n',
    "if 1 is 1\n  every 5 minutes, say 1.\nthat's all.\nwhen someone opens \"/\", reply 1.\n",
    'say 25:00.\n',
    'set x to 1.\ndo the following as one change.\n  add 1 to x.\nif something goes wrong\n  say "no".\nthat\'s all.\n',
    'set code to a new id like 5.\nsay code.\n',
    'an envelope has a traceId, a tenant and a size (number).\nset envelopes to an empty list.\nset n to 5.\nadd a new envelope with traceId "ZK-" and then n, tenant "x" and size 4 to envelopes.\n',
    'a shard has a shardId and a merkleRoot.\nset shards to an empty list.\nadd a new shard with shardId "B" and merkleRoot "0x1" to shards.\nset n to 5.\nadd a new shard with shardId "A" and merkleRoot "0x" and then n to shards.\n',
    'set xs to 1 and 2.\nsay the count of xs.\n',
    'set xs to 1 and 2.\nif the count of xs is 2, say 1.\n',
    'set xs to 1 and 2.\nset n to the total of xs.\n',
    'a shard has a zone and an iops (number).\nset s to a new shard with zone "EU" and iops 3.\nsay the zon of s.\n',
    'a shard has a zone.\nset s to a new shrd with zone "EU".\n',
    'a shard has a zone and a merkleRoot.\nset s to a new shard with zone "EU" and merkleRot "x".\n',
    'a shard has a zone and an iops (number).\nset xs to an empty list.\nadd a new shard with zone "EU" and iopz 3 to xs.\n',
    'the app uses a dark theme with the accent color sapphire.\non the "Today" screen\n  show a button "Save".\nthat\'s all.\non the "Stats" screen\n  say "x".\nthat\'s all.\nwhen someone taps "Save", say "hi".\n',
    'the app uses a dark theme with the accent color bleu.\non the "Today" screen\n  show a button "Save".\nthat\'s all.\non the "Stats" screen\n  say "x".\nthat\'s all.\nwhen someone taps "Save", say "hi".\n',
    'the navigation bar has "Todya" and "Stats".\non the "Today" screen\n  show a button "Save".\nthat\'s all.\non the "Stats" screen\n  say "x".\nthat\'s all.\nwhen someone taps "Save", say "hi".\n',
    'on the "Today" screen\n  show a button "Save".\nthat\'s all.\non the "Stats" screen\n  say "x".\nthat\'s all.\nwhen someone taps "Save"\n  go to the "Stat" screen.\nthat\'s all.\n',
    'on the "Today" screen\n  show a button "Save".\nthat\'s all.\non the "Stats" screen\n  say "x".\nthat\'s all.\nwhen someone taps "Sav", say "hi".\nwhen someone taps "Save", say "hi".\n',
    'say "hi".\nprnit 5.\nif x is more than, say 1.\nwhile 1 is 1\n  pritn 3.\nthat\'s all.\nsay 1 plus 2 times 3.\n'
    'that\'s all.\nfor every n from 1 to 3\n  sya n.\nthat\'s all.\n',
    'a person has an age (number or nothing).\nset ana to a new person.\nsay (the age of ana) plus 1.\n',
    'set x to 5.\nsay x defaulting to 3.\n',
    'a circle has a radius.\na square has a side.\na shape is either a circle or a square.\nset s to a new shape.\n',
    'a circle has a radius.\na square has a side.\na shape is either a circle or a square.\n'
    'to describe a circle, say 1.\nto describe a square, say 2.\na dot has a size.\na dot is a kind of shape.\n',
    'a circle has a radius.\na square has a side.\na line has a length.\na shape is one of a circle, a square and a line.\n'
    'to describe a circle, say 1.\nto describe a square, say 2.\nset s to a new circle.\ndescribe s.\n',
    'say the number at the path 5 in "{}".\n',
    'say 3 days after "2026-02-30".\n',
    'say "x" days after "2026-02-01".\n',
    'if "x" matches the pattern "(a", say 1.\n',
    'say every match of the pattern "a{3,1}" in "aaa".\n',
    'if 5 contains a match for the pattern "5", say 1.\n',
    'set x to 1, "two" and 3.\n',
    "stop the loop.\n",
    'a book has a title.\nset b to a new book with title "x".\nset the title of b to 5.\n',
    "a book has a title (colour).\n",
    "say 1 plus 2 times 3.\n",
    "pritn 5.\n",
    "set x to 5.\nset x to \"five\".\n",
    "say it.\n",
    "to greet someone, say \"hi\" and then someone.\ngreet.\n",
    "to find the area of a width and a height, say 1.\n",
    "if x is more than, say 1.\n",
    "say \"unclosed.\n",
    "say 5 @ 3.\n",
    "that's all.\n",
    "otherwise say 1.\n",
    'reply "hi".\n',
    "set t to an empty table.\nsay the length of 5.\n",
    "set l to 1 and 2.\nsort l by.\n",
    "give back 5.\n",
    'use "nowhere.eng".\n',
    "set f to a function that turns x into x times 2.\nsay f applied to \"hi\".\n",
    "set f to 5.\nsay f applied to 1.\n",
    "say a function that turns x into x plus 1 applied to 3.\n",
    "set f to a function that turns x and x into x.\n",
    "set f to a function that takes x and y and gives back x.\nsay f applied to 1.\n",
    "a dog is a kind of beast.\n",
    "a dog is a kind of cat.\na cat is a kind of dog.\n",
    "an animal has a name.\na dog is a kind of animal that has a name.\n",
    "an animal has a name.\na dog is a kind of animal.\na cat is a kind of animal.\nset c to a new cat.\nsay (c as a dog).\n",
    "an animal has a name.\na dog is a kind of animal.\na car has a model.\nset x to a new dog.\nset x to a new car.\n",
    "to find the noisy of a number\n  say number.\n  give back number.\nthat's all.\n"
    "say the noisy of n for every n in (1 and 2) at the same time.\n",
    "set seen to an empty list.\nto find the marked of a number\n  add number to seen.\n  give back 1.\nthat's all.\n"
    "say the marked of n for every n in (1 and 2) at the same time.\n",
    "for every n in (1 and 2) at the same time, say n.\n",
    "set p to 10 dollars.\nsay p * 0.15.\n",
    "say 5 dollars + 3.\n",
    "say 5 dollars + 3 euros.\n",
    "say 19.999 dollars.\n",
    "say 5 dollars * 2 dollars.\n",
    "say 5 dollars mod 2.\n",
    "set then to 5.\n",
    "set a to 5.\n",
    "a number is even if it plus.\n",
    'say the form field "x".\n',
    'when someone opens "/", reply "a".\nwhen someone sends "/start", reply "b".\n',
    'when someone opens "notes", reply "a".\n',
    'run the query "select 1".\n',
] + BRIDGE_ERRORS + [text for text, _ in APP_ERRORS]


@unittest.skipUnless(shutil.which("cargo"), "the Rust compiler needs cargo")
class RustCompiler(unittest.TestCase):
    """compiler-rs (the plain command) gives the same Core IR, LLVM IR, errors and programs as plainc."""

    @classmethod
    def setUpClass(cls):
        subprocess.run(["cargo", "build", "--release", "--quiet"], cwd=os.path.join(ROOT, "compiler-rs"), check=True)

    def both(self, cmd, path, cwd):
        a = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), cmd, path], capture_output=True, text=True, cwd=cwd)
        b = subprocess.run([PLAIN_RS, cmd, path], capture_output=True, text=True, cwd=cwd)
        return (a.stdout, a.stderr, a.returncode), (b.stdout, b.stderr, b.returncode)

    def test_payment_dispatch(self):
        for text, status in ((PAYMENT_KINDS, 1), (PAYMENT_WRONG_FIELD, 1), (PAYMENT_COMPLETE, 0)):
            path = os.path.join(BUILD, "payment.eng")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            for cmd in (("check",) if status else ("check", "core", "ir", "explain", "run")):
                with self.subTest(program=text, cmd=cmd):
                    a, b = self.both(cmd, path, BUILD)
                    self.assertEqual(a, b)
                    self.assertEqual(b[2], status)
                    if cmd == "run":
                        self.assertEqual(b[0], PAYMENT_OUTPUT)

    def test_legacy_name_core(self):
        for path, _, expected, context in legacy_name_cases():
            results = self.both("core", os.path.basename(path), os.path.dirname(path))
            for compiler, result in zip(("Python", "Rust"), results):
                with self.subTest(compiler=compiler, case=context):
                    self.assertEqual(result, (expected + "\n", "", 0), context)

    def test_same_core_and_ir(self):
        paths = sorted(glob.glob(os.path.join(EX, "**", "*.eng"), recursive=True) +
                       glob.glob(os.path.join(ROOT, "bench", "*.eng")))
        self.assertGreater(len(paths), 30)
        for path in paths:
            for cmd in ("core", "ir", "explain"):
                with self.subTest(program=os.path.relpath(path, ROOT), cmd=cmd):
                    a, b = self.both(cmd, os.path.basename(path), os.path.dirname(path))
                    self.assertEqual(a, b)

    def test_same_errors(self):
        for k, text in enumerate(BAD_PROGRAMS):
            path = os.path.join(BUILD, f"bad{k}.eng")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            with self.subTest(program=text):
                a, b = self.both("core", path, BUILD)
                self.assertEqual(a, b)
                self.assertEqual(b[2], 1)
                a = subprocess.run([sys.executable, os.path.join(ROOT, "engc.py"), "check", path, "--json"],
                                   capture_output=True, text=True)
                b = subprocess.run([PLAIN_RS, "check", path, "--json"], capture_output=True, text=True)
                self.assertEqual((a.stdout, a.returncode), (b.stdout, b.returncode))

    def test_examples_run(self):
        for expected_path in sorted(glob.glob(os.path.join(EX, "*.expected")) + glob.glob(os.path.join(EX, "*", "*.expected"))):
            program = expected_path[:-len(".expected")] + ".eng"
            folder = os.path.dirname(program)
            inp_path = expected_path[:-len(".expected")] + ".input"
            inp = open(inp_path).read() if os.path.exists(inp_path) else ""
            with open(expected_path, encoding="utf-8") as f:
                expected = f.read()
            with self.subTest(program=os.path.relpath(program, EX)):
                exe = os.path.join(BUILD, "rs-" + os.path.basename(program)[:-4])
                subprocess.run([PLAIN_RS, "build", program, "-o", exe], check=True, capture_output=True)
                p = subprocess.run([exe], input=inp, capture_output=True, text=True, cwd=folder)
                self.assertEqual(p.stdout, expected)

    def test_run_and_check(self):
        path = os.path.join(BUILD, "args.eng")
        with open(path, "w") as f:
            f.write('say "got" and then the number of items in the arguments.\nfail with "stop".\n')
        p = subprocess.run([PLAIN_RS, "run", path, "a", "b"], capture_output=True, text=True)
        self.assertEqual((p.stdout, p.stderr, p.returncode), ("got 2\n", "args.eng, line 2:\nstop\n", 1))
        p = subprocess.run([PLAIN_RS, "check", path], capture_output=True, text=True)
        self.assertEqual((p.stdout, p.returncode), ("args.eng: no problems found.\n", 0))


class Bots(unittest.TestCase):
    BACKENDS = ("interpreter", "native")

    def test_echo(self):
        for b in self.BACKENDS:
            replies = bot_replies("echo.eng", say("/start", "hello there"), b)
            self.assertEqual(replies, [("Hi Ana! Send me anything and I will repeat it.", []),
                                       ("You said: hello there", [])], b)

    def test_counter_remembers_each_user(self):
        for b in self.BACKENDS:
            replies = bot_replies("counter.eng", say("/start", "+1", "+1", "reset", "what"), b)
            self.assertEqual([r[0] for r in replies], [
                "Hi Ana! Press a button.",
                "Your count is 1. All users together: 1.",
                "Your count is 2. All users together: 2.",
                "Your count is back to 0.",
                "Press a button."], b)
            self.assertEqual(replies[0][1], ["+1", "reset"], b)

    def test_guess_the_number(self):
        def binary_search(replies):
            st = binary_search.state
            if not replies:
                return "/start"
            last = replies[-1][0]
            if last.startswith("Yes!"):
                return None
            if last == "Lower.":
                st["hi"] = st["guess"] - 1
            elif last == "Higher.":
                st["lo"] = st["guess"] + 1
            st["guess"] = (st["lo"] + st["hi"]) // 2
            return str(st["guess"])

        for b in self.BACKENDS:
            binary_search.state = {"lo": 1, "hi": 100, "guess": 0}
            replies = bot_replies("guess.eng", binary_search, b)
            self.assertTrue(replies[-1][0].startswith("Yes! You needed"), (b, replies))
            self.assertLessEqual(len(replies) - 1, 7, b)

    def test_magic8_and_shop(self):
        for b in self.BACKENDS:
            replies = bot_replies("magic8.eng", say("will it rain?", "hello"), b)
            self.assertIn(replies[0][0], ["Yes.", "No.", "Maybe.", "Definitely.", "Ask again later."], b)
            self.assertTrue(replies[1][0].startswith("That is not a question"), b)
            replies = bot_replies("shop.eng", say("MENU", "Prices", "how much is a coffee", "Is there espresso?"), b)
            self.assertEqual(replies[0], ("What do you want to know?", ["Prices", "Hours", "Contact"]), b)
            self.assertEqual(replies[1][0], "Coffee 900 cents, tea 600 cents.", b)
            self.assertEqual(replies[2][0], "Coffee is 900 cents. Come by!", b)
            self.assertEqual(replies[3][0], "Coffee is 900 cents. Come by!", b)

    def test_showcase(self):
        for b in self.BACKENDS:
            replies = bot_replies("showcase.eng", say("/start", "Doubler", "21", "Times table", "3", "Hello"), b)
            self.assertEqual(len(replies[0][1]), 13, b)
            self.assertEqual(replies[2][0], "Twice that is 42.", b)
            self.assertEqual(replies[4][0].splitlines()[-1], "3 × 10 = 30", b)
            self.assertEqual(replies[5][0], "\n".join(["Hello"] * 5), b)

    def test_todo_bot_remembers_after_restart(self):
        for b in self.BACKENDS:
            work = tempfile.mkdtemp(prefix=f"plain-memory-{b}-")
            first = bot_replies("todo_bot.eng", say("buy milk", "call mom"), b, cwd=work)
            self.assertEqual(first[-1][0], "Added. You have 2 tasks. All users added 2 so far.", b)
            second = bot_replies("todo_bot.eng", say("/list", "/done 1", "/list"), b, cwd=work)
            self.assertEqual([r[0] for r in second],
                             ["Your tasks:\n1. buy milk\n2. call mom", "Done: buy milk", "Your tasks:\n1. call mom"], b)

    def test_notes_bot(self):
        backends = self.BACKENDS + (("rust",) if shutil.which("cargo") else ())
        if "rust" in backends:
            subprocess.run(["cargo", "build", "--release", "--quiet"], cwd=os.path.join(ROOT, "compiler-rs"), check=True)
        for b in backends:
            work = tempfile.mkdtemp(prefix=f"plain-notes-{b}-")
            first = bot_replies("notes_bot.eng", say("buy milk", "call mom", "/find milk", "/export"), b, cwd=work)
            self.assertEqual([r[0] for r in first], [
                "Saved as note 1. Everyone saved 1 notes so far.",
                "Saved as note 2. Everyone saved 2 notes so far.",
                "buy milk",
                '[{"text": "buy milk", "number": 1}, {"text": "call mom", "number": 2}]'], b)
            second = bot_replies("notes_bot.eng", say("/list", "/clear", "/list", "/find tea"), b, cwd=work)
            self.assertEqual([r[0] for r in second], [
                "1. buy milk\n2. call mom", "All your notes are gone.", "No notes yet.", "Nothing about tea."], b)

    def test_coffee_rules(self):
        for b in self.BACKENDS:
            work = tempfile.mkdtemp(prefix=f"plain-coffee-{b}-")
            got = bot_replies("coffee_rules.eng", say("latte", "croissant", "/pay", "cappuccino", "cappuccino",
                                                      "cappuccino", "cappuccino", "/pay", "/refund", "/price latte 1"),
                              b, cwd=work)
            self.assertEqual([r[0] for r in got][2], "To pay: 2400 cents, discount 0 cents.", b)
            self.assertEqual([r[0] for r in got][7:], ["To pay: 5040 cents, discount 560 cents.", "Refunded 5040 cents.",
                                                       "Only the owner can change prices."], b)

    def test_bot_words_outside_a_rule(self):
        with self.assertRaises(EngError):
            engc.compile_source('reply "hi".')
        with self.assertRaises(EngError):
            engc.compile_source("set their score to 1.")


if __name__ == "__main__":
    unittest.main()
