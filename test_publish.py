import unittest, tempfile, pathlib, datetime as dt
import contextlib, io, json, os
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from email.utils import format_datetime
from publish import parse, select, publish, TZ, choose_edition, enrich, main, GEMINI_MODEL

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
            self.assertNotIn("<p></p>",(root/"index.html").read_text())
            self.assertEqual((root/"index.html").read_text().count("<article>"),8)
            self.assertIn("Evening edition",(root/"index.html").read_text())
            self.assertEqual(len(list((root/"archives").glob("2026*.html"))),2)


class ScheduleTests(unittest.TestCase):
    def test_utc_dst_conversion_for_both_editions(self):
        UTC=dt.timezone.utc
        for month, morning, evening in [(1,13,22),(7,12,21)]:
            for cron, hour, edition in [("7 8 * * *",morning,"morning"),
                                        ("7 17 * * *",evening,"evening")]:
                with self.subTest(month=month,edition=edition):
                    self.assertEqual(choose_edition("schedule",cron,None,
                        dt.datetime(2026,month,13,hour,7,tzinfo=UTC)),edition)

    def test_reject_early_or_delayed_schedule(self):
        for hour,minute,cron in [(4,31,"7 17 * * *"),(7,59,"7 8 * * *"),
                                 (8,6,"7 8 * * *"),(9,6,"7 9 * * *"),
                                 (18,6,"7 18 * * *"),(8,5,"0 13 * * *")]:
            with self.subTest(hour=hour,minute=minute,cron=cron):
                self.assertIsNone(choose_edition("schedule",cron,None,
                    dt.datetime(2026,12,13,hour,minute,tzinfo=TZ)))

    def test_backup_and_late_triggers(self):
        for cron, edition, hour, minute in [("37 8 * * *","morning",8,37),("7 9 * * *","morning",9,7),("37 17 * * *","evening",17,37),("7 18 * * *","evening",18,7),("7 17 * * *","evening",23,59),("7 8 * * *","morning",20,0)]:
            with self.subTest(cron=cron):
                self.assertEqual(choose_edition("schedule",cron,None,dt.datetime(2026,12,14,hour,minute,tzinfo=TZ)),edition)
        self.assertIsNone(choose_edition("schedule","7 17 * * *",None,dt.datetime(2026,12,15,0,1,tzinfo=TZ)))

    def test_scheduled_and_manual_dispatch(self):
        now=dt.datetime(2026,12,13,8,7,tzinfo=TZ)
        self.assertEqual(choose_edition("schedule","7 8 * * *",None,now),"morning")
        self.assertEqual(choose_edition("schedule","7 17 * * *",None,now.replace(hour=17)),"evening")
        for edition in ("morning","evening","deploy-only"):
            self.assertEqual(choose_edition("workflow_dispatch",None,edition,now),edition)
        self.assertIsNone(choose_edition("workflow_dispatch",None,"unknown",now))
        self.assertEqual(choose_edition("push",None,None,now),"deploy-only")

    def test_existing_archive_needs_no_network(self):
        with patch.dict(os.environ,{"EDITION":"morning"},clear=True), \
                patch("publish.pathlib.Path.exists",return_value=True), \
                patch("publish.ThreadPoolExecutor") as pool:
            main()
            pool.assert_not_called()

    def test_does_not_publish_after_date_rollover(self):
        with patch.dict(os.environ,{"GAZETTE_RUN_DATE":"2000-01-01"},clear=True), \
                patch("publish.ThreadPoolExecutor") as pool:
            with self.assertRaises(SystemExit):
                main()
            pool.assert_not_called()


class GeminiTests(unittest.TestCase):
    def setUp(self):
        self.env={"GEMINI_FREE_ONLY":"true","GEMINI_API_KEY":"fixture-key"}
        self.stories=[dict(headline="Library expands hours",source="Fixture",
                           evidence="The library added Saturday hours.")]

    def test_sends_one_ungrounded_request_and_reads_summary(self):
        summary="The library added Saturday hours for visitors."
        reply={"candidates":[{"content":{"parts":[{"text":json.dumps({"summaries":{"0":summary}})}]}}]}
        with patch.dict(os.environ,self.env,clear=True), \
                patch("publish.urllib.request.urlopen",return_value=io.BytesIO(json.dumps(reply).encode())) as urlopen:
            self.assertEqual(enrich(self.stories)[0]["summary"],summary)
            urlopen.assert_called_once()
            request=urlopen.call_args.args[0]
            self.assertTrue(request.full_url.endswith(f"/{GEMINI_MODEL}:generateContent"))
            self.assertNotIn("fixture-key",request.full_url)
            config=json.loads(request.data)["generationConfig"]
            self.assertNotIn("tools",json.loads(request.data))
            self.assertEqual(config["responseJsonSchema"]["required"],["summaries"])
            self.assertEqual(request.get_header("X-goog-api-key"),"fixture-key")

    def test_free_only_missing_key_and_no_evidence_skip_network(self):
        for env,stories in [(dict(self.env,GEMINI_FREE_ONLY="false"),self.stories),
                            ({"GEMINI_FREE_ONLY":"true"},self.stories),(self.env,[])]:
            with patch.dict(os.environ,env,clear=True), patch("publish.urllib.request.urlopen") as urlopen:
                self.assertEqual(enrich(stories),stories)
                urlopen.assert_not_called()

    def test_http_fallback_logs_status_but_no_upstream_message_key_or_body(self):
        for code in (403,404,429,503):
            err=HTTPError("https://example.org/private",code,"fixture-upstream",{},io.BytesIO(b"fixture-private-body"))
            log=io.StringIO()
            with patch.dict(os.environ,self.env,clear=True), \
                    patch("publish.urllib.request.urlopen",side_effect=err),contextlib.redirect_stdout(log):
                self.assertNotIn("summary",enrich(self.stories)[0])
            self.assertIn(f"HTTP {code}",log.getvalue())
            for private in ("fixture-upstream","fixture-private-body","fixture-key","example.org"):
                self.assertNotIn(private,log.getvalue())

    def test_bad_response_and_connection_error_keep_headlines(self):
        for kwargs in [dict(return_value=io.BytesIO(b'{"candidates":[]}')),
                       dict(side_effect=URLError("fixture-private-error"))]:
            with patch.dict(os.environ,self.env,clear=True), \
                    patch("publish.urllib.request.urlopen",**kwargs),contextlib.redirect_stdout(io.StringIO()):
                self.assertNotIn("summary",enrich(self.stories)[0])

    def test_reads_text_parts_and_ignores_thoughts(self):
        reply={"candidates":[{"finishReason":"STOP","content":{"parts":[
            {"text":"private reasoning","thought":True},
            {"text":'{"summaries":{"0":'},
            {"text":'"The library added Saturday hours."}}'}]}}]}
        with patch.dict(os.environ,self.env,clear=True), \
                patch("publish.urllib.request.urlopen",return_value=io.BytesIO(json.dumps(reply).encode())):
            self.assertEqual(enrich(self.stories)[0]["summary"],"The library added Saturday hours.")

    def test_block_and_truncation_produce_only_safe_labels(self):
        for reply,label in [
            ({"candidates":[{"finishReason":"MAX_TOKENS"}]},"output truncated"),
            ({"promptFeedback":{"blockReason":"SAFETY","blockReasonMessage":"private text"}},"safety filter"),
        ]:
            log=io.StringIO()
            with patch.dict(os.environ,self.env,clear=True), \
                    patch("publish.urllib.request.urlopen",return_value=io.BytesIO(json.dumps(reply).encode())), \
                    contextlib.redirect_stdout(log):
                self.assertNotIn("summary",enrich(self.stories)[0])
            self.assertIn(label,log.getvalue())
            self.assertNotIn("private text",log.getvalue())
