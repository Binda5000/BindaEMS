"""Tests von ``export_incident``: Konfiguration und Datenbank unter ``tmp_path``, InfluxDB und core
per ``respx`` gemockt, nur erfundene Werte."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
import yaml

from bindaems.app.db.engine import DB_FILENAME, migrate, open_database
from bindaems.tools.export_incident import main

TOKEN = "t" * 32
HA_TOKEN = "ha-geheim-42"
INFLUX = "http://influx.lan:8086/query"
CORE = "http://ems-core:8081"


@pytest.fixture(autouse=True)
def _secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BINDAEMS_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("BINDAEMS_HA_TOKEN", HA_TOKEN)
    monkeypatch.delenv("BINDAEMS_INFLUX_PASSWORD", raising=False)


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    raw = yaml.safe_load(Path("deploy/config.example.yaml").read_text(encoding="utf-8"))
    raw["app"] = {**(raw.get("app") or {}), "data_dir": str(tmp_path / "data")}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    (tmp_path / "data").mkdir()
    engine = open_database(tmp_path / "data" / DB_FILENAME)
    migrate(engine)
    engine.dispose()
    return path


def _influx_handler(request: httpx.Request) -> httpx.Response:
    query = request.content.decode()
    if "SHOW" in query:
        series = [{"name": "measurements", "columns": ["name"], "values": [["power"]]}]
    else:
        now_ms = int(datetime.now(UTC).timestamp() * 1000) - 600_000
        series = [
            {
                "name": "power",
                "tags": {},
                "columns": ["time", "pv_w"],
                "values": [[now_ms, 1234.0]],
            }
        ]
    return httpx.Response(200, json={"results": [{"series": series}]})


def mock_world(router: respx.MockRouter, *, influx_up: bool = True) -> None:
    if influx_up:
        router.post(INFLUX).mock(side_effect=_influx_handler)
    else:
        router.post(INFLUX).mock(side_effect=httpx.ConnectError("weg"))
    router.get(f"{CORE}/v1/health").respond(json={"version": "9"})
    router.get(f"{CORE}/v1/intent").respond(json={"intent": None})
    router.get(f"{CORE}/v1/decisions").respond(json={"decisions": [], "more": False})


def _package(out: str) -> Path:
    line = next(item for item in out.splitlines() if item.startswith("Paket: "))
    return Path(line.removeprefix("Paket: ").rsplit(" (", 1)[0])


def test_cli_writes_package_end_to_end(
    config_file: Path,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mock_world(respx_mock)
    now = datetime.now().astimezone()
    log = tmp_path / "core.log"
    log.write_text(
        f'ems-core-1  | {{"timestamp": "{datetime.now(UTC).isoformat()}", "event": "x '
        f'{HA_TOKEN}"}}\n',
        encoding="utf-8",
    )
    code = main(
        [
            "--config",
            str(config_file),
            "--von",
            (now - timedelta(minutes=30)).isoformat(),
            "--bis",
            now.isoformat(),
            "--notiz",
            f"Test {TOKEN}",
            "--logs-core",
            str(log),
            "--out",
            str(tmp_path / "out.zip"),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    path = _package(out)
    assert path == tmp_path / "out.zip"
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        assert "manifest.json" in names and "messwerte/power.csv" in names
        assert "logs/ems-core.log" in names
        for name in names:
            data = archive.read(name).decode("utf-8", errors="replace")
            assert HA_TOKEN not in data and TOKEN not in data, name
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["quelle"] == "cli"
    assert f"({len(manifest['teile'])} Teile, {len(manifest['fehlend'])} fehlend)" in out


def test_docker_log_prefix_is_stripped(
    config_file: Path,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mock_world(respx_mock)
    stamp = datetime.now(UTC).isoformat()
    line = f'ems-core-1  | {{"timestamp": "{stamp}", "event": "hallo"}}\n'
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(line.encode())))
    code = main(["--config", str(config_file), "--logs-core", "-", "--out", str(tmp_path)])
    assert code == 0
    with zipfile.ZipFile(_package(capsys.readouterr().out)) as archive:
        text = archive.read("logs/ems-core.log").decode()
    assert text.startswith('{"timestamp"') and "ems-core-1" not in text


def test_both_logs_from_stdin_exit_2(config_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--config", str(config_file), "--logs-core", "-", "--logs-app", "-"])
    assert code == 2 and "höchstens ein Log" in capsys.readouterr().err


def test_um_and_spanne(
    config_file: Path,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mock_world(respx_mock)
    code = main(
        [
            "--config",
            str(config_file),
            "--um",
            "2026-12-05 18:30",
            "--spanne",
            "30",
            "--out",
            str(tmp_path / "um.zip"),
        ]
    )
    assert code == 0
    with zipfile.ZipFile(_package(capsys.readouterr().out)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["von"] == "2026-12-05T17:00:00Z"  # 18:00 lokal (MEZ)
    assert manifest["bis"] == "2026-12-05T18:00:00Z"


def test_default_out_is_data_dir_vorfall(
    config_file: Path,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mock_world(respx_mock)
    code = main(
        ["--config", str(config_file), "--von", "2026-12-05 18:00", "--bis", "2026-12-05 19:00"]
    )
    path = _package(capsys.readouterr().out)
    assert code == 0
    assert path == tmp_path / "data" / "vorfall" / "bindaems-vorfall-2026-12-05-1800-bis-1900.zip"
    assert path.is_file()


@pytest.mark.parametrize(
    "extra",
    [
        ["--von", "2026-11-01 00:00", "--bis", "2026-11-09 00:00"],  # 8 Tage
        ["--von", "2026-12-05 19:00", "--bis", "2026-12-05 18:00"],
        ["--von", "gestern", "--bis", "heute"],
        ["--von", "2026-12-05 18:00"],
        ["--um", "2026-12-05 18:00", "--spanne", "30", "--von", "2026-12-05 17:00"],
        ["--um", "2026-12-05 18:00"],
        ["--um", "2026-12-05 18:00", "--spanne", "0"],
        ["--um", "2026-12-05 18:00", "--spanne", "abc"],
    ],
)
def test_invalid_window_exit_2(
    config_file: Path, extra: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["--config", str(config_file), *extra])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.err and not captured.out


def test_missing_database_exit_2(
    config_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "data" / DB_FILENAME).unlink()
    code = main(["--config", str(config_file)])
    assert code == 2 and "Datenbank nicht gefunden" in capsys.readouterr().err


def test_invalid_config_and_secrets_exit_2(
    config_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--config", str(tmp_path / "gibt-es-nicht.yaml")]) == 2
    monkeypatch.delenv("BINDAEMS_INTERNAL_TOKEN")
    assert main(["--config", str(config_file)]) == 2
    assert "Secrets" in capsys.readouterr().err


def test_out_with_trailing_slash_creates_missing_directory(
    config_file: Path,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """vorfall.sh übergibt ``--out /data/vorfall/``: das Verzeichnis fehlt auf frischen Anlagen."""
    mock_world(respx_mock)
    target = tmp_path / "frisch" / "vorfall"
    code = main(
        [
            "--config",
            str(config_file),
            "--von",
            "2026-12-05 18:00",
            "--bis",
            "2026-12-05 19:00",
            "--out",
            f"{target}{os.sep}",
        ]
    )
    path = _package(capsys.readouterr().out)
    assert code == 0
    assert target.is_dir()
    assert path == target / "bindaems-vorfall-2026-12-05-1800-bis-1900.zip"
    assert path.is_file()


def test_invalid_secrets_never_echo_the_value(
    config_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    short = "zu-kurzes-geheimnis"
    monkeypatch.setenv("BINDAEMS_INTERNAL_TOKEN", short)
    assert main(["--config", str(config_file)]) == 2
    err = capsys.readouterr().err
    assert "Secrets ungültig" in err
    assert short not in err


def test_unwritable_target_exit_2(
    config_file: Path,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mock_world(respx_mock)
    blocker = tmp_path / "datei"
    blocker.write_text("x")
    code = main(["--config", str(config_file), "--out", str(blocker / "p.zip")])
    assert code == 2 and "Paket nicht geschrieben" in capsys.readouterr().err


def test_influx_down_still_exit_0_and_reports_incomplete(
    config_file: Path,
    tmp_path: Path,
    respx_mock: respx.MockRouter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mock_world(respx_mock, influx_up=False)
    code = main(["--config", str(config_file), "--out", str(tmp_path / "p.zip")])
    out = capsys.readouterr().out
    assert code == 0
    assert "unvollständig: messwerte: " in out
    assert "fehlend)" in out


# --- deploy/vorfall.sh ---------------------------------------------------------------------

SCRIPT = Path("deploy/vorfall.sh")


def test_vorfall_sh_is_executable_and_strict() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert SCRIPT.stat().st_mode & stat.S_IXUSR
    assert text.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in text


def test_vorfall_sh_syntax_and_never_reads_env_file() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)  # noqa: S603, S607
    code = "\n".join(
        line for line in SCRIPT.read_text(encoding="utf-8").splitlines() if not line.startswith("#")
    )
    assert ".env" not in code


def test_vorfall_sh_usage_without_arguments() -> None:
    result = subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        env=os.environ,
    )
    assert result.returncode == 2 and "Aufruf" in result.stderr


_DOCKER_STUB = r"""#!/usr/bin/env bash
# Ersatz für docker: protokolliert jeden Aufruf (ein Argument pro Zeile) und spielt die Antworten.
{
  printf 'CALL'
  for a in "$@"; do printf '\t%s' "$a"; done
  printf '\n'
} >>"$STUB_LOG"
if [[ "$1 $2" == "compose exec" && "$*" == *export_incident* ]]; then
  echo "Paket: /data/vorfall/x y.zip (3 Teile, 0 fehlend)"
elif [[ "$1 $2" == "compose cp" && "$3" != ems-app:* ]]; then
  printf 'MODE\t%s\n' "$(stat -c %a "$3")" >>"$STUB_LOG"
elif [[ "$1 $2" == "compose cp" && "$3" == ems-app:* ]]; then
  printf 'zip' >"${@: -1}/$(basename "${3#ems-app:}")"
fi
"""


def test_vorfall_sh_cleans_container_and_writes_package_to_callers_dir(tmp_path: Path) -> None:
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    script = deploy / "vorfall.sh"
    script.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(_DOCKER_STUB, encoding="utf-8")
    stub.chmod(0o755)
    caller = tmp_path / "caller"
    caller.mkdir()
    log = tmp_path / "calls.log"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STUB_LOG": str(log),
    }
    result = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "bash",
            str(script),
            "2026-12-05 18:00",
            "2026-12-05 19:00",
            "e-Golf lädt ohne Überschuss",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=caller,
    )
    assert result.returncode == 0, result.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    calls = [line.split("\t")[1:] for line in lines if line.startswith("CALL")]
    # Log-Kopien sind für ems lesbar (mktemp/umask 077 allein wären 600).
    modes = [line.split("\t")[1] for line in lines if line.startswith("MODE")]
    assert modes and all(int(m, 8) & 0o044 == 0o044 for m in modes)
    # Das Paket liegt im Ordner des Aufrufers, nicht neben dem Skript.
    assert (caller / "x y.zip").is_file()
    assert not (deploy / "x y.zip").exists()
    # Die Notiz mit Leerzeichen kommt als ein Argument an.
    export = next(c for c in calls if "bindaems.tools.export_incident" in c)
    assert export[export.index("--notiz") + 1] == "e-Golf lädt ohne Überschuss"
    # Container-Aufräumen als root (die Dateien aus `cp` gehören root, die app läuft als ems).
    core_log = "/tmp/vorfall-ems-core.log"  # noqa: S108
    app_log = "/tmp/vorfall-ems-app.log"  # noqa: S108
    root_rm = [c for c in calls if c[:4] == ["compose", "exec", "-T", "-u"] and "rm" in c]
    assert root_rm and all(c[4] == "root" for c in root_rm)
    assert any(core_log in c for c in root_rm)
    assert any(app_log in c for c in root_rm)
    # Das ZIP im Container wird nach erfolgreichem Kopieren entfernt.
    zip_removals = [c for c in root_rm if "/data/vorfall/x y.zip" in c]
    assert zip_removals
    copy_idx = next(
        i
        for i, c in enumerate(calls)
        if c[:2] == ["compose", "cp"] and c[2].startswith("ems-app:/data")
    )
    assert calls.index(zip_removals[-1]) > copy_idx


def test_vorfall_sh_converts_times_as_vienna_regardless_of_vm_timezone(tmp_path: Path) -> None:
    """Auf einer VM in UTC gelten die Eingaben trotzdem als Europe/Vienna (Dezember: +01:00)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(_DOCKER_STUB, encoding="utf-8")
    stub.chmod(0o755)
    caller = tmp_path / "caller"
    caller.mkdir()
    log = tmp_path / "calls.log"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STUB_LOG": str(log),
        "TZ": "UTC",
    }
    result = subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT.resolve()), "2026-12-05 18:00", "2026-12-05 19:00"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=caller,
    )
    assert result.returncode == 0, result.stderr
    calls = [
        line.split("\t")[1:]
        for line in log.read_text(encoding="utf-8").splitlines()
        if "CALL" in line
    ]
    export = next(c for c in calls if "bindaems.tools.export_incident" in c)
    assert export[export.index("--von") + 1] == "2026-12-05T18:00:00+01:00"
    assert export[export.index("--bis") + 1] == "2026-12-05T19:00:00+01:00"
    since = next(c for c in calls if "--since" in c)
    assert since[since.index("--since") + 1] == "2026-12-05T18:00:00+01:00"
    assert since[since.index("--until") + 1] == "2026-12-05T19:00:00+01:00"
