import unittest

from frame_benchmark import summarize


def output(frames, count):
    return "\n".join([
        *(["INSTRUMENTATION_STATUS: frames=" + frames] if frames else []),
        f"INSTRUMENTATION_RESULT: count={count}", "INSTRUMENTATION_RESULT: elapsed_ns=1000000000",
        "INSTRUMENTATION_RESULT: refresh_hz=60", "INSTRUMENTATION_RESULT: width=720",
        "INSTRUMENTATION_RESULT: height=1280", "INSTRUMENTATION_CODE: -1",
    ])


class FrameReportTests(unittest.TestCase):
    def test_reports_guest_durations_intervals_and_callback_loss_separately(self):
        report = summarize(output("1000000,20000000,0|17000000,8000000,2|", 2), "scroll")
        self.assertEqual(report["observed_app_frames_per_s"], 2)
        self.assertEqual(report["duration_p95_ms"], 20)
        self.assertEqual(report["intended_vsync_interval_p95_ms"], 16)
        self.assertEqual(report["over_refresh_budget"], 1)
        self.assertEqual(report["callback_drops"], 2)

    def test_idle_window_may_produce_no_frames(self):
        self.assertIsNone(summarize(output("", 0), "static")["duration_p95_ms"])
        with self.assertRaisesRegex(RuntimeError, "滚动"):
            summarize(output("", 0), "scroll")

    def test_rejects_partial_and_non_monotonic_data(self):
        with self.assertRaisesRegex(RuntimeError, "数量"):
            summarize(output("1,2,0|", 2), "static")
        with self.assertRaisesRegex(RuntimeError, "递增"):
            summarize(output("2,2,0|1,2,0|", 2), "scroll")
