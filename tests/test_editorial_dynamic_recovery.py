import importlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.update(NEWS_BRAND="orbiuno", EDITION_DAY="2026-11-26", EDITION_SLOT="18:00")
m=importlib.import_module("tools.editorial.produce_20261126_0800")

def story(i):
    return {"title":f"Noticia {i}","source":"Fuente","url":f"https://example.org/{i}",
            "originalArticleReviewed":True,"originalArticleTextEs":"texto "*130,
            "originalArticleSourceUrls":[f"https://example.org/{i}"],"spoken":f"Noticia {i}"}

class StopRender(Exception): pass

class Tests(unittest.TestCase):
    def test_audio_rejects_only_failed_story_and_keeps_outage_global(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for error, expected in [("duración insuficiente", m.StoryAudioFailure),
                                    ("Azure HTTP 429", subprocess.CalledProcessError)]:
                report = folder/"audio_report.json"
                report.unlink(missing_ok=True)
                def failed(*args):
                    report.write_text(json.dumps({"segments":[{"id":"n02"}],
                        "errors":[{"id":"n01","error":error}]}))
                    raise subprocess.CalledProcessError(1, "generate_voice")
                with patch.object(m, "run", side_effect=failed), self.assertRaises(expected) as caught:
                    m.generate_story_audio(folder/"input.json",folder,{"n01":"https://example.org/first"})
                if expected is m.StoryAudioFailure:
                    self.assertEqual(caught.exception.urls, {"https://example.org/first"})

    def test_landscape_edges_visible_between_date_and_source(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            image = Image.new("RGB", (1200, 600), "black")
            image.paste("red", (0, 0, 100, 600))
            image.paste("blue", (1100, 0, 1200, 600))
            image.save(root / "photo.png")
            slide = root / "slide.jpg"
            m.frame("orbiuno", story(1), {"file": "photo.png", "author": "Test"},
                    None, 1, "news", slide)
            with Image.open(slide) as output:
                self.assertEqual(output.size, (1080, 1920))
                self.assertGreater(output.getpixel((30, 880))[0], 220)
                self.assertGreater(output.getpixel((1050, 880))[2], 220)

    def test_v8_brand_cta(self):
        self.assertIn("Busco Autos", m.closing_speech("mycar"))
        self.assertNotIn("escucha", m.closing_speech("mycar").lower())
        self.assertIn("EN BUSCO AUTOS", m.closing_lines("mycar"))
        self.assertIn("noticias completas", m.closing_speech("orbiuno"))
        self.assertNotIn("Busco Autos", m.closing_speech("orbiuno"))

    def test_dynamic_paths(self):
        self.assertEqual(m.STAMP,"1800")
        self.assertEqual(m.OUT.name,"edicion-1800-orbiuno")
        self.assertIn("1800-ready.json",m.RESEARCH.name)

    def test_reserve_before_render(self):
        def photo(brand,i,folder,n):
            if n["url"].endswith("/0"): raise ValueError("foto fallida")
            return {"license":"CC BY","author":"Autor"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(m,"WORK",Path(tmp)), patch.object(m,"photo_and_credit",side_effect=photo), patch.object(m,"source_logo",return_value="logo.png"), patch.object(m,"run",side_effect=StopRender):
            with self.assertRaises(StopRender):
                m.compile_brand("orbiuno",[story(i) for i in range(6)],[story(6)])
            voice=json.loads((Path(tmp)/"orbiuno/voice_input.json").read_text())
            texts=[s["text"] for s in voice["segments"]]
            self.assertNotIn("Noticia 0",texts)
            self.assertIn("Noticia 6",texts)
            self.assertEqual(len(texts),7)

    def test_mycar_replaces_unrenderable_title_and_missing_logo(self):
        def layout(n):
            if n["url"].endswith("/0"): raise ValueError("Titular imposible")
        def logo(url, folder, i):
            return None if url.endswith("/1") else "logo.png"
        with tempfile.TemporaryDirectory() as tmp, patch.object(m,"WORK",Path(tmp)), patch.object(m,"verify_layout",side_effect=layout), patch.object(m,"photo_and_credit",return_value={"license":"CC BY","author":"Autor"}), patch.object(m,"source_logo",side_effect=logo), patch.object(m,"run",side_effect=StopRender):
            with self.assertRaises(StopRender):
                m.compile_brand("mycar",[story(i) for i in range(5)],[story(5),story(6),story(7)])
            voice=json.loads((Path(tmp)/"mycar/voice_input.json").read_text())
            texts=[s["text"] for s in voice["segments"]]
            self.assertNotIn("Noticia 0",texts)
            self.assertNotIn("Noticia 1",texts)
            self.assertIn("Noticia 5",texts)
            self.assertIn("Noticia 6",texts)
            self.assertEqual(len(texts),6)

    def test_exhaustion_blocks(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(m,"WORK",Path(tmp)), patch.object(m,"photo_and_credit",side_effect=ValueError("foto fallida")), patch.object(m,"run") as render:
            with self.assertRaisesRegex(RuntimeError,"Reservas"):
                m.compile_brand("orbiuno",[story(i) for i in range(6)])
            render.assert_not_called()

if __name__=="__main__":
    unittest.main()
