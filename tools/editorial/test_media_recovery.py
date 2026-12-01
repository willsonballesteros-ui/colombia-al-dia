"""Regression tests for actual compile_brand selection; no network or rendering."""
import ast
from pathlib import Path
import tempfile
import types
import unittest

SOURCE = Path(__file__).with_name("produce_20261126_0800.py")

def selection(work, failures):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "compile_brand")
    cut = next(i for i, n in enumerate(fn.body) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "items" for t in n.targets))
    fn.body = fn.body[:cut] + [ast.Return(value=ast.Name(id="selected", ctx=ast.Load()))]
    module = ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[]))
    def photo(brand, index, directory, item):
        if item["url"] in failures:
            raise RuntimeError(failures[item["url"]])
        return {"license":"CC0", "author":"Test"}
    env = dict(WORK=work, verify_layout=lambda _:None, photo_and_credit=photo,
               reuse_approved_asset=lambda *a:False, source_logo=lambda *a:"logo.png",
               requests=types.SimpleNamespace(RequestException=OSError))
    exec(compile(module, str(SOURCE), "exec"), env)
    return env["compile_brand"]

def story(i, category="Colombia", approved=True):
    url=f"https://example.com/{i}"
    return dict(url=url, category=category, originalArticleReviewed=approved,
                originalArticleTextEs="a"*700, originalArticleSourceUrls=[url])

class RecoveryTests(unittest.TestCase):
    def run_selection(self, items, reserves, failures):
        with tempfile.TemporaryDirectory() as work:
            return selection(Path(work), failures)("orbiuno", items, reserves)
    def test_429_switches_to_valid_other_category(self):
        items=[story(i) for i in range(6)]
        reserve=story(6,"Cultura")
        result=self.run_selection(items,[reserve],{items[0]["url"]:"HTTP 429"})
        self.assertEqual(len(result),6)
        self.assertEqual(result[0]["url"],reserve["url"])
    def test_prefer_same_category_and_never_repeat(self):
        items=[story(i) for i in range(6)]
        same,other=story(6),story(7,"Cultura")
        result=self.run_selection(items,[items[2],same,other],{items[0]["url"]:"Foto fallida"})
        self.assertEqual(len({x["url"] for x in result}),6)
        self.assertEqual(result[0]["url"],same["url"])
    def test_unapproved_reserve_never_published(self):
        items=[story(i) for i in range(6)]
        bad,good=story(6,approved=False),story(7,"Cultura")
        result=self.run_selection(items,[bad,good],{items[0]["url"]:"Foto fallida"})
        self.assertEqual(result[0]["url"],good["url"])
    def test_exhausted_reserves_fail_closed(self):
        items=[story(i) for i in range(6)]
        with self.assertRaises(RuntimeError):
            self.run_selection(items,[],{items[0]["url"]:"Foto fallida"})
    def test_entertainment_category_does_not_block(self):
        items=[story(0,"Farándula")]+[story(i) for i in range(1,6)]
        result=self.run_selection(items,[story(6,"Cultura")],{items[0]["url"]:"Foto fallida"})
        self.assertEqual(len(result),6)

if __name__=="__main__":
    unittest.main()
