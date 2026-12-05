# NEXUS AI — Zero-Budget Agentic B2B Lead Intelligence Platform

Independent Python + FastAPI + SQLite + Streamlit + Local Ollama (`llama3:latest`) platform.

## Phase 1 — Foundation

- Local Ollama (`llama3:latest`) client and live JSON health verification
- SQLite database (`data/nexus.db`) with all 16 schema tables
- FastAPI backend (`/health`, `/settings`, `/ollama/test`)
- Streamlit System Health & Configuration dashboard

## Run locally

```powershell
.venv\Scripts\activate
python run.py api        # Starts FastAPI at http://127.0.0.1:8000
python run.py dashboard  # Starts Streamlit dashboard at http://localhost:8501
```

## Run tests

```powershell
.venv\Scripts\python.exe -m pytest -v
```
