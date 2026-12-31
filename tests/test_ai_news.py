import asyncio
import json
import unittest
from unittest import mock

import src.ai_news.monitor as monitor
from src.ai_news.monitor import (
    KEY,
    KNOWN_SOURCES_KEY,
    MAX_SEEN,
    AIReleaseMonitor,
    classify,
    is_announcement,
    load_seen,
)
from src.ai_news.sources import FEEDS, clean_text


class FakeDB:
    def __init__(self, kv=None):
        self.kv = dict(kv or {})

    def get_kv(self, key):
        return self.kv.get(key)

    def set_kv(self, key, value):
        self.kv[key] = value


def item(title, url, publisher="OpenAI", summary=""):
    return {"title": title, "url": url, "publisher": publisher, "summary": summary, "date": ""}


class AINewsTests(unittest.TestCase):
    def test_word_boundary_classify(self):
        self.assertEqual(classify("Capital markets update"), "AI Product / Update")
        self.assertEqual(classify("New models for chat"), "AI Models")

    def test_announcement_filter(self):
        self.assertTrue(is_announcement({"title": "Introducing GPT-X", "summary": "", "publisher": "OpenAI"}))
        self.assertTrue(is_announcement({"title": "v1.2.3", "summary": "", "publisher": "GitHub: ollama/ollama"}))
        self.assertTrue(is_announcement({"title": "Nano Banana 2", "summary": "", "publisher": "Product Hunt (AI)"}))
        self.assertFalse(is_announcement({"title": "Join our webinar on agents", "summary": "launch", "publisher": "OpenAI"}))
        self.assertFalse(is_announcement({"title": "Research: how models reason", "summary": "", "publisher": "Google AI"}))

    def test_clean_text(self):
        self.assertEqual(clean_text("<p>Hi &amp; <b>bye</b></p>"), "Hi & bye")

    def test_ordered_trim_keeps_newest(self):
        urls = [f"https://x/{i}" for i in range(MAX_SEEN + 10)]
        kept = load_seen(json.dumps(urls))[-MAX_SEEN:]
        self.assertEqual(kept[-1], urls[-1])
        self.assertEqual(len(kept), MAX_SEEN)
        self.assertEqual(load_seen("not json"), [])

    def test_product_hunt_and_new_vendors_configured(self):
        self.assertIn("Product Hunt (AI)", FEEDS)
        self.assertIn("Mistral", FEEDS)

    def _poll(self, db, items):
        sent = []

        async def send(text, plain=False):
            sent.append(text)

        monitor_obj = AIReleaseMonitor(db, send)
        with mock.patch.object(monitor, "fetch_latest", return_value=items):
            result = asyncio.run(monitor_obj.poll())
        return result, sent

    def test_first_run_baselines_without_alerts(self):
        db = FakeDB()
        result, sent = self._poll(db, [item("Introducing X AI model", "https://a/1")])
        self.assertEqual(sent, [])
        self.assertIn("baseline", result)
        self.assertIn("https://a/1", json.loads(db.kv[KEY]))

    def test_new_source_baselines_silently_then_alerts_new_items(self):
        # Existing state: OpenAI tracked; Mistral is a newly added source with old posts.
        db = FakeDB({KEY: json.dumps(["https://a/1"]), KNOWN_SOURCES_KEY: json.dumps(["OpenAI"])})
        old_mistral = item("Introducing Mistral Small AI model", "https://m/old", publisher="Mistral")
        _, sent = self._poll(db, [item("Introducing X AI model", "https://a/1"), old_mistral])
        self.assertEqual(sent, [])  # no flood of old Mistral posts
        self.assertIn("https://m/old", json.loads(db.kv[KEY]))
        self.assertIn("Mistral", json.loads(db.kv[KNOWN_SOURCES_KEY]))
        # A genuinely new Mistral post after that is alerted.
        new_mistral = item("Launching Mistral Large 3 AI model", "https://m/new", publisher="Mistral")
        _, sent = self._poll(db, [old_mistral, new_mistral])
        self.assertEqual(len(sent), 1)
        self.assertIn("Launching Mistral Large 3 AI model", sent[0])

    def test_failed_send_is_not_marked_seen(self):
        db = FakeDB({KEY: json.dumps([]), KNOWN_SOURCES_KEY: json.dumps(["OpenAI"])})

        async def failing(text, plain=False):
            raise RuntimeError("No Telegram chat id")

        obj = AIReleaseMonitor(db, failing)
        with mock.patch.object(monitor, "fetch_latest", return_value=[item("Introducing X AI model", "https://a/2")]):
            asyncio.run(obj.poll())
        self.assertNotIn("https://a/2", json.loads(db.kv[KEY]))


if __name__ == "__main__":
    unittest.main()

