"""Настройки bormotograf: config.json рядом с настройками записи (record.json).

Здесь - то, что задаёт пользователь: устройства по умолчанию, срок проверки
новой версии.
"""

import json
import os
from pathlib import Path


def config_path():
    """Файл настроек: $XDG_CONFIG_HOME/bormotograf/config.json, иначе в ~/.config."""
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "bormotograf" / "config.json"


def load_config():
    """Настройки словарём; нет файла или он испорчен - пустой словарь."""
    try:
        config = json.loads(config_path().read_text(encoding="utf-8"))
        return config if isinstance(config, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(config):
    """Записать настройки целиком: через временный файл, чтобы не оставить половину."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
