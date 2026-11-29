import ast
import io
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import requests
from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / 'tools/editorial/produce_20261126_0800.py'


def load_logo_function():
    tree = ast.parse(ENGINE.read_text(encoding='utf-8'))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'source_logo')
    ns = dict(io=io, re=re, requests=requests, Image=Image, ImageOps=ImageOps)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ENGINE), 'exec'), ns)
    return ns['source_logo']


def response(status=200, body=b'', content_type='image/png'):
    r = Mock()
    r.status_code = status
    r.headers = {'Content-Type': content_type}
    r.iter_content.return_value = [body]
    r.__enter__ = Mock(return_value=r)
    r.__exit__ = Mock(return_value=False)
    return r


def png():
    b = io.BytesIO()
    Image.new('RGB', (256, 128), 'red').save(b, 'PNG')
    return b.getvalue()


class LogoRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.logo = load_logo_function()
        self.url = 'https://es.apanews.net/article/'

    def test_primary_success(self):
        with patch('requests.get', return_value=response(body=png())) as get:
            self.assertEqual(self.logo(self.url, self.folder, 0), 'fuente-01.png')
            self.assertEqual(get.call_count, 1)
            with Image.open(self.folder / 'fuente-01.png') as img:
                img.verify()

    def test_404_uses_official_asset(self):
        with patch('requests.get', side_effect=[response(404), response(body=png())]) as get:
            self.assertEqual(self.logo(self.url, self.folder, 2), 'fuente-03.png')
            self.assertIn('LOGO-APA-SPANISH.png', get.call_args.args[0])

    def test_timeout_and_invalid_image_use_second_official_asset(self):
        with patch('requests.get', side_effect=[requests.Timeout(), response(body=b'x'*400), response(body=png())]) as get:
            self.assertEqual(self.logo(self.url, self.folder, 0), 'fuente-01.png')
            self.assertIn('fr.apanews.net', get.call_args.args[0])

    def test_unknown_source_does_not_borrow_logo(self):
        with patch('requests.get', return_value=response(404)) as get:
            self.assertIsNone(self.logo('https://example.org/news', self.folder, 0))
            self.assertEqual(get.call_count, 1)
            self.assertFalse(list(self.folder.iterdir()))

    def test_no_valid_logo_blocks(self):
        with patch('requests.get', return_value=response(body=b'x'*2_000_001)) as get:
            self.assertIsNone(self.logo(self.url, self.folder, 0))
            self.assertEqual(get.call_count, 3)
            self.assertFalse(list(self.folder.iterdir()))


if __name__ == '__main__':
    unittest.main()
