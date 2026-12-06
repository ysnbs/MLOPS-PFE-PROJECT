"""Runtime settings of the API, read from FIREGUARD_* environment variables."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from src.paths import CONTRACT

MIB = 1 << 20


def read_api_key(env: Mapping[str, str]) -> str | None:
    """The API key: FIREGUARD_API_KEY_FILE (mounted secret) wins over FIREGUARD_API_KEY.

    None (auth disabled) only when neither is set or the variable is empty; a key file that
    is set but missing or empty raises, so a broken secret mount never disables auth.
    """
    key_file = env.get("FIREGUARD_API_KEY_FILE")
    if key_file:
        key = Path(key_file).read_text(encoding="utf-8").strip()
        if not key:
            raise ValueError(f"FIREGUARD_API_KEY_FILE {key_file} is empty")
        return key
    return env.get("FIREGUARD_API_KEY") or None


@dataclass(frozen=True)
class Settings:
    model_dir: Path = Path("/opt/model")
    contract: Path = CONTRACT
    max_upload_bytes: int = 10 * MIB
    max_pixels: int = 40_000_000
    torch_threads: int = 2
    # Serve /metrics on this separate port instead of the API port (in the cluster: reachable
    # from the monitoring namespace only, never through the ingress). None: on the API port.
    metrics_port: int | None = None
    api_key: str | None = field(default=None, repr=False)  # None: auth disabled; never logged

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
            metrics_port=int(port) if (port := env.get("FIREGUARD_METRICS_PORT")) else None,
            api_key=read_api_key(env),
        )
