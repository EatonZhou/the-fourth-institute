"""WALL native view registration."""
from pathlib import Path

# WALL's view in the development projection page (web.native_view).
NATIVE_VIEW = {
    "module": "/static/wall_native_entry.mjs",
    "id": "wall", "label": "WALL", "icon": "window", "title": "设计、改进与软件演化",
    "template": Path(__file__).parent / "templates" / "wall.html",
}
