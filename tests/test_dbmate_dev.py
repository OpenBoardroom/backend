"""scripts/dbmate-dev.sh: dbmate against the local Compose database, never production."""

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "dbmate-dev.sh"
LOCAL = "postgres://obr_owner:obr_owner_local@127.0.0.1:5432/openboardroom?sslmode=disable"
PROD = "postgres://obr_owner:secret@prod.example.com:5432/openboardroom?sslmode=require"


def _run(
    tmp_path: Path, *args: str, exit_code: int = 0
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the wrapper with a fake dbmate that records its arguments, one per line.

    The working directory holds a `.env` naming production, and `DATABASE_URL`
    points there too, as they might on Quinn's laptop.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    argv_file = tmp_path / "argv"
    fake = bin_dir / "dbmate"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{argv_file}"\nexit {exit_code}\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    work = tmp_path / "work"
    work.mkdir()
    (work / ".env").write_text(f"DATABASE_URL={PROD}\n")
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "DATABASE_URL": PROD}
    result = subprocess.run([str(SCRIPT), *args], cwd=work, env=env, capture_output=True, text=True)
    return result, argv_file.read_text().splitlines()


def test_targets_the_local_database_whatever_the_environment_says(tmp_path: Path) -> None:
    result, argv = _run(tmp_path, "status")
    assert result.returncode == 0, result.stderr
    assert argv[argv.index("--url") + 1] == LOCAL
    assert not any(PROD in a or "prod.example.com" in a for a in argv)
    # dbmate reads `.env` unless told otherwise; /dev/null means it reads nothing.
    assert argv[argv.index("--env-file") + 1] == "/dev/null"
    assert "--no-dump-schema" in argv


def test_finds_the_migrations_from_any_directory(tmp_path: Path) -> None:
    _, argv = _run(tmp_path, "status")
    migrations = Path(argv[argv.index("--migrations-dir") + 1])
    assert migrations.is_absolute()
    assert migrations == ROOT / "db" / "migrations"


def test_passes_the_command_through_unchanged_and_last(tmp_path: Path) -> None:
    _, argv = _run(tmp_path, "status", "--wait")
    assert argv[-2:] == ["status", "--wait"]


def test_exits_with_dbmates_status(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, "up", exit_code=3)
    assert result.returncode == 3
