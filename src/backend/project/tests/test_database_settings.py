"""Tests for the supported application database configuration."""

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from project.settings.database import _build_default_db_config


class DatabaseSettingsTests(SimpleTestCase):
    """Verify that public deployments use PostgreSQL exclusively."""

    def test_postgresql_url_is_accepted(self) -> None:
        config = _build_default_db_config(
            "postgresql://hyperfilelens:secret@postgres:5432/hyperfilelens"
        )

        self.assertEqual(config["ENGINE"], "project.db.backends.postgresql")
        self.assertEqual(config["CONN_MAX_AGE"], 0)
        self.assertEqual(config["OPTIONS"]["connect_timeout"], 60)

    def test_explicit_jit_mode_preserves_default_statement_timeout(self) -> None:
        url = "postgresql://hyperfilelens@postgres:5432/hyperfilelens"
        for mode in ("off", "on"):
            with self.subTest(mode=mode):
                config = _build_default_db_config(url, jit=mode)
                self.assertEqual(
                    config["OPTIONS"]["options"], f"-c statement_timeout=300000 -c jit={mode}",
                )

    def test_jit_inherit_keeps_url_options_and_explicit_mode_is_appended(self) -> None:
        url = "postgresql://hyperfilelens@postgres:5432/hyperfilelens?options=-c%20statement_timeout%3D42"
        explicit = _build_default_db_config(url, jit="off")
        inherit = _build_default_db_config(url, jit="inherit")
        self.assertEqual(explicit["OPTIONS"]["options"], "-c statement_timeout=42 -c jit=off")
        self.assertEqual(inherit["OPTIONS"]["options"], "-c statement_timeout=42")

    def test_invalid_jit_mode_is_rejected(self) -> None:
        with self.assertRaisesRegex(ImproperlyConfigured, "HFL_POSTGRES_JIT"):
            _build_default_db_config("postgresql://hyperfilelens@postgres/hyperfilelens", jit="invalid")

    def test_sqlite_url_is_rejected(self) -> None:
        with self.assertRaisesRegex(ImproperlyConfigured, "PostgreSQL only"):
            _build_default_db_config("sqlite:////tmp/hyperfilelens.sqlite3")

    def test_mysql_url_is_rejected(self) -> None:
        with self.assertRaisesRegex(ImproperlyConfigured, "PostgreSQL only"):
            _build_default_db_config(
                "mysql://hyperfilelens:secret@mysql:3306/hyperfilelens"
            )
