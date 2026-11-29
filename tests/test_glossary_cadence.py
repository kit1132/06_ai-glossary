"""調査間隔の回帰。

本調査か HEARTBEAT かは ISO 週の偶奇ではなく、前回本調査日からの日数で決まる。
13 日未満は HEARTBEAT。状態ファイルの最初の日付行が日付でないと、
その後の正しい日付は読まれず本調査になる。ISO 週 53 の次が週 1 でも同じ。
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "glossary-cadence.py"
STATE = ROOT / ".last-check-state.md"

SPEC = importlib.util.spec_from_file_location("glossary_cadence", SCRIPT)
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


def state_line(value: str) -> str:
    return f"- 前回本調査日（JST）: {value}\n"


def run(today: str, state: Path | None, script: Path = SCRIPT):
    env = os.environ.copy()
    env["GLOSSARY_TODAY"] = today
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [sys.executable, str(script)]
    if state is not None:
        cmd.append(str(state))
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    fields = {}
    for line in proc.stdout.splitlines():
        key, value = line.split("=", 1)
        fields[key] = value
    return proc.returncode, fields, proc.stderr


class ParseLastFullTest(unittest.TestCase):
    def test_reads_an_iso_date(self):
        text = "メモ\n" + state_line("2026-11-09") + "続き\n"
        self.assertEqual(mod.parse_last_full(text), "2026-11-09")

    def test_strips_surrounding_space(self):
        self.assertEqual(mod.parse_last_full(state_line("  2026-11-09  ")), "2026-11-09")

    def test_non_date_hides_a_later_valid_line(self):
        text = state_line("未実施") + state_line("2026-11-09")
        self.assertIsNone(mod.parse_last_full(text))

    def test_first_valid_line_wins(self):
        text = state_line("2026-11-09") + state_line("2026-01-01")
        self.assertEqual(mod.parse_last_full(text), "2026-11-09")

    def test_rejects_a_date_with_a_time(self):
        self.assertIsNone(mod.parse_last_full(state_line("2026-11-09 10:00")))

    def test_label_must_match_the_state_file_shape(self):
        self.assertIsNone(mod.parse_last_full("前回本調査日（JST）: 2026-11-09\n"))
        self.assertIsNone(mod.parse_last_full(""))

    def test_shipped_state_file_has_an_iso_date(self):
        self.assertTrue(STATE.is_file())
        got = mod.parse_last_full(STATE.read_text(encoding="utf-8"))
        self.assertRegex(got or "", r"^\d{4}-\d{2}-\d{2}$")


class CadenceDecisionTest(unittest.TestCase):
    def write(self, directory: str, value: str, name: str = "state.md") -> Path:
        path = Path(directory) / name
        path.write_text(state_line(value), encoding="utf-8")
        return path

    def test_twelve_days_is_a_heartbeat_and_thirteen_is_full(self):
        with tempfile.TemporaryDirectory() as tmp:
            short = self.write(tmp, "2026-11-11", "short.md")
            exact = self.write(tmp, "2026-11-10", "exact.md")
            code, short_fields, err = run("2026-11-23", short)
            self.assertEqual(err, "")
            self.assertEqual(code, 0)
            self.assertEqual(short_fields["GAP_DAYS"], "12")
            self.assertEqual(short_fields["DECISION"], "HEARTBEAT")
            self.assertEqual(short_fields["FILES_OK"], "true")
            self.assertEqual(short_fields["ISO_WEEK"], "48")
            _, exact_fields, _ = run("2026-11-23", exact)
        self.assertEqual(exact_fields["GAP_DAYS"], "13")
        self.assertEqual(exact_fields["DECISION"], "FULL")

    def test_leap_day_uses_real_day_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "2024-02-29")
            _, before, _ = run("2024-03-12", path)
            _, on_gap, _ = run("2024-03-13", path)
        self.assertEqual((before["GAP_DAYS"], before["DECISION"]), ("12", "HEARTBEAT"))
        self.assertEqual((on_gap["GAP_DAYS"], on_gap["DECISION"]), ("13", "FULL"))

    def test_week_53_into_week_1_stays_a_heartbeat(self):
        # 2020-W53 と 2021-W01 はどちらも奇数週。間隔が 13 日未満なら本調査にしない。
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "2020-12-28")
            code, fields, _ = run("2021-01-04", path)
        self.assertEqual(code, 0)
        self.assertEqual(date(2020, 12, 31).isocalendar().week, 53)
        self.assertEqual(fields["ISO_WEEK"], "1")
        self.assertEqual(fields["GAP_DAYS"], "7")
        self.assertEqual(fields["DECISION"], "HEARTBEAT")

    def test_year_boundary_is_the_gap_not_the_week_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "2025-12-22")
            _, fields, _ = run("2026-01-01", path)
        self.assertEqual(fields["ISO_WEEK"], "1")
        self.assertEqual(fields["GAP_DAYS"], "10")
        self.assertEqual(fields["DECISION"], "HEARTBEAT")

    def test_future_last_full_is_inside_the_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "2026-11-30")
            _, fields, _ = run("2026-11-23", path)
        self.assertEqual(fields["GAP_DAYS"], "-7")
        self.assertEqual(fields["DECISION"], "HEARTBEAT")

    def test_missing_or_unreadable_date_is_a_full_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "absent.md"
            invalid = self.write(tmp, "未実施", "invalid.md")
            empty = Path(tmp) / "empty.md"
            empty.write_text("日付行が無い\n", encoding="utf-8")
            for path in (missing, invalid, empty):
                code, fields, err = run("2026-11-23", path)
                self.assertEqual(err, "")
                self.assertEqual(code, 0)
                self.assertEqual(fields["LAST_FULL"], "none")
                self.assertEqual(fields["GAP_DAYS"], "none")
                self.assertEqual(fields["DECISION"], "FULL")

    def test_shipped_state_follows_the_same_gap(self):
        last = mod.parse_last_full(STATE.read_text(encoding="utf-8"))
        last_d = date.fromisoformat(last)
        _, same_day, _ = run(last, STATE)
        _, at_gap, _ = run((last_d + timedelta(days=13)).isoformat(), STATE)
        self.assertEqual(same_day["LAST_FULL"], last)
        self.assertEqual(same_day["GAP_DAYS"], "0")
        self.assertEqual(same_day["DECISION"], "HEARTBEAT")
        self.assertEqual(at_gap["GAP_DAYS"], "13")
        self.assertEqual(at_gap["DECISION"], "FULL")

    def test_missing_procedure_file_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script_dir = root / "scripts"
            script_dir.mkdir()
            script = script_dir / "glossary-cadence.py"
            shutil.copy(SCRIPT, script)
            (root / "CLAUDE.md").write_text("present\n", encoding="utf-8")
            code, fields, err = run("2026-11-23", None, script)
        self.assertEqual(code, 2)
        self.assertIn("ERROR=procedure files missing", err)
        self.assertEqual(fields["FILES_OK"], "false")
        self.assertEqual(fields["DECISION"], "FULL")

    def test_bad_today_override_does_not_print_a_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, "2026-11-09")
            code, fields, _ = run("2026/11/23", path)
        self.assertNotEqual(code, 0)
        self.assertNotIn("DECISION", fields)


if __name__ == "__main__":
    unittest.main()
