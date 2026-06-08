"""Configuration management — loads/saves app settings to a JSON file."""

import json
import os

CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".pdf-capture-app")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

DEFAULT_CONFIG = {
    "openrouter_api_key": "",
    "openrouter_model": "google/gemini-2.5-flash-lite:free",
    "last_excel_path": "",
    "ocr_engine": "paddle",  # "paddle" or "easy"
    "ocr_languages": ["ru", "en"],
}


def load_config() -> dict:
    """Load configuration from disk, merging with defaults."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            config = {**DEFAULT_CONFIG, **saved}
            return config
        except (json.JSONDecodeError, IOError):
            return dict(DEFAULT_CONFIG)
    return dict(DEFAULT_CONFIG)


def save_config(config: dict) -> None:
    """Persist configuration to disk."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
