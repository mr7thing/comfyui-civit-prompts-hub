"""Shared setup for the benchmark scripts.

The plugin runs inside ComfyUI, so its modules cannot simply be imported
here. These scripts stub the two things that need the ComfyUI runtime
(folder_paths and the config file) and then import the real saver, so the
numbers they print are the numbers the server sees.

The output directory comes from config.json, which the plugin fills in at
load time -- no hard-coded path.
"""

import importlib.util
import json
import sys
import types
from pathlib import Path

PKG_DIR = Path(__file__).parent


def output_dir():
    """Where ComfyUI writes its output, as the plugin recorded it."""
    config = PKG_DIR / "config.json"
    if config.is_file():
        try:
            data = json.loads(config.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = {}
        recorded = data.get("output_dir")
        if recorded:
            return Path(recorded)
    import os

    env = os.environ.get("CPH_OUTPUT_DIR")
    if env:
        return Path(env)
    return Path.cwd() / "output"


def load_saver():
    """Import the real saver.py with the ComfyUI-only bits stubbed out."""
    root = output_dir()

    pkg = types.ModuleType("cph")
    pkg.__path__ = [str(PKG_DIR)]
    sys.modules["cph"] = pkg

    folder_paths = types.ModuleType("folder_paths")
    folder_paths.get_output_directory = lambda: str(root)
    sys.modules["folder_paths"] = folder_paths

    config = types.ModuleType("cph.config")
    config.get_source_host = lambda: "civitai.red"
    config.load_config = lambda: {"output_dir": str(root)}
    sys.modules["cph.config"] = config

    civitai = types.ModuleType("cph.civitai")
    sys.modules["cph.civitai"] = civitai

    meta = types.ModuleType("cph.meta")
    meta.parse_image = lambda record: {"name": record.get("name")}
    sys.modules["cph.meta"] = meta

    spec = importlib.util.spec_from_file_location("cph.saver", PKG_DIR / "saver.py")
    saver = importlib.util.module_from_spec(spec)
    sys.modules["cph.saver"] = saver
    spec.loader.exec_module(saver)
    return saver
