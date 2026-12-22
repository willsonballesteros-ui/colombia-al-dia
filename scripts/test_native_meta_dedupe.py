import unittest
from unittest.mock import patch
import publish_meta_direct as m

class Tests(unittest.TestCase):
    def check(self, rows):
        with patch.object(m, 'api', side_effect=rows) as call:
            result=m.existing_media('123','fake','[ORBIUNO-2026-12-22-0800]')
            self.assertTrue(all(c.args[0]=='GET' for c in call.call_args_list))
            return result
    def test_empty(self): self.assertIsNone(self.check([{'data':[]}]))
    def test_invalid(self):
        with self.assertRaises(RuntimeError): self.check([{}])
    def test_existing(self):
        row={'id':'42','caption':'[ORBIUNO-2026-12-22-0800]','media_product_type':'REELS','permalink':'https://www.instagram.com/reel/abc/'}
        self.assertEqual(self.check([{'data':[row]}]),row)
    def test_versioned_marker(self):
        row={'id':'42','caption':'[ORBIUNO-2026-12-22-0800-V1]','media_product_type':'REELS','permalink':'https://www.instagram.com/reel/abc/'}
        self.assertEqual(self.check([{'data':[row]}]),row)
    def test_invalid_link(self):
        row={'id':'42','caption':'[ORBIUNO-2026-12-22-0800]','media_product_type':'REELS','permalink':'https://evil.example/reel/abc/'}
        with self.assertRaises(RuntimeError): self.check([{'data':[row]},row])
    def test_paging(self):
        p={'data':[],'paging':{'next':m.HOST+'/123/media?after=x','cursors':{'after':'x'}}}
        self.assertIsNone(self.check([p,{'data':[]}]))
    def test_repeat(self):
        p={'data':[],'paging':{'next':m.HOST+'/123/media?after=x','cursors':{'after':'x'}}}
        with self.assertRaisesRegex(RuntimeError,'Paginación incompleta'): self.check([p,p])
    def test_exhaustion(self):
        pages=[{'data':[],'paging':{'next':m.HOST+'/123/media?after='+str(i),'cursors':{'after':str(i)}}} for i in range(20)]
        with self.assertRaisesRegex(RuntimeError,'completar'): self.check(pages)
    def test_redirect(self):
        self.assertIsNone(m.NoRedirect().redirect_request(None,None,302,None,None,'https://evil.example'))

if __name__=='__main__':
    unittest.main(verbosity=2)
