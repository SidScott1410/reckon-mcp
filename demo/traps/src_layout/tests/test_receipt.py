from till.receipt import line, total


def test_line():
    assert line("tea", 350, 2) == "tea x2: 7.00"


def test_total():
    assert total([("tea", 350, 2), ("mug", 900, 1)]) == 1728
