from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dotenv import set_key

from aira.config import ENV_FILE, PROJECT_ROOT, Settings, get_settings

MODEL_PRESETS = [
    "gpt-4o-mini",
    "gpt-4o",
    "gpt-4.1-mini",
    "gpt-4.1",
    "deepseek-chat",
    "deepseek-reasoner",
    "qwen-plus",
    "qwen-max",
    "qwen-turbo",
    "glm-4-plus",
    "glm-4-flash",
    "moonshot-v1-8k",
]

UI_STATE_DIR = PROJECT_ROOT / ".aira"
UI_STATE_FILE = UI_STATE_DIR / "ui_state.json"


def load_ui_state() -> dict[str, Any]:
    try:
        data = json.loads(UI_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_ui_state(state: dict[str, Any]) -> None:
    try:
        UI_STATE_DIR.mkdir(parents=True, exist_ok=True)
        UI_STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass


def model_history() -> list[str]:
    state = load_ui_state()
    history = state.get("model_history")
    if not isinstance(history, list):
        return []
    return [str(item) for item in history if item]


def remember_model(model: str) -> list[str]:
    model = model.strip()
    history = model_history()
    history = [item for item in history if item != model]
    if model:
        history.insert(0, model)
    history = history[:12]
    state = load_ui_state()
    state["model_history"] = history
    save_ui_state(state)
    return history


def save_config(values: dict[str, Any], env_path: Path | None = None) -> Settings:
    path = env_path or ENV_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("", encoding="utf-8")
    for key, value in values.items():
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif value is None:
            text = ""
        else:
            text = str(value)
        set_key(str(path), key, text, quote_mode="always")
    get_settings.cache_clear()
    return get_settings()
