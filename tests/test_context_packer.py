"""The packet a worker gets, and the diff that comes back."""
import subprocess

import pytest

from reckon_mcp.context_packer import Repo, changes, pack, semantic_diff, symbols
from reckon_mcp.testruns import TestRun


@pytest.fixture
def repo(tmp_path):
    def make(**files):
        for name, text in files.items():
            f = tmp_path / name.replace("__", "/").replace("_DOT_", ".")
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
        return tmp_path
    return make


CART = '''"""Shopping."""
from shop.tax import rate


class Cart:
    """Items and their prices."""

    def __init__(self, items: list[int]):
        self.items = items

    @property
    def total(self) -> int:
        """The sum, with tax."""
        return sum(self.items)

    def unrelated(self):
        pass
'''
TEST = '''import pytest
from shop import Cart


@pytest.fixture
def cart():
    return Cart([100])


def test_total(cart):
    assert cart.total == 110
'''
OUT = '''=================================== FAILURES ===================================
__________________________________ test_total __________________________________

    def test_total(cart):
>       assert cart.total == 110
E       assert 100 == 110

tests/test_cart.py:11: AssertionError
=========================== short test summary info ============================
FAILED tests/test_cart.py::test_total - assert 100 == 110
1 failed in 0.01s
'''
SHOP = {"shop__cart_DOT_py": CART, "shop____init___DOT_py": "", "tests__test_cart_DOT_py": TEST,
        "shop__tax_DOT_py": "def rate():\n    return 10\n", "_DOT_env": "KEY=hunter2hunter2\n"}


@pytest.fixture
def shop(repo):
    root = repo(**{k: v for k, v in SHOP.items() if "____" not in k})
    (root / "shop/__init__.py").write_text("from .cart import Cart\n")
    return root


def packed(root, *a, **k):
    run = TestRun.read(["pytest"], False, OUT)
    return pack(root, *a, verify="pytest tests/test_cart.py", output=OUT, failing=run.failed, **k)


def test_one_sentence_becomes_a_self_contained_packet(shop):
    p = packed(shop, "Make test_total pass.", files=["shop/cart.py"], request="Tax is missing from the cart total.")
    for part in ("Make test_total pass.", "Tax is missing from the cart total.", "`pytest tests/test_cart.py`",
                 "assert cart.total == 110", "return Cart([100])",  # the test, and the fixture it uses
                 "E       assert 100 == 110", "tests/test_cart.py:10",
                 "`Cart`: shop/cart.py:5  class Cart",  # followed through shop/__init__.py
                 "L11-14  Cart: @property def total(self) -> int  # The sum, with tax."):
        assert part in p.text, part
    assert "unrelated" not in p.text and p.tests and p.files == ["shop/cart.py"] and not p.left_out
    assert p.text == packed(shop, "Make test_total pass.", files=["shop/cart.py"],
                            request="Tax is missing from the cart total.").text  # the same every time


def test_without_files_it_finds_them_from_the_test(shop):
    p = packed(shop, "Make test_total pass.")
    assert p.files[0] == "shop/cart.py" and "Check before you rely on them" in p.text


def test_nothing_outside_the_repository_and_no_env_file_is_read(shop, tmp_path_factory):
    out = tmp_path_factory.mktemp("elsewhere") / "secret.py"
    out.write_text("def total():\n    '''hunter3'''\n")
    (shop / "link.py").symlink_to(out)
    p = packed(shop, "Make total pass", files=[str(out), "link.py", ".env", "../x.py", "shop/new.py"])
    assert "hunter" not in p.text and "Not there yet, or outside the repository" in p.text


def test_unrelated_failures_are_named_as_such_and_a_long_packet_says_what_it_left_out(shop):
    run = TestRun.read(["pytest"], False, OUT.replace("1 failed", "FAILED tests/test_z.py::test_old - x\n2 failed"))
    p = pack(shop, "Make test_total pass.", None, "pytest", OUT, run.failed, run.failed[:1])
    assert "aren't part of the task. Leave them alone: tests/test_z.py::test_old" in p.text
    short = pack(shop, "Fix it.", ["shop/cart.py"], "pytest", OUT, run.failed, request="word " * 900, limit=2500)
    assert len(short.text) < 2900 and short.left_out and "Cut to keep this short" in short.text


def test_a_file_that_does_not_parse_and_a_folder_without_git_do_no_harm(tmp_path):
    (tmp_path / "a.py").write_text("def broken(:\n")
    p = pack(tmp_path, "Fix the syntax error", ["a.py"], "pytest")
    assert "## a.py (1 lines)" in p.text


@pytest.mark.parametrize("file,text,want", [
    ("a.ts", "// The cart. { not code\nexport class Cart {\n  /** Sum. */\n  total(tax: number): number {\n"
     "    if (tax) { return 1 }\n    return 0;\n  }\n}\n\nexport const add = (a: number, b: number): number => a + b;\n"
     "interface Item {\n  id: string;\n}\nexport async function load(id: string) {\n  return `}${id}`;\n}\n",
     [("class", "Cart", 2, 8), ("method", "Cart.total", 4, 7), ("function", "add", 10, 10), ("type", "Item", 11, 13),
      ("function", "load", 14, 16)]),
    ("a.go", "package a\n\n// Cart holds items.\ntype Cart struct {\n\tItems []int\n}\n\n"
     "func (c *Cart) Total(tax int) (int, error) {\n\treturn 0, nil // }\n}\n\nfunc New() *Cart { return &Cart{} }\n",
     [("type", "Cart", 4, 6), ("method", "Cart.Total", 8, 10), ("function", "New", 12, 12)]),
    ("a.rs", "/// Items.\npub struct Cart { items: Vec<i32> }\n\nimpl Cart {\n    pub fn total<'a>(&'a self) -> i32 {\n"
     "        let c = '{';\n        0\n    }\n}\n\npub(crate) async fn load() {}\n",
     [("type", "Cart", 2, 2), ("class", "Cart", 4, 9), ("method", "Cart.total", 5, 8), ("function", "load", 11, 11)]),
])
def test_declarations_in_other_languages(file, text, want):
    assert [(s.kind, s.name, s.line, s.end) for s in symbols(file, text)] == want


def test_a_failing_test_in_javascript_and_go_is_shown(repo):
    root = repo(**{"src__cart_DOT_ts": "export function total(xs: number[]) {\n  return 0;\n}\n",
                   "src__cart_DOT_test_DOT_ts": "import { total } from './cart';\ntest('adds tax', () => {\n"
                   "  expect(total([1])).toBe(2);\n});\n",
                   "a__b_test_DOT_go": "package a\n\nfunc TestSum(t *testing.T) {\n\tt.Fatal(\"no\")\n}\n"})
    js = TestRun.read(["jest"], False, "  ● cart › adds tax\n\n    Expected: 2\n\nTests:       1 failed, 1 total\n")
    p = pack(root, "Fix it", None, "npx jest src/cart.test.ts", js.output, js.failed)
    assert "expect(total([1])).toBe(2);" in p.text and "Expected: 2" in p.text and p.files == ["src/cart.ts"]
    go = TestRun.read(["go"], False, "--- FAIL: TestSum (0.00s)\n    b_test.go:4: no\nFAIL\nFAIL\tm/a\t0.1s\n")
    p = pack(root, "Fix it", None, "go test ./...", go.output, go.failed)
    assert 't.Fatal("no")' in p.text and "b_test.go:4: no" in p.text


def git(cwd, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout


def test_the_short_diff_keeps_every_changed_line_and_its_place(shop):
    (shop / "package-lock.json").write_text("{}\n")
    git(shop, "add", "-A")
    git(shop, "commit", "-qm", "x")
    (shop / "shop/cart.py").write_text(CART.replace("sum(self.items)", "sum(self.items) + rate()").replace(
        "        pass\n", "        return 1\n"))
    (shop / "package-lock.json").write_text("\n".join("abcdefghij"))
    (shop / "tests/test_cart.py").unlink()
    git(shop, "add", "-A")
    full = git(shop, "diff", "--cached")
    short = semantic_diff(full)

    def moved(d):
        return [x for x in d.splitlines() if x[:1] in "+-" and not x.startswith(("+++", "---")) and len(x) > 2]
    assert moved(short) == [x for x in moved(full) if x not in ("-{}",)] and len(short) < len(full)
    assert "generated file, not shown" in short and "index " not in short and "deleted file" in short
    assert semantic_diff(short) == short and semantic_diff("") == ""
    assert "@@ -13,5 +13,5 @@" in short  # the line numbers still hold
    assert "shop/cart.py +2 -2: Cart.total, Cart.unrelated" in changes(Repo(shop), full)
    # and git can still apply it
    git(shop, "reset", "-q", "--hard")
    one = short[short.index("diff --git a/shop/cart.py"):short.index("diff --git a/tests/")]
    subprocess.run(["git", "apply", "--unidiff-zero", "-"], cwd=shop, input=one.replace(
        "@@", "--- a/shop/cart.py\n+++ b/shop/cart.py\n@@", 1), text=True, check=True)
    assert "+ rate()" in (shop / "shop/cart.py").read_text()
