"""本机敏感配置读取。

SESSDATA 只从环境变量或项目根目录 .env 读取，不写入代码、数据库或日志。
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[2]
ENV_PATH = ROOT_DIR / ".env"

load_dotenv(ENV_PATH, override=False)


def get_sessdata() -> str | None:
    value = os.getenv("BILIBILI_SESSDATA", "").strip()
    return value or None


def has_sessdata() -> bool:
    return get_sessdata() is not None
