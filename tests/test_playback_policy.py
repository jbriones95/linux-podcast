import unittest

from postcast.playback_policy import next_after_finish, rate_requires_seek


class PlaybackPolicyTests(unittest.TestCase):
    def test_normal_speed_never_requires_a_flushing_seek(self):
        self.assertFalse(rate_requires_seek(1.0))
        self.assertFalse(rate_requires_seek(1.0005))

    def test_nonstandard_speed_uses_rate_seek(self):
        self.assertTrue(rate_requires_seek(0.75))
        self.assertTrue(rate_requires_seek(1.25))

    def test_next_after_finish_is_successor_before_removal(self):
        queue = [10, 20, 30]
        self.assertEqual(next_after_finish(queue, 10), 20)
        self.assertEqual(next_after_finish(queue, 20), 30)

    def test_next_after_finish_at_end_of_queue(self):
        self.assertIsNone(next_after_finish([10, 20], 20))
        self.assertIsNone(next_after_finish([], 10))
        self.assertIsNone(next_after_finish(None, 10))

    def test_next_after_finish_when_not_queued(self):
        self.assertEqual(next_after_finish([10, 20], 99), 10)


if __name__ == "__main__":
    unittest.main()
