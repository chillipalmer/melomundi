import os
import sys
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import core_identify as I  # noqa: E402


def test_batches_fit_in_an_address_and_lose_nothing():
    names = [f"พระประดิษฐไพเราะ {i}" for i in range(120)] + [f"Name {i}" for i in range(120)]
    b = list(I.title_batches(names))
    assert [t for x in b for t in x] == names
    assert all(len(x) <= 50 and len(urllib.parse.quote_plus("|".join(x))) <= 6000 for x in b)


def test_nothing_and_one_long_title():
    assert list(I.title_batches([])) == []
    assert list(I.title_batches(["ก" * 2000])) == [["ก" * 2000]]
