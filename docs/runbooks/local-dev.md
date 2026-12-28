# Run QuantDesk on your computer with VS Code

This guide starts from nothing and ends with the app running in your browser.
Every port stays on your computer. Nothing is open to the internet.

---

## What you need to install

| Program | Version | Where to get it |
|---|---|---|
| VS Code | latest | https://code.visualstudio.com |
| Docker Desktop | latest | https://www.docker.com/products/docker-desktop |
| Git | latest | https://git-scm.com |
| Python | 3.13 | https://www.python.org/downloads (only for running outside Docker) |
| Node.js | 22 | https://nodejs.org (only for frontend development) |
| uv | latest | https://docs.astral.sh/uv/getting-started/installation |

**Docker Desktop** runs everything: the database, Redis, the backend and the frontend.
You do not need Python or Node.js installed on your computer if you use Docker alone.

---

## Step 1. Install Docker Desktop

### Windows

1. Download Docker Desktop from https://www.docker.com/products/docker-desktop
2. Run the installer. It enables WSL 2 (Windows Subsystem for Linux) if needed.
3. Restart your computer when asked.
4. Open Docker Desktop and wait until the whale icon in the system tray is steady (not moving).
5. Open a terminal (PowerShell or Command Prompt) and run:
   ```
   docker --version
   docker compose version
   ```
   Both should answer with a version number.

### macOS

1. Download Docker Desktop from https://www.docker.com/products/docker-desktop
2. Open the `.dmg` file and drag Docker to Applications.
3. Open Docker from Applications. Allow it when macOS asks.
4. Wait until the whale icon in the menu bar is steady.
5. Open Terminal and run:
   ```
   docker --version
   docker compose version
   ```

### Linux

```bash
# Ubuntu / Debian
sudo apt update
sudo apt install docker.io docker-compose-v2
sudo usermod -aG docker $USER
# Log out and log back in, then:
docker --version
docker compose version
```

---

## Step 2. Install Git and clone the project

### Windows

1. Download Git from https://git-scm.com/download/win and install.
2. Open a terminal and run:
   ```
   git clone https://github.com/Girish-parmar/Quantative-Research-and-Algorithmic-trading-platform-.git
   cd Quantative-Research-and-Algorithmic-trading-platform-
   ```

### macOS / Linux

```bash
git clone https://github.com/Girish-parmar/Quantative-Research-and-Algorithmic-trading-platform-.git
cd Quantative-Research-and-Algorithmic-trading-platform-
```

---

## Step 3. Open in VS Code

1. Open VS Code.
2. File > Open Folder > choose the `Quantative-Research-and-Algorithmic-trading-platform-` folder.
3. Install these VS Code extensions (press Ctrl+Shift+X):
   - **Docker** (by Microsoft) — to see and manage containers
   - **Python** (by Microsoft) — for backend code
   - **ESLint** (by Microsoft) — for frontend code
   - **Ruff** (by Astral Software) — Python linting

---

## Step 4. Create the `.env` file

The app needs passwords and a secret key. These go in a `.env` file that is never shared.

1. In the project folder, create a new file called `.env` (not `.env.example`).
2. Put this in it:

```env
# Database
POSTGRES_USER=quantdesk
POSTGRES_DB=quantdesk
POSTGRES_PASSWORD=CHANGE_ME_1

# The app connects to the database with a limited account
APP_DB_PASSWORD=CHANGE_ME_2

# Encryption key for broker secrets. Generate one and never lose it.
# On macOS/Linux: openssl rand -base64 32
# On Windows (PowerShell): [Convert]::ToBase64String((1..32 | ForEach-Object { Get-Random -Maximum 256 }))
MASTER_KEY=CHANGE_ME_3

# Trading mode. Never change this to live.
QUANTDESK__TRADING__MODE=paper
```

3. **Replace the three CHANGE_ME values** with real passwords:

   **macOS / Linux** (in Terminal):
   ```bash
   echo "POSTGRES_PASSWORD=$(openssl rand -hex 32)"
   echo "APP_DB_PASSWORD=$(openssl rand -hex 32)"
   echo "MASTER_KEY=$(openssl rand -base64 32)"
   ```

   **Windows** (in PowerShell):
   ```powershell
   -join ((1..32) | ForEach-Object { '{0:x2}' -f (Get-Random -Maximum 256) })
   ```
   Run this three times and paste each result into the right line.

4. Save the file. Keep these passwords in your password manager.

---

## Step 5. Start everything with Docker Compose

Open a terminal in VS Code (Ctrl+`) and run:

```bash
docker compose --env-file .env -f infra/docker-compose.yml up --build --detach --wait
```

This builds and starts **9 containers**:

| Container | What it does | Port |
|---|---|---|
| postgres | PostgreSQL 17 database | 127.0.0.1:5432 |
| redis | Redis 8 for real-time events | 127.0.0.1:6379 |
| migrate | Runs database migrations, then stops | (none) |
| api | FastAPI backend | 127.0.0.1:8000 |
| scheduler | Background jobs, health checks | (none) |
| marketdata | Live price feeds | (none) |
| trader | Paper trading engine | (none) |
| research | Backtests | (none) |
| watchdog | Emergency stop | (none) |
| frontend | Caddy web server with React app | 127.0.0.1:8080 |

The first build takes 5 to 15 minutes (it downloads images and installs libraries).
After `--wait` finishes, all services are healthy.

---

## Step 6. Open the app

Open your browser and go to:

```
http://127.0.0.1:8080
```

You will see the QuantDesk login page. The first time, you create your account.

The API is at `http://127.0.0.1:8000/api/v1/health` (check it loads `{"status":"ok"}`).

---

## Step 7. Check that everything works

In the VS Code terminal:

```bash
# See all running containers
docker compose --env-file .env -f infra/docker-compose.yml ps

# See logs of a service (for example, the API)
docker compose --env-file .env -f infra/docker-compose.yml logs api --tail 50

# See all logs
docker compose --env-file .env -f infra/docker-compose.yml logs --tail 20

# Check the database has tables
docker compose --env-file .env -f infra/docker-compose.yml exec postgres psql -U quantdesk -d quantdesk -c "\dt"
```

You should see 60 tables listed.

---

## Daily use

### Start the app

```bash
docker compose --env-file .env -f infra/docker-compose.yml up --detach --wait
```

### Stop the app

```bash
docker compose --env-file .env -f infra/docker-compose.yml down
```

### Stop and delete all data (start fresh)

```bash
docker compose --env-file .env -f infra/docker-compose.yml down --volumes
```

### Rebuild after a code change

```bash
docker compose --env-file .env -f infra/docker-compose.yml up --build --detach --wait
```

### See what is using disk space

```bash
docker system df
```

### Free disk space

```bash
docker system prune -f
docker builder prune -f
```

---

## Development mode (without Docker for the backend)

If you want to change the backend code and see changes right away, run the backend
outside Docker. The database and Redis still run in Docker.

### Start only database and Redis

```bash
docker compose --env-file .env -f infra/docker-compose.yml up postgres redis --detach --wait
```

### Install Python and uv

```bash
# Install uv (macOS/Linux)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Install uv (Windows, in PowerShell)
irm https://astral.sh/uv/install.ps1 | iex
```

### Run the backend

```bash
cd backend

# Install all dependencies
uv sync --locked

# Set environment variables (macOS/Linux)
export QUANTDESK__DATABASE__HOST=127.0.0.1
export QUANTDESK__DATABASE__PASSWORD=<your APP_DB_PASSWORD from .env>
export QUANTDESK__SECURITY__MASTER_KEY=<your MASTER_KEY from .env>
export QUANTDESK__REDIS__HOST=127.0.0.1

# Run database migrations
export QUANTDESK__DATABASE__ADMIN_USER=quantdesk
export QUANTDESK__DATABASE__ADMIN_PASSWORD=<your POSTGRES_PASSWORD from .env>
uv run alembic upgrade head

# Start the API server
uv run python -m quantdesk.apps.api
```

The API starts at `http://127.0.0.1:8000`.

### Run the frontend (development server with hot reload)

```bash
cd frontend
npm install
npm run dev
```

The frontend starts at `http://127.0.0.1:5173` and connects to the API at port 8000.

---

## Run the tests

### Backend tests

```bash
cd backend
uv sync --locked
uv run pytest -v --ignore=tests/integration --ignore=tests/unit/ml
```

### Frontend tests

```bash
cd frontend
npm install
npm run lint
npm run build
```

### Browser tests (needs Docker running)

```bash
cd frontend
npm run test:e2e -- --trace off
```

---

## VS Code settings for this project

Create `.vscode/settings.json` in the project folder (this file is for your computer only):

```json
{
  "python.defaultInterpreterPath": "./backend/.venv/bin/python",
  "python.analysis.typeCheckingMode": "strict",
  "[python]": {
    "editor.defaultFormatter": "charliermarsh.ruff",
    "editor.formatOnSave": true
  },
  "[typescript]": {
    "editor.defaultFormatter": "dbaeumer.vscode-eslint",
    "editor.formatOnSave": true
  },
  "editor.rulers": [110],
  "files.exclude": {
    "**/__pycache__": true,
    "**/.pytest_cache": true,
    "**/node_modules": true
  }
}
```

---

## Troubleshooting

### "Cannot connect to the Docker daemon"

Docker Desktop is not running. Open it and wait for the whale icon to be steady.

### "port is already allocated"

Another program uses port 5432, 6379, 8000 or 8080. Either stop that program, or
change the port in `.env`:

```env
POSTGRES_PORT=15432
REDIS_PORT=16379
API_PORT=18000
```

### The migrate container fails

Look at its logs:

```bash
docker compose --env-file .env -f infra/docker-compose.yml logs migrate
```

Common cause: wrong password in `.env`. The `POSTGRES_PASSWORD` and `APP_DB_PASSWORD`
must match what was used the first time the database was created. If you changed them,
delete the data and start fresh:

```bash
docker compose --env-file .env -f infra/docker-compose.yml down --volumes
docker compose --env-file .env -f infra/docker-compose.yml up --build --detach --wait
```

### The frontend shows only "QuantDesk" and nothing loads

The API is not running or the frontend cannot reach it. Check:

```bash
curl http://127.0.0.1:8000/api/v1/health
```

If this does not answer, the API container is not healthy. Check its logs.

### Build is slow

The first build downloads about 2 GB of images. After that, only changed layers
are rebuilt. If builds are always slow, give Docker Desktop more memory
(Settings > Resources > Memory > 4 GB or more).

### "No space left on device"

Docker images and build caches use disk space. Free it:

```bash
docker system prune -f
docker builder prune -f --keep-storage 4GB
```
