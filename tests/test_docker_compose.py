"""Guards on docker-compose.yml: the database must not be exposed to the network."""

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
