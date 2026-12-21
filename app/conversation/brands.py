"""Brand configuration loader (tone, allowed actions, languages, contact)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

ACTIONS = ("reattempt", "address_update", "prepaid", "rto")


@dataclass
class BrandConfig:
    name: str
    tone: str = "friendly"
    allowed_actions: list[str] = field(default_factory=lambda: list(ACTIONS))
    languages: list[str] = field(default_factory=lambda: ["en", "hi", "hinglish", "ta"])
    support_contact: str = "support@dellivery.example"
    enabled: bool = True

    def allows(self, action: str) -> bool:
        return action in self.allowed_actions


class BrandRegistry:
    def __init__(self, path: str | None = None, data: dict | None = None):
        if data is None:
            data = {}
            if path and Path(path).exists():
                data = yaml.safe_load(Path(path).read_text()) or {}
        self.default = data.get("default", {}) or {}
        self.brands = {k.lower(): (v or {}) for k, v in (data.get("brands") or {}).items()}
        self.names = {k.lower(): k for k in (data.get("brands") or {})}

    def get(self, brand: str | None) -> BrandConfig:
        merged = dict(self.default)
        merged.update(self.brands.get((brand or "").lower(), {}))
        cfg = BrandConfig(name=brand or "")
        for k, v in merged.items():
            if hasattr(cfg, k):
                setattr(cfg, k, v)
        cfg.allowed_actions = [a for a in cfg.allowed_actions if a in ACTIONS]
        return cfg

    def all(self) -> dict[str, BrandConfig]:
        return {self.names[k]: self.get(self.names[k]) for k in self.brands}
