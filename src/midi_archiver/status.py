from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from .atomic import replace_json


class StatusFile:
    def __init__(self, path: Path):
        self.path = path

    def write(self, component: str, state: str, **fields: Any) -> None:
        replace_json(
            self.path,
            {
                "component": component,
                "state": state,
                "updated_wall_time_ns": time.time_ns(),
                **fields,
            },
            durable=False,
        )
