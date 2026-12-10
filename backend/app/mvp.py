"""Serve the built workspace and the local API from the same address."""

from pathlib import Path

from fastapi.staticfiles import StaticFiles

from .main import app


web_build = Path(__file__).resolve().parents[2] / "apps" / "web" / "dist"
app.mount("/", StaticFiles(directory=web_build, html=True), name="workspace")
