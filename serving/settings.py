"""Runtime settings of the API, read from FIREGUARD_* environment variables."""

import os
from dataclasses import dataclass
from pathlib import Path

from src.paths import CONTRACT

MIB = 1 << 20


@dataclass(frozen=True)
class Settings:
    model_dir: Path = Path("/opt/model")
    contract: Path = CONTRACT
    max_upload_bytes: int = 10 * MIB
    max_pixels: int = 40_000_000
    torch_threads: int = 2

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ
        default = cls()
        return cls(
            model_dir=Path(env.get("FIREGUARD_MODEL_DIR", default.model_dir)),
            contract=Path(env.get("FIREGUARD_CONTRACT", default.contract)),
            max_upload_bytes=int(env.get("FIREGUARD_MAX_UPLOAD_BYTES", default.max_upload_bytes)),
            max_pixels=int(env.get("FIREGUARD_MAX_PIXELS", default.max_pixels)),
            torch_threads=int(env.get("FIREGUARD_TORCH_THREADS", default.torch_threads)),
        )
