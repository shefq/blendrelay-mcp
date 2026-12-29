"""Session accounting regression checks."""
import unittest
from tools.benchmarks.session_usage import account_turn


class SessionUsageTests(unittest.TestCase):
    def test_resumed_and_independent_sessions(self):
        previous = {}
        def record(session, amount, ms):
            return account_turn(dict(session_id=session, total_cost_usd=amount, duration_api_ms=ms), previous)
        self.assertEqual(record('a', 2, 100)['total_cost_usd'], 2)
        self.assertEqual(record('b', 4, 150)['duration_api_ms'], 150)
        self.assertEqual(record('a', 5, 350), dict(total_cost_usd=3, duration_api_ms=250))
        self.assertEqual(record('a', 1, 30), dict(total_cost_usd=1, duration_api_ms=30))
        self.assertEqual(record(None, 2, 80)['total_cost_usd'], 2)
        self.assertEqual(record(None, 3, 90)['total_cost_usd'], 3)
