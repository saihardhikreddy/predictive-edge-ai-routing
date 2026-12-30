import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import analyze_field_logs as afl  # noqa: E402

HEADER = "ts_ms,node,event,mode,msg,src,dst,peer,rssi,hops,bytes,value,battery\n"


class AnalyzeFieldLogsTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _write(self, name, body):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(HEADER + body)
        return path

    def test_load_dedupes_rows_exported_twice(self):
        row = "1000,A,SEND,MARL,m1,A,B,,,,,,90\n"
        self._write("a.csv", row)
        self._write("a_copy.csv", row)
        rows = afl.load([self.tmp.name])
        self.assertEqual(len(rows), 1)

    def test_folder_load_picks_up_upper_case_csv_names(self):
        self._write("node_A.CSV", "1000,A,SEND,MARL,m1,A,B,,,,,,90\n")
        self._write("node_B.csv", "2000,B,RECV,MARL,m1,A,B,,,,,,80\n")
        self._write("notes.txt", "not a log")
        rows = afl.load([self.tmp.name])
        self.assertEqual([r["node"] for r in rows], ["A", "B"])

    def test_folder_without_csv_files_is_reported(self):
        empty = os.path.join(self.tmp.name, "empty")
        os.mkdir(empty)
        with unittest.mock.patch("sys.stderr") as err:
            self.assertEqual(afl.load([empty]), [])
        self.assertIn("no .csv files", "".join(c.args[0] for c in err.write.call_args_list))

    def test_a_missing_path_is_reported_and_the_rest_still_load(self):
        good = self._write("a.csv", "1000,A,SEND,MARL,m1,A,B,,,,,,90\n")
        missing = os.path.join(self.tmp.name, "*.csv")  # an unmatched glob passed through literally
        with unittest.mock.patch("sys.stderr") as err:
            rows = afl.load([missing, good])
        self.assertEqual([r["node"] for r in rows], ["A"])
        self.assertIn("does not exist", "".join(c.args[0] for c in err.write.call_args_list))

    def test_load_skips_bad_timestamps_and_sorts(self):
        p = self._write("b.csv", "2000,B,RECV,MARL,m1,A,B,,,,,,80\nnot-a-number,B,X,,,,,,,,,,\n1000,A,SEND,MARL,m1,A,B,,,,,,90\n")
        rows = afl.load([p])
        self.assertEqual([r["ts"] for r in rows], [1000, 2000])

    def test_log_resaved_by_excel_with_a_byte_order_mark_still_loads(self):
        path = os.path.join(self.tmp.name, "excel.csv")
        with open(path, "w", encoding="utf-8-sig") as fh:  # writes the BOM first
            fh.write(HEADER + "1000,A,SEND,MARL,m1,A,B,,,,,,90\n")
        rows = afl.load([path])
        self.assertEqual([r["ts"] for r in rows], [1000])

    def test_a_file_with_no_usable_rows_is_reported(self):
        path = os.path.join(self.tmp.name, "other.csv")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("time,who\n1,A\n")
        with unittest.mock.patch("sys.stderr") as err:
            self.assertEqual(afl.load([path]), [])
        self.assertIn("no usable rows", "".join(c.args[0] for c in err.write.call_args_list))

    def test_missing_columns_become_empty_strings(self):
        p = self._write("c.csv", "1000,A,SEND,,,,,,,,,,\n")
        r = afl.load([p])[0]
        self.assertEqual(r["peer"], "")
        self.assertEqual(r["battery"], "")

    def test_parse_time(self):
        self.assertIsNone(afl.parse_time(None))
        self.assertIsNone(afl.parse_time(""))
        self.assertIsInstance(afl.parse_time("2026-10-10T14:00"), int)

    def test_bad_since_or_until_is_a_usage_error_not_a_traceback(self):
        import contextlib
        import io
        p = self._write("f.csv", "1000,A,SEND,MARL,m1,A,B,,,,,,90\n")
        for args in (["--since", "14:00"], ["--until", "10/10/2026"],
                     ["--since", "2026-10-10T15:00", "--until", "2026-10-10T14:00"]):
            err = io.StringIO()
            with self.subTest(args=args), contextlib.redirect_stderr(err), \
                    unittest.mock.patch("sys.argv", ["x", p, *args]):
                with self.assertRaises(SystemExit) as cm:
                    afl.main()
                self.assertEqual(cm.exception.code, 2)
                self.assertNotIn("Traceback", err.getvalue())
        self.assertEqual(afl.cli_time("2026-10-10T14:00"), afl.parse_time("2026-10-10T14:00"))

    def test_until_a_bare_date_covers_that_whole_day(self):
        import contextlib
        import io
        day_start = afl.parse_time("2026-10-10T00:00")
        next_day = afl.parse_time("2026-10-11T00:00")
        self.assertEqual(afl.cli_until("2026-10-10"), next_day - 1)
        self.assertEqual(afl.cli_until("2026-10-10T14:30"), afl.parse_time("2026-10-10T14:30"))
        self.assertEqual(afl.cli_time("2026-10-10"), day_start)  # --since: start of the day
        p = self._write("g.csv", "".join([
            f"{day_start + 3_600_000},A,START,,,,,,,,,nick=Alpha,90\n",
            f"{next_day + 3_600_000},A,START,,,,,,,,,nick=Late,80\n",
        ]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), unittest.mock.patch(
                "sys.argv", ["x", p, "--since", "2026-10-10", "--until", "2026-10-10"]):
            afl.main()
        self.assertNotIn("No rows in range", out.getvalue())
        self.assertIn("Alpha (A)", out.getvalue())
        self.assertNotIn("Late", out.getvalue())

    def test_fmt(self):
        self.assertEqual(afl.fmt([]), "–")
        self.assertEqual(afl.fmt([None, None]), "–")
        self.assertEqual(afl.fmt([2.0, 4.0], " ms"), "3.0 ms")
        self.assertEqual(afl.fmt([1.0, 2.0, 9.0]), "4.0 (median 2.0)")

    def test_quarantine_is_timed_from_the_attack_it_followed(self):
        p = self._write("d.csv", "".join([
            "1000,S,SINKHOLE_MODE,,,,,,,,,true,\n",
            "5000,S,SINKHOLE_MODE,,,,,,,,,false,\n",
            "9000,S,SINKHOLE_MODE,,,,,,,,,true,\n",
        ]))
        starts = afl.sinkhole_starts(afl.load([p]))
        self.assertEqual(starts, {"S": [1000, 9000]})
        self.assertEqual(afl.attack_age_s(starts, "S", 3000), 2.0)   # during the first attack
        self.assertEqual(afl.attack_age_s(starts, "S", 12000), 3.0)  # during the second
        self.assertIsNone(afl.attack_age_s(starts, "S", 500))        # before any attack
        self.assertIsNone(afl.attack_age_s(starts, "B", 12000))      # never attacked

    def test_summary_flags_a_quarantine_before_the_attack(self):
        import contextlib
        import io
        p = self._write("e.csv", "".join([
            "500,A,QUARANTINE,,,,,S,,,,,\n",
            "1000,S,SINKHOLE_MODE,,,,,,,,,true,\n",
            "4000,A,QUARANTINE,,,,,S,,,,,\n",
        ]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), unittest.mock.patch("sys.argv", ["x", p]):
            afl.main()
        lines = [ln for ln in out.getvalue().splitlines() if "quarantined" in ln]
        self.assertEqual(lines, ["- A quarantined S (FALSE POSITIVE)",
                                 "- A quarantined S (true positive, 3s after the attack started)"])


    def test_summary_table_counts_each_message_once_per_mode(self):
        # Three phones, one MARL SOS delivered twice (only the first copy counts), one MARL
        # message lost, one flooding message delivered. The table is the field test's result,
        # so check every column of both rows, the HELLO line and the battery line.
        import contextlib
        import io
        self._write("a.csv", "".join([
            "900,A,START,,,,,,,,,nick=Asha,90\n",
            "1000,A,ORIG,M,m1,A,C,,,,,EMERGENCY_SOS trapped,90\n",
            "1000,A,ORIG,M,m2,A,C,,,,,hello,90\n",
            "1000,A,ORIG,F,m3,A,B,,,,,hello,90\n",
            "1500,A,TX_OK,M,m1,,,B,,,100,Data,\n",
            "1550,A,TX_OK,F,m3,,,B,,,50,Data,\n",
            "1900,A,TX_OK,,,,,B,,,30,Hello,\n",
            "2500,A,DELACK_RX,M,m1,,,,,,,1500,88\n",
        ]))
        self._write("b.csv", "".join([
            "1600,B,TX_OK,M,m1,,,C,,,100,Data,\n",
            "1700,B,TX_FAIL,M,m1,,,C,,,100,Data,\n",
            "2100,B,DELIVER,M,m1,A,C,,,1,,,\n",
            "2200,B,DELIVER,F,m3,A,B,,,1,,,\n",
        ]))
        self._write("c.csv", "".join([
            "1800,C,TX_OK,,m1,,,B,,,20,Ack,\n",   # no mode column: taken from the message
            "2000,C,DELIVER,M,m1,A,C,,,2,,,\n",
        ]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), unittest.mock.patch("sys.argv", ["x", self.tmp.name]):
            afl.main()
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[2], "Phones: Asha (A), B (B), C (C)")
        self.assertIn("| MARL | 2 | 1 | 50% | 100% | 1500.0 | 2.0 | 3.0 | 4.0 | 320 | 1 |", lines)
        self.assertIn("| Flooding | 1 | 1 | 100% | – | – | 1.0 | 1.0 | 1.0 | 50 | 0 |", lines)
        self.assertIn("HELLO/encounter traffic (shared by both modes): 1 frames, 30 bytes.", lines)
        self.assertIn("- Asha: 90% → 88% (Δ 2 pts)", lines)
        self.assertNotIn("## Sinkhole", lines)

if __name__ == "__main__":
    unittest.main()
