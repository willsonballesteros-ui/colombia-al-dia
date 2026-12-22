import copy
import unittest
from tools.editorial.sync_orbiuno_20261126_0800 import normalize_historical_paragraphs

class LegacyParagraphTests(unittest.TestCase):
    def item(self, text, **extra):
        n = {"id":"old", "date":"2026-12-20", "editionSlot":"08:00",
             "verification":"editorial_verified", "originalArticleReviewed":True,
             "originalArticleByline":"Redacción ORBIUNO", "originalArticleTextEs":text,
             "audioFullTextEs":text, "sources":[{"url":"https://example.org/article"}]}
        n.update(extra)
        return n

    def test_preserves_words_sources_and_existing_boundaries(self):
        para = "Este texto conserva la información histórica completa y comprobada al momento de su edición. "
        text = (para*4).strip()+"\n\n"+(para*4).strip()
        self.assertTrue(640 <= len(text) < 1000)
        original = self.item(text)
        db = {"news":[copy.deepcopy(original)]}
        voice = {"items":{"old":{"text":text,"url":"audio.mp3"}}}
        self.assertEqual(normalize_historical_paragraphs(db,voice,"2026-12-22","08:00"),1)
        result = db["news"][0]
        self.assertGreaterEqual(len(result["originalArticleTextEs"].split("\n\n")),3)
        self.assertEqual(result["originalArticleTextEs"].split(),text.split())
        self.assertEqual(result["audioFullTextEs"],result["originalArticleTextEs"])
        self.assertEqual(result["sources"],original["sources"])
        self.assertEqual(voice["items"]["old"]["text"],result["originalArticleTextEs"])
        self.assertEqual(voice["items"]["old"]["url"],"audio.mp3")
        self.assertEqual(normalize_historical_paragraphs(db,voice,"2026-12-22","08:00"),0)

    def test_does_not_promote_draft_short_or_current(self):
        text=("Este texto conserva todos los hechos anteriormente revisados. "*12).strip()
        rows=[self.item(text,originalArticleReviewed=False),self.item("Corto."),
              self.item(text,date="2026-12-22")]
        db={"news":copy.deepcopy(rows)}
        self.assertEqual(normalize_historical_paragraphs(db,{},"2026-12-22","08:00"),0)
        self.assertEqual(db["news"],rows)

if __name__=="__main__":
    unittest.main()
