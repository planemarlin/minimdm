# Docker Setup for miniMDM

This guide explains how to run miniMDM using Docker and Docker Compose.

## Prerequisites

- Docker (v20.10+)
- Docker Compose (v2.0+)

The app image is built on Python 3.13 (`python:3.13-slim`) and the Compose file runs PostgreSQL 16 (`postgres:16-alpine`); both combinations are covered by CI (see [Tested versions](testing.md#tested-versions)). You do not need Python or PostgreSQL installed on the host.

## Quick Start

### Option 1: Automated Setup (Recommended)

```bash
./scripts/docker-setup.sh
```

This script will:
1. Verify Docker and Docker Compose are installed
2. Copy `.env.docker` to `.env` with a random admin password (if `.env` doesn't exist). Log in as `admin` with the `ADMIN_PASSWORD` found in `.env`
3. Build Docker images
4. Start all services
5. Verify the database connection

### Option 2: Manual Setup

1. **Prepare the environment file:**
   ```bash
   cp .env.docker .env
   ```

   Edit `.env` to update security settings, especially:
   - `SECRET_KEY` - Change from the default placeholder. While it is unchanged miniMDM logs an error at startup, and anyone who knows the placeholder can forge login tokens
   - `ADMIN_USERNAME` and `ADMIN_PASSWORD` - The template leaves `ADMIN_PASSWORD` empty. Set a strong password (12+ characters) **before the first `docker compose up`**: the admin account is created from these values on first start, and no account is created while the password is empty

2. **Build and start services:**
   ```bash
   docker compose up -d
   ```

3. **Verify services are running:**
   ```bash
   docker compose ps
   ```

## Service Details

### PostgreSQL
- **Container**: minimdm-postgres
- **Host**: postgres (within Docker network)
- **Port**: 5432, published on the host's loopback interface only (`127.0.0.1`), so tools on the Docker host can connect but other machines cannot — see [Production Considerations](#production-considerations)
- **Database**: minimdm
- **User**: minimdm
- **Password**: `POSTGRES_PASSWORD` from `.env` (default: `minimdm`)
- **Volume**: `postgres_data` (persistent storage)

### miniMDM Application
- **Container**: minimdm-app
- **Host**: http://localhost:8000
- **API Documentation**: http://localhost:8000/docs
- **Depends on**: PostgreSQL service

## Common Tasks

### View Logs
```bash
# All services
docker compose logs -f

# Specific service
docker compose logs -f postgres
docker compose logs -f app
```

### Stop Services
```bash
# Stop but keep volumes
docker compose down

# Stop and remove volumes (destructive)
docker compose down -v
```

### Restart Services
```bash
docker compose restart
```

### Execute Commands in Running Container
```bash
# Run a command in the app container
docker compose exec app <command>

# Access PostgreSQL prompt
docker compose exec postgres psql -U minimdm -d minimdm
```

### Rebuild Images
```bash
docker compose build --no-cache
```

## Environment Variables

All environment variables can be set in `.env`. Key variables:

- `DATABASE_URL`: PostgreSQL connection string. In Docker, `docker-compose.yml` builds it for the app container from `POSTGRES_PASSWORD`, so a `DATABASE_URL` line in `.env` has no effect there
- `POSTGRES_PASSWORD`: Password of the `minimdm` database user (default: `minimdm`). Used for both the database and the app's connection, so this is the only place to change it. Use letters and digits, or URL-encode special characters, because it becomes part of a URL. It is applied when the database volume is first created; see [Changing the database password](#changing-the-database-password)
- `CONFIG_FILE`: Path to miniMDM config file (default: `config/minimdm.yaml`)
- `SECRET_KEY`: JWT secret key (⚠️ Change in production!)
- `ADMIN_USERNAME`: Initial admin user (created on first run)
- `ADMIN_PASSWORD`: Initial admin password, used to create the admin account on first start only. `.env.docker` leaves it empty and `scripts/docker-setup.sh` generates one. If it is empty, no admin is created and a warning is logged; a password shorter than 12 characters is accepted and logged as an error
- `DEBUG`: Enable debug logging (default: `false`)
- `PORT`: Port the app listens on **inside** the container (default: `8000`)
- `APP_PORT`: Host port mapped to the app container (default: `8000`) — set this in `.env` to change the port you access miniMDM on, rather than editing `docker-compose.yml`
- `POSTGRES_PORT`: Host port mapped to the PostgreSQL container, on `127.0.0.1` only (default: `5432`)

## Database Initialization

The PostgreSQL service automatically:
1. Creates the `minimdm` database
2. Creates the `minimdm` user with the password from `POSTGRES_PASSWORD` (default `minimdm`)

The miniMDM application automatically creates required tables and schemas on startup via SQLAlchemy.

### Changing the database password

PostgreSQL only reads `POSTGRES_PASSWORD` when it first creates the database volume. For a fresh installation, set it in `.env` before the first `docker compose up`. On an installation that already has data, setting it in `.env` alone would make the app use a password the database does not have, so change it in the database first:

```bash
docker compose exec postgres psql -U minimdm -d minimdm -c "ALTER USER minimdm PASSWORD 'new-password'"
# put POSTGRES_PASSWORD=new-password in .env, then:
docker compose up -d
```

`docker compose up -d` recreates the app container with the new connection string. Pick a password of letters and digits, or URL-encode special characters.

## Troubleshooting

### "Cannot connect to database"
Ensure PostgreSQL has started:
```bash
docker compose logs postgres
docker compose ps postgres
```

The app service waits for a healthcheck, so if PostgreSQL isn't ready, the app won't start.

### "Permission denied" on `scripts/docker-setup.sh`
Make the script executable:
```bash
chmod +x scripts/docker-setup.sh
```

### "Port 5432 already in use"
PostgreSQL port is already taken. Either:
1. Stop the conflicting service
2. Set `POSTGRES_PORT` in `.env` (e.g., `POSTGRES_PORT=5433`) and restart

### "Port 8000 already in use"
Application port is already taken. Either:
1. Stop the conflicting service
2. Set `APP_PORT` in `.env` (e.g., `APP_PORT=8001`) and restart

Don't edit the port mapping directly in `docker-compose.yml` — that file is tracked in the repo and a hand edit will conflict with future upgrades. See [upgrading.md](upgrading.md#keeping-local-customizations-across-upgrades) for the supported ways to customize it.

## Development

For development with live code reload:
```bash
docker compose up app
```

The `app` service has code mounted as a volume with `--reload` enabled, so changes to Python files will automatically restart the server.

## Production Considerations

⚠️ **DO NOT use the defaults for production!**

`docker-compose.yml` is a development setup: it runs the app with `--reload` and mounts the project folder into the container.

Before deploying to production:
1. Change `SECRET_KEY` to a strong random value
2. Change `ADMIN_USERNAME` and `ADMIN_PASSWORD` to secure credentials
3. Set `DEBUG=false`
4. Set a strong `POSTGRES_PASSWORD` in `.env` (not the default `minimdm`)
5. Use a proper secret management system for sensitive values
6. Configure proper networking. PostgreSQL is published on `127.0.0.1` only, so it is not reachable from other machines. To let another machine connect (not recommended), add a `docker-compose.override.yml` with `ports: !override ["<host-ip>:5432:5432"]` (Docker Compose 2.24+) and restrict access with a firewall. The application port (`APP_PORT`) is published on all interfaces: put a reverse proxy with HTTPS in front of it (see [deployment.md](deployment.md))
7. Enable HTTPS
8. Set up proper backups for the `postgres_data` volume
9. Review and configure resource limits in `docker-compose.yml`

## Network

Services communicate over the `minimdm-network` bridge network:
- PostgreSQL is accessible as `postgres:5432` from the app container
- The app exposes port `8000` on the host for external access
