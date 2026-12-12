"""Galaxy Roulette."""
import os
from pathlib import Path

__version__ = "2.1.0"

APP_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".cache")) / "GalaxyRoulette"
