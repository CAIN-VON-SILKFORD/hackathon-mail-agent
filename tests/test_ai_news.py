import json
import unittest

from src.ai_news.monitor import MAX_SEEN, classify, is_announcement, load_seen
from src.ai_news.sources import clean_text


class AINewsTests(unittest.TestCase):
    def test_word_boundary_classify(self):
        self.assertEqual(classify("Capital markets update"), "AI Product / Update")
        self.assertEqual(classify("New models for chat"), "AI Models")

    def test_announcement_filter(self):
        self.assertTrue(is_announcement({"title": "Introducing GPT-X", "summary": "", "publisher": "OpenAI"}))
        self.assertTrue(is_announcement({"title": "v1.2.3", "summary": "", "publisher": "GitHub: ollama/ollama"}))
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


if __name__ == "__main__":
    unittest.main()
