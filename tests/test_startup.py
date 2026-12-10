import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPOSITORY_ROOT / "API"


class StartupRegressionTests(unittest.TestCase):
    def test_django_system_check_completes(self):
        env = os.environ.copy()
        env["SECRET_KEY"] = "test-only-not-a-secret"
        result = subprocess.run(
            [sys.executable, "manage.py", "check", "--verbosity", "0"],
            cwd=API_ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            msg=f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )

    def test_taprepo_entrypoint_is_executable_and_help_has_no_database_side_effects(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "help-must-not-create.sqlite3"
            env = os.environ.copy()
            env["TAPREPO_DB_PATH"] = str(database)
            result = subprocess.run(
                [str(REPOSITORY_ROOT / "taprepo"), "--help"],
                cwd=REPOSITORY_ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertIn("Local-first TAPRepo", result.stdout)
            self.assertFalse(database.exists())

    def test_synthetic_benchmark_closes_verification_database(self):
        scratch_parent = Path(
            os.environ.get("TMPDIR", Path.home() / ".hermes" / "cache" / "scratch")
        )
        with tempfile.TemporaryDirectory(
            prefix="taprepo-benchmark-regression-", dir=scratch_parent
        ) as directory:
            scratch_dir = Path(directory) / "benchmark-scratch"
            env = os.environ.copy()
            env["PYTHONWARNINGS"] = "error::ResourceWarning"
            result = subprocess.run(
                [
                    sys.executable,
                    str(REPOSITORY_ROOT / "benchmarks" / "bench_taprepo.py"),
                    "--documents",
                    "1",
                    "--repetitions",
                    "5",
                    "--scratch-dir",
                    str(scratch_dir),
                ],
                cwd=REPOSITORY_ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
                timeout=180,
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}",
            )
            self.assertNotIn("ResourceWarning", result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["workload"]["records_verified"], 1)

    def test_legacy_cli_help_needs_neither_server_nor_credentials(self):
        env = os.environ.copy()
        for name in ("TAPREPO_URL", "TAPREPO_USER", "TAPREPO_PASS"):
            env.pop(name, None)
        for entrypoint in ("targets", "parameters"):
            with self.subTest(entrypoint=entrypoint):
                result = subprocess.run(
                    [sys.executable, str(REPOSITORY_ROOT / entrypoint), "--help"],
                    cwd=REPOSITORY_ROOT,
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(
                    result.returncode,
                    0,
                    msg=f"{entrypoint} failed:\n{result.stderr}",
                )


if __name__ == "__main__":
    unittest.main()
