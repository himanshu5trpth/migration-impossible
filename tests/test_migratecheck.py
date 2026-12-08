"""Unit and CLI integration tests for Migration Impossible (`migratecheck`)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TESTS_DIR.parent

# Resolve src/ or scripts/ depending on whether tests run inside raw working folder or gh/
SRC_CANDIDATES = [
    PROJECT_ROOT / "src",
    PROJECT_ROOT / "migration-impossible" / "scripts",
    PROJECT_ROOT / "skills" / "migratecheck" / "scripts",
]
SRC_DIR = next((p for p in SRC_CANDIDATES if (p / "migratecheck.py").is_file()), SRC_CANDIDATES[0])
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from engine.ddl_risk_analyzer import analyze_migrations  # noqa: E402
from engine.models import ROLLBACK_IRREVERSIBLE, ROLLBACK_SAFE, STATUS_FAIL, STATUS_NOT_RUN, STATUS_PASS, STATUS_WARNING  # noqa: E402
from engine.rehearsal_runner import run_rehearsal  # noqa: E402
from engine.rollback_planner import plan_rollback  # noqa: E402
from engine.target_guard import evaluate_target  # noqa: E402

DEMO_DIR = PROJECT_ROOT / "examples" / "monday-outage-migrations"
MIGRATECHECK_PY = SRC_DIR / "migratecheck.py"


class TargetGuardTests(unittest.TestCase):
    def test_blocks_cloud_and_production_hosts_fail_closed(self) -> None:
        blocked_dsns = [
            "postgres://app:secret@prod-db.abc123.us-east-1.rds.amazonaws.com:5432/prod",
            "postgresql://postgres:pw@db.xyzcompany.supabase.co:5432/postgres",
            "postgres://user:pw@ep-cool-darkness-12345.us-east-2.aws.neon.tech/neondb",
            "postgres://user:pw@203.0.113.42:5432/orders",
        ]
        for dsn in blocked_dsns:
            dec = evaluate_target("postgres-docker", dsn, disposable_docker=True, env={})
            self.assertFalse(dec.allowed, f"Expected cloud/remote DSN to be blocked: {dsn}")
            self.assertIsNotNone(dec.blocked_host)
            self.assertNotIn("secret", dec.target_dsn)

            # Even when engine=sqlite, passing a cloud DSN must be blocked fail-closed
            dec_sqlite = evaluate_target("sqlite", dsn, env={})
            self.assertFalse(dec_sqlite.allowed)

    def test_blocks_unconfirmed_local_postgres_and_non_disposable_env_url(self) -> None:
        dec_no_flag = evaluate_target(
            "postgres-docker",
            "postgresql://postgres:postgres@localhost:5432/rehearsal",
            disposable_docker=False,
            env={},
        )
        self.assertFalse(dec_no_flag.allowed)

        dec_env_prod = evaluate_target(
            "sqlite",
            None,
            env={"DATABASE_URL": "postgres://prod:pw@prod.rds.amazonaws.com:5432/main"},
        )
        self.assertFalse(dec_env_prod.allowed)

    def test_allows_explicit_disposable_targets(self) -> None:
        self.assertTrue(evaluate_target("static", None, env={}).allowed)
        self.assertTrue(evaluate_target("sqlite", None, env={}).allowed)
        self.assertTrue(evaluate_target("sqlite", "sqlite-memory", env={}).allowed)

        tmp_sqlite = str(Path(tempfile.gettempdir()) / "migratecheck_ephemeral_test.sqlite")
        self.assertTrue(evaluate_target("sqlite", tmp_sqlite, env={}).allowed)

        self.assertTrue(
            evaluate_target(
                "postgres-docker",
                "postgresql://postgres:postgres@127.0.0.1:5432/rehearsal",
                disposable_docker=True,
                env={},
            ).allowed
        )
        self.assertTrue(
            evaluate_target(
                "postgres-docker",
                "postgresql://postgres:postgres@localhost:5432/rehearsal",
                disposable_docker=False,
                env={"MIGRATECHECK_DISPOSABLE": "1"},
            ).allowed
        )


class DDLRiskAndRollbackTests(unittest.TestCase):
    def test_detects_all_major_lock_and_data_loss_hazards(self) -> None:
        sql = """
        CREATE INDEX idx_a ON items (name);
        ALTER TABLE items ADD COLUMN code TEXT NOT NULL;
        ALTER TABLE items ALTER COLUMN price TYPE BIGINT;
        ALTER TABLE items ADD CONSTRAINT chk_pos CHECK (price > 0);
        ALTER TABLE items DROP COLUMN legacy_note;
        UPDATE items SET flag = 1;
        LOCK TABLE items IN ACCESS EXCLUSIVE MODE;
        ALTER TABLE items RENAME COLUMN title TO heading;
        """
        with tempfile.TemporaryDirectory() as tmp:
            mig = Path(tmp) / "001_hazards.sql"
            mig.write_text(sql, encoding="utf-8")
            hazards, _ = analyze_migrations([mig], use_squawk=False)
            rules = {h.rule_id for h in hazards}
            self.assertEqual(
                rules,
                {"MIG-01", "MIG-02", "MIG-03", "MIG-04", "MIG-05", "MIG-06", "MIG-07", "MIG-08"},
            )

    def test_optional_squawk_findings_merge_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mig = Path(tmp) / "001_clean.sql"
            mig.write_text("CREATE TABLE demo (id INTEGER PRIMARY KEY);", encoding="utf-8")
            fake_out = json.dumps([{"rule_name": "prefer-bigint-over-int", "message": "Use bigint", "file": mig.name, "line": 1}])
            completed = mock.Mock(stdout=fake_out, stderr="", returncode=1)
            with mock.patch("engine.ddl_risk_analyzer.detect_squawk", return_value="squawk"):
                with mock.patch("engine.ddl_risk_analyzer.subprocess.run", return_value=completed):
                    hazards, used = analyze_migrations([mig], use_squawk=True)
            self.assertTrue(used)
            self.assertTrue(any(h.source == "squawk" and "prefer-bigint-over-int" in h.rule_id for h in hazards))

    def test_rollback_flags_irreversible_even_with_down_script(self) -> None:
        risky = DEMO_DIR / "002_risky_alter.sql"
        hazards, _ = analyze_migrations([risky], use_squawk=False)
        verdict = plan_rollback([risky], hazards)
        self.assertEqual(verdict.overall_classification, ROLLBACK_IRREVERSIBLE)
        self.assertEqual(verdict.status, STATUS_FAIL)
        self.assertIn("CANNOT restore lost row values", verdict.steps[0].reason)
        self.assertTrue(any("CANNOT prove production lock duration" in c for c in verdict.caveats))

    def test_safe_expand_contract_has_zero_hazards_and_safe_rollback(self) -> None:
        safe = DEMO_DIR / "002_safe_expand_contract.sql"
        hazards, _ = analyze_migrations([safe], use_squawk=False)
        self.assertEqual(hazards, [])
        verdict = plan_rollback([safe], hazards)
        self.assertEqual(verdict.overall_classification, ROLLBACK_SAFE)
        self.assertEqual(verdict.status, STATUS_PASS)


class RehearsalSandboxTests(unittest.TestCase):
    def test_risky_migration_fails_sqlite_rehearsal_and_invariants(self) -> None:
        target = evaluate_target("sqlite", None, env={})
        res = run_rehearsal(
            [DEMO_DIR / "001_baseline.sql", DEMO_DIR / "002_risky_alter.sql"],
            target,
            seed_file=DEMO_DIR / "seed_synthetic.sql",
            invariants_file=DEMO_DIR / "invariants.json",
            dry_run=False,
        )
        self.assertEqual(res.status, STATUS_FAIL)
        self.assertEqual(res.failed_file, "002_risky_alter.sql")
        self.assertIn("NOT NULL", res.error_message or "")

    def test_safe_expand_contract_passes_sqlite_rehearsal_and_invariants(self) -> None:
        target = evaluate_target("sqlite", None, env={})
        res = run_rehearsal(
            [DEMO_DIR / "001_baseline.sql", DEMO_DIR / "002_safe_expand_contract.sql"],
            target,
            seed_file=DEMO_DIR / "seed_synthetic.sql",
            invariants_file=DEMO_DIR / "invariants.json",
            dry_run=False,
        )
        self.assertEqual(res.status, STATUS_PASS)
        self.assertIsNone(res.failed_file)
        self.assertTrue(all(inv.status == STATUS_PASS for inv in res.invariants))
        self.assertEqual(res.schema_diff.row_counts_after["users"], 4)
        self.assertEqual(res.schema_diff.row_counts_after["orders"], 5)

    def test_dry_run_stays_static_without_running_sql(self) -> None:
        target = evaluate_target("sqlite", None, env={})
        res = run_rehearsal(
            [DEMO_DIR / "001_baseline.sql", DEMO_DIR / "002_risky_alter.sql"],
            target,
            seed_file=DEMO_DIR / "seed_synthetic.sql",
            dry_run=True,
        )
        self.assertEqual(res.status, STATUS_NOT_RUN)
        self.assertTrue(res.dry_run)
        self.assertEqual(res.executed_files, [])


class CLIIntegrationTests(unittest.TestCase):
    def _run_cli(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(MIGRATECHECK_PY), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def test_help_version_doctor_and_demo(self) -> None:
        self.assertEqual(self._run_cli(["--help"]).returncode, 0)
        ver = self._run_cli(["--version"])
        self.assertEqual(ver.returncode, 0)
        self.assertIn("migratecheck", ver.stdout)

        doc = self._run_cli(["doctor", "--format", "json"])
        self.assertEqual(doc.returncode, 0)
        data = json.loads(doc.stdout)
        self.assertTrue(data["zero_dependency_core"])

        demo_fail = self._run_cli(["demo", "--fail-on-risk"])
        self.assertEqual(demo_fail.returncode, 1)

    def test_cli_blocks_cloud_dsn_with_exit_code_2(self) -> None:
        proc = self._run_cli(
            [
                "rehearse",
                "--migrations",
                str(DEMO_DIR / "001_baseline.sql"),
                "--engine",
                "postgres-docker",
                "--target-dsn",
                "postgres://u:p@prod.rds.amazonaws.com:5432/app",
                "--disposable-docker",
            ]
        )
        self.assertEqual(proc.returncode, 2)

    def test_cli_dry_run_does_not_write_output_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "dossier.html"
            proc = self._run_cli(
                [
                    "report",
                    "--migrations",
                    str(DEMO_DIR / "001_baseline.sql"),
                    str(DEMO_DIR / "002_safe_expand_contract.sql"),
                    "--format",
                    "html",
                    "--output",
                    str(out_file),
                    "--dry-run",
                ]
            )
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(out_file.exists())
            self.assertIn("[dry-run]", proc.stdout)

    def test_cli_outputs_html_markdown_json_and_install_host(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            html_out = tmp_p / "dossier.html"
            cfg_file = tmp_p / "cfg.json"
            cfg_file.write_text(json.dumps({"verbose": True}), encoding="utf-8")

            proc_html = self._run_cli(
                [
                    "scan",
                    "--migrations",
                    str(DEMO_DIR / "001_baseline.sql"),
                    str(DEMO_DIR / "002_safe_expand_contract.sql"),
                    "--seed",
                    str(DEMO_DIR / "seed_synthetic.sql"),
                    "--invariants",
                    str(DEMO_DIR / "invariants.json"),
                    "--config",
                    str(cfg_file),
                    "--format",
                    "html",
                    "--output",
                    str(html_out),
                    "--fail-on-risk",
                ]
            )
            self.assertEqual(proc_html.returncode, 0, proc_html.stderr)
            self.assertTrue(html_out.is_file())
            html_text = html_out.read_text(encoding="utf-8")
            self.assertIn("DDL Rehearsal Dossier", html_text)
            self.assertIn("LASER GRID CLEARED", html_text)

            proc_md = self._run_cli(
                [
                    "rollback-plan",
                    "--migrations",
                    str(DEMO_DIR / "002_risky_alter.sql"),
                    "--format",
                    "markdown",
                ]
            )
            self.assertEqual(proc_md.returncode, 0)
            self.assertIn("IRREVERSIBLE_DATA_LOSS", proc_md.stdout)

            ws = tmp_p / "workspace"
            ws.mkdir()
            proc_inst = self._run_cli(["install-host", "antigravity", "--workspace", str(ws)])
            self.assertEqual(proc_inst.returncode, 0, proc_inst.stderr)
            self.assertTrue((ws / ".agents" / "skills" / "migratecheck" / "SKILL.md").is_file())


if __name__ == "__main__":
    unittest.main()
