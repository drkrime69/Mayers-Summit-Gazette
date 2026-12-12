import unittest, tempfile, pathlib, datetime as dt
from email.utils import format_datetime
from publish import parse, select, publish, TZ

class GazetteTests(unittest.TestCase):
    def setUp(self):
        self.now=dt.datetime(2026,12,12,8,tzinfo=TZ)
    def items(self):
        titles=["Littlestown council meets","Hanover road project","Gettysburg library opens","Pennsylvania budget vote","AI research update","Murder investigation update","International summit","National election report"]
        return [dict(headline=t,url=f"https://example.org/{i}",source="Fixture",region="local" if i<4 else "world",stamp=self.now) for i,t in enumerate(titles)]
    def test_parse(self):
        stamp=format_datetime(self.now)
        xml=f"<rss><channel><item><title>Example</title><link>https://example.org/news</link><pubDate>{stamp}</pubDate></item></channel></rss>"
        self.assertEqual(len(parse(xml,"local","Fixture",self.now)),1)
        self.assertEqual(parse(xml,"local","Fixture",self.now+dt.timedelta(days=3)),[])
    def test_select(self):
        items=self.items()
        result=select(items+[items[0]])
        self.assertEqual(len(result),8)
        self.assertTrue(result[0]["headline"].startswith("Littlestown"))
        with self.assertRaises(ValueError): select(items[:7])
    def test_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp)
            publish(select(self.items()),self.now,"morning",root)
            publish(select(self.items()),self.now,"evening",root)
            publish(select(self.items()),self.now,"morning",root)
            self.assertEqual((root/"index.html").read_text().count("<article>"),8)
            self.assertIn("Evening edition",(root/"index.html").read_text())
            self.assertEqual(len(list((root/"archives").glob("2026*.html"))),2)
