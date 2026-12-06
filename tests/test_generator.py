
import unittest

from simulator.common import ERRORS
from simulator.batch_mode_generator import generate_batch_events


class TestGenerator(unittest.TestCase):

    def test_conversation_events(self):
        events = generate_batch_events("conversation", limit=10)

        self.assertEqual(len(events), 10)

        for event in events:
            self.assertEqual(event.model_id, "llm-conversation")
            self.assertIn(event.version_id, ["conv-v1", "conv-v2"])
            self.assertGreaterEqual(event.latency_ms, 0)
            self.assertGreaterEqual(event.input_tokens, 0)
            self.assertGreaterEqual(event.output_tokens, 0)

    def test_code_events(self):
        events = generate_batch_events("code", limit=10)

        self.assertEqual(len(events), 10)

        for event in events:
            self.assertEqual(event.model_id, "llm-code")
            self.assertIn(event.version_id, ["code-v1", "code-v2"])

    def test_unique_request_ids(self):
        events = generate_batch_events("conversation", limit=100)

        ids = [event.request_id for event in events]

        self.assertEqual(len(ids), len(set(ids)))

    def test_error_fields(self):
        events = generate_batch_events("conversation", limit=100)

        for event in events:
            if event.status == "error":
                self.assertIn((event.error_type, event.error_message), ERRORS)
            else:
                self.assertIsNone(event.error_type)
                self.assertIsNone(event.error_message)

    def test_error_messages_are_deterministic_and_varied(self):
        first = generate_batch_events("conversation", limit=200)
        second = generate_batch_events("conversation", limit=200)

        messages = [e.error_message for e in first if e.status == "error"]

        self.assertEqual(
            messages,
            [e.error_message for e in second if e.status == "error"],
        )
        self.assertGreater(len(set(messages)), 1)

    def test_run_id_makes_request_ids_unique_across_runs(self):
        run_a = generate_batch_events("code", limit=10, run_id="runa")
        run_b = generate_batch_events("code", limit=10, run_id="runb")

        self.assertEqual(run_a[0].request_id, "runa-code-00001")
        self.assertFalse(
            {e.request_id for e in run_a} & {e.request_id for e in run_b}
        )


if __name__ == "__main__":
    unittest.main()
