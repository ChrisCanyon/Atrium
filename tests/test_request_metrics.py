import json
import unittest

from gateway import request_metrics


class RequestMetricsTests(unittest.TestCase):
    def setUp(self):
        request_metrics._SAMPLES.clear()

    def tearDown(self):
        request_metrics._SAMPLES.clear()

    def test_short_reply_is_retained_as_numeric_average_without_content(self):
        response = {"timings": {"predicted_n": 8, "predicted_ms": 100, "predicted_per_second": 70},
                    "choices": [{"message": {"content": "PRIVATE ANSWER", "reasoning": "PRIVATE"}}],
                    "id": "PRIVATE REQUEST"}
        request_metrics.record("worker", response, now_ms=1000)
        result = request_metrics.snapshot(now_ms=2000)
        self.assertEqual(result, {"completed": [{"deployment_id": "worker", "completed_ms": 1000,
                                               "generation_ms": 100, "tokens": 8, "tps": 70}]})
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(request_metrics.snapshot(now_ms=301001), {"completed": []})

    def test_missing_and_invalid_timings_do_not_invent_rates(self):
        for value in (None, {}, {"usage": {"completion_tokens": 100}},
                      {"timings": {"predicted_n": True, "predicted_ms": 1}},
                      {"timings": {"predicted_n": 10, "predicted_ms": float("nan")}},
                      {"timings": {"predicted_n": 10, "predicted_ms": 0}}):
            request_metrics.record("worker", value)
        self.assertEqual(request_metrics.snapshot(), {"completed": []})

    def test_memory_is_bounded(self):
        for i in range(request_metrics.MAX_SAMPLES + 10):
            request_metrics.record("worker", {"timings": {"predicted_n": 2, "predicted_ms": 10}}, now_ms=i)
        rows = request_metrics.snapshot(now_ms=2000)["completed"]
        self.assertEqual(len(rows), request_metrics.MAX_SAMPLES)
        self.assertEqual(rows[0]["completed_ms"], 10)

    def test_fallback_excludes_first_token_from_native_decode_interval(self):
        request_metrics.record("worker", {"timings": {"predicted_n": 8, "predicted_ms": 100}})
        self.assertEqual(request_metrics.snapshot()["completed"][0]["tps"], 70)
