"""Bind the game extraction and test interruptions to one invocation.
本次制作显式指定游戏解包资料，也可在测试时注入中断。
"""

import os
from pathlib import Path


def game_snapshot_root() -> Path:
    """Require a pinned, readable game extraction. 必须显式指定可读的游戏解包目录。"""
    configured = os.environ.get("ER_GAME_SNAPSHOT")
    if not configured:
        raise ValueError("ER_GAME_SNAPSHOT must point to the game snapshot directory")
    root = Path(configured).expanduser().resolve(strict=True)
    if not (root / "extracted").is_dir():
        raise FileNotFoundError("ER_GAME_SNAPSHOT is missing the extracted directory")
    return root


def failpoint(name: str) -> None:
    """Stop at a requested test boundary. 故障注入测试可指定中断位置。"""
    if os.environ.get("ER_PRODUCT_SNAPSHOT_FAILPOINT") == name:
        raise RuntimeError(f"injected product snapshot failure at {name}")
