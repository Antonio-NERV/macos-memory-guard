"""Synthetic inputs only. No process, system, or network probes."""
import contextlib
import io
import json
import unittest
from unittest.mock import Mock, patch

import macos_adapter as adapter

from memory_guard import Guard, Sample, main, read_samples


HEADER = "t_ms,pressure,headroom_mib,swapout_mib,work_mib\n"


def reading(t, room=4096, pressure="normal", swap=600, work=900):
    return Sample(t, pressure, room, swap, work)


class Decisions(unittest.TestCase):
    def setUp(self):
        self.g = Guard(24576)

    def test_thresholds_and_admission(self):
        self.assertEqual((self.g.floor, self.g.start), (1024, 1536))
        self.assertEqual(self.g.step(reading(0, 1535)).action, "wait")
        self.assertEqual(self.g.step(reading(100, 1536)).reason, "admit")
        self.assertEqual(self.g.step(reading(200, 1536)).action, "proceed")

    def test_stable_large_work(self):
        for t in (0, 100, 200):
            self.assertEqual(self.g.step(reading(t, work=16000)).action, "proceed")

    def test_projected_drop(self):
        self.g.step(reading(0))
        self.assertEqual(self.g.step(reading(100, 2800)).reason, "projected_drop")

    def test_growth_not_counted_twice(self):
        self.g.step(reading(0, 2400, work=100))
        self.assertEqual(self.g.step(reading(100, 2000, work=500)).action, "proceed")
        self.assertEqual(self.g.step(reading(200, 2000, work=1000)).action, "hold")

    def test_swap_counter_window(self):
        self.g.step(reading(0, 2400, swap=50000))
        self.assertEqual(self.g.step(reading(600, 2400, swap=50127)).action, "proceed")
        self.assertEqual(self.g.step(reading(1100, 2400, swap=50128)).action, "proceed")
        self.assertEqual(self.g.step(reading(1500, 2400, swap=50255)).reason, "swap_burst")

    def test_swap_reset(self):
        self.g.step(reading(0))
        self.assertEqual(self.g.step(reading(500, swap=2)).reason, "counter_reset")

    def test_recovery_interrupted(self):
        self.g.step(reading(0))
        self.g.step(reading(100, pressure="warning"))
        self.g.step(reading(200))
        self.g.step(reading(1000, pressure="warning"))
        for t in [1100, 2099]:
            self.assertEqual(self.g.step(reading(t)).action, "hold")
        self.assertEqual(self.g.step(reading(2100)).action, "resume")

    def test_narrow_band(self):
        self.g.step(reading(0))
        self.assertEqual(self.g.step(reading(100, 700)).reason, "low_headroom")
        for t in range(200, 5200, 1000):
            self.assertEqual(self.g.step(reading(t, 1024)).reason, "recovering")
        self.assertEqual(self.g.step(reading(5200, 1024)).action, "resume")

    def test_critical_timer_and_minimum_work(self):
        self.g.step(reading(0))
        for t, level in [(200, "critical"), (600, "warning"), (800, "critical"),
                         (1600, "critical")]:
            self.assertEqual(self.g.step(reading(t, pressure=level)).action, "hold")
        self.assertEqual(self.g.step(reading(1800, pressure="critical", work=511)).action, "hold")
        self.assertEqual(self.g.step(reading(1900, pressure="critical", work=512)).action, "checkpoint")

    def test_optional_budget(self):
        g = Guard(24576, budget_mib=1000)
        self.assertEqual(g.step(reading(0, work=1000)).action, "wait")
        self.assertEqual(g.step(reading(100)).action, "proceed")
        self.assertEqual(g.step(reading(200, work=1000)).action, "checkpoint")

    def test_invalid_data_and_gap(self):
        self.g.step(reading(0))
        self.assertEqual(self.g.step(reading(1001)).reason, "gap")
        for i, value in enumerate((None, True, -1, 24577, float("nan"))):
            self.assertEqual(self.g.step(reading(1200 + i, value)).reason, "unknown")
        self.assertEqual(self.g.step(reading(1300, pressure="other")).action, "hold")
        self.assertEqual(self.g.step(reading(1400)).reason, "recovering")

    def test_time_order(self):
        self.g.step(reading(200))
        for t in (-1, 100, 200, True):
            with self.assertRaises(ValueError):
                self.g.step(reading(t))

    def test_config_validation(self):
        for total, cap in ((0, None), (512, 0), (512, True), (None, 1)):
            with self.assertRaises(ValueError):
                Guard(total, cap)


class Interface(unittest.TestCase):
    def test_demo_never_reads_stdin(self):
        result = io.StringIO()
        with patch("sys.stdin", None), contextlib.redirect_stdout(result):
            main([])
        rows = [json.loads(line) for line in result.getvalue().splitlines()]
        self.assertEqual([r["action"] for r in rows],
                         ["proceed", "hold", "hold", "resume", "hold", "hold", "checkpoint"])

    def test_explicit_stdin_and_redaction(self):
        result = io.StringIO()
        data = HEADER + "0,normal,4096,0,0\n100,unexpected,4096,,0\n"
        with patch("sys.stdin", io.StringIO(data)), contextlib.redirect_stdout(result):
            main(["--stdin", "--total-mib", "24576"])
        self.assertNotIn("unexpected", result.getvalue())
        self.assertIn("unknown", result.getvalue())

    def test_invalid_csv(self):
        for bad in (HEADER, "wrong\n", HEADER + "0,a,3\n", HEADER + "-2,a,0,0,0\n"):
            with self.assertRaises(ValueError):
                list(read_samples(io.StringIO(bad)))


class MacAdapter(unittest.TestCase):
    def test_decode_counter_and_pages(self):
        words = [0] * 36
        words[0], words[23], words[34] = 1024, 64, 256
        words[30], words[31] = 128, 1
        s = adapter.decode(words, 16384, 2, 100)
        self.assertEqual(s, Sample(100, "warning", 19, (1 << 26) + 2, 0))
        self.assertEqual(adapter.decode(words, 4096, 4, 0).pressure, "critical")
        self.assertEqual(adapter.decode(words, 4096, 999, 0).pressure, "unknown")
        self.assertIsNone(adapter.decode(words[:33], 4096, 1, 0).headroom_mib)

    def test_offline_default(self):
        with patch.object(adapter, "_Darwin") as factory, contextlib.redirect_stdout(io.StringIO()):
            adapter.main([])
            factory.assert_not_called()

    def test_bounded_loop(self):
        fake = Mock(total=24576)
        fake.read.side_effect = [reading(0), reading(200, pressure="warning")]
        clock = Mock(side_effect=[0, 0, 200_000_000])
        sleep = Mock()
        values = list(adapter.observe(fake, 2, clock=clock, sleep=sleep))
        self.assertEqual([v.action for v in values], ["proceed", "hold"])
        sleep.assert_called_once_with(0.2)
        self.assertEqual(fake.read.call_count, 2)

    def test_live_flag_with_mock_only(self):
        result = io.StringIO()
        with patch.object(adapter, "_Darwin") as factory, patch.object(adapter, "observe") as run:
            run.return_value = [adapter.policy.Advice(0, "wait", "unknown")]
            with contextlib.redirect_stdout(result):
                adapter.main(["--live", "--samples", "1"])
            run.assert_called_once_with(factory.return_value, 1)
            factory.return_value.close.assert_called_once()
        self.assertEqual(json.loads(result.getvalue())["action"], "wait")

    def test_bad_count_is_rejected_before_reading(self):
        with patch.object(adapter, "_Darwin") as factory, contextlib.redirect_stderr(io.StringIO()):
            for args in [["--samples", "1"], ["--live", "--samples", "301"],
                         ["--live", "--samples", "0"]]:
                with self.assertRaises(SystemExit):
                    adapter.main(args)
            factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
