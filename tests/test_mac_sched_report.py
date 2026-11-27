import unittest

from mac_sched_report import summarize


class ScheduleReportTests(unittest.TestCase):
    def test_preemption_and_wakeup_split_wall_time(self):
        trace = []
        def event(tid, us, kind, fields):
            trace.append(f" worker-{tid} ( 41) [000] ..... 1.{us:06d}: {kind}: {fields}")

        def switch(us, prev, state, nxt):
            event(prev, us, "sched_switch", f"prev_comm=w prev_pid={prev} prev_prio=120 prev_state={state}"
                  f" ==> next_comm=w next_pid={nxt} next_prio=120")

        switch(0, 2, "R", 41)
        event(41, 1000, "tracing_mark_write", "B|41|DrawFrames 1")
        switch(2000, 41, "R+", 2)
        switch(4000, 2, "S", 41)
        switch(5000, 41, "S", 2)
        event(2, 9000, "sched_wakeup", "comm=w pid=41 prio=120 target_cpu=000")
        switch(10000, 2, "R", 41)
        event(41, 11000, "tracing_mark_write", "E|41")
        event(41, 12000, "tracing_mark_write", "B|41|CCodecBufferChannel::onWorkDone(c2.test@ts=12000)")

        report = summarize(trace, {"41": "test"})
        stage, = report["stages"]
        self.assertEqual([stage[k + "_p95_ms"] for k in ("wall", "running", "runnable", "blocked")],
                         [10, 3, 3, 4])
        self.assertEqual(report["processes"]["41"]["encoded_outputs"], 1)
