"""Guards on the Docker setup: an unexposed database and no well-known admin password."""

import os
import shutil
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _compose() -> dict:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text())


def test_postgres_port_is_bound_to_loopback():
    ports = _compose()["services"]["postgres"]["ports"]
    assert ports, "postgres should publish a port for tools on the Docker host"
    for mapping in ports:
        assert mapping.startswith("127.0.0.1:"), (
            f"PostgreSQL port mapping {mapping!r} is reachable from the network; "
            "bind it to 127.0.0.1"
        )


def test_app_database_url_uses_postgres_password():
    """Changing POSTGRES_PASSWORD must change the app's connection string too."""
    services = _compose()["services"]
    db_password = services["postgres"]["environment"]["POSTGRES_PASSWORD"]
    url = services["app"]["environment"]["DATABASE_URL"]
    # Same variable and the same default on both sides.
    assert db_password == "${POSTGRES_PASSWORD:-minimdm}"
    assert url == "postgresql://minimdm:${POSTGRES_PASSWORD:-minimdm}@postgres:5432/minimdm"


def test_env_docker_lists_postgres_password():
    lines = (ROOT / ".env.docker").read_text().splitlines()
    assert any(line.startswith("POSTGRES_PASSWORD=") for line in lines)


def test_env_docker_ships_no_admin_password():
    lines = (ROOT / ".env.docker").read_text().splitlines()
    assert "ADMIN_PASSWORD=" in lines


def _run_setup(folder: Path) -> str:
    """Run scripts/docker-setup.sh in `folder` with a `docker` that does nothing."""
    bin_dir = folder / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text("#!/bin/sh\nexit 0\n")
    docker.chmod(0o755)
    shutil.copy(ROOT / ".env.docker", folder / ".env.docker")
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "docker-setup.sh")],
        cwd=folder, capture_output=True, text=True, check=True,
        env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
    )
    return result.stdout


def _admin_password(folder: Path) -> str:
    lines = (folder / ".env").read_text().splitlines()
    return next(line.split("=", 1)[1] for line in lines if line.startswith("ADMIN_PASSWORD="))


def test_setup_script_generates_an_admin_password(tmp_path):
    passwords = []
    for name in ("first", "second"):
        folder = tmp_path / name
        folder.mkdir()
        output = _run_setup(folder)
        password = _admin_password(folder)
        assert len(password) == 20 and password.isalnum()
        assert password not in output  # kept out of terminal logs
        passwords.append(password)
    assert passwords[0] != passwords[1]


def test_setup_script_keeps_an_existing_env(tmp_path):
    (tmp_path / ".env").write_text("ADMIN_PASSWORD=mine\n")
    _run_setup(tmp_path)
    assert (tmp_path / ".env").read_text() == "ADMIN_PASSWORD=mine\n"
