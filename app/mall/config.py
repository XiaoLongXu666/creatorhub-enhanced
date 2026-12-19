from dataclasses import dataclass, field
from pathlib import Path
import json
import os
import re
from uuid import UUID

STORE_BASE = "https://mall.chaoshuzhineng.cn"
API_BASE = STORE_BASE + "/api"


@dataclass(frozen=True)
class MallConfig:
    software_id: str = ""
    software_code: str = ""
    client_code: str = ""
    app_version: str = ""
    trusted_keys: dict = field(default_factory=dict)

    def missing(self):
        errors = []
        if any(
            not isinstance(getattr(self, k), str)
            for k in ("software_id", "software_code", "client_code", "app_version")
        ) or not isinstance(self.trusted_keys, dict):
            return ["invalid_configuration_types"]
        try:
            UUID(self.software_id)
        except (ValueError, TypeError):
            errors.append("software_id")
        if not re.fullmatch(r"[a-z][a-z0-9-]{2,59}", self.software_code):
            errors.append("software_code")
        if self.client_code != self.software_code + "-desktop":
            errors.append("client_code")
        if not self.app_version or len(self.app_version) > 60:
            errors.append("app_version")
        if not self.trusted_keys:
            errors.append("trusted_keys")
        else:
            from cryptography.hazmat.primitives.serialization import load_pem_public_key
            from cryptography.hazmat.primitives.asymmetric.ed25519 import (
                Ed25519PublicKey,
            )

            try:
                for key in self.trusted_keys.values():
                    if not isinstance(
                        load_pem_public_key(key.encode()), Ed25519PublicKey
                    ):
                        raise ValueError()
            except (ValueError, TypeError, AttributeError):
                errors.append("trusted_keys")
        return errors

    @classmethod
    def load(cls):
        path = Path(
            os.environ.get(
                "CREATORHUB_MALL_CONFIG", Path(__file__).parents[2] / "mall-client.json"
            )
        )
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return cls(**{k: raw[k] for k in cls.__dataclass_fields__ if k in raw})
        except (ValueError, TypeError, OSError):
            return cls()  # Invalid configuration never grants features.
