from __future__ import annotations

import importlib
import pkgutil
from types import ModuleType

from .base import SourceAdapter


SKIP_MODULES = {"base", "boards", "discovery"}


def discover_source_adapters(package: ModuleType | None = None) -> dict[str, type[SourceAdapter]]:
    if package is None:
        package = importlib.import_module("job_collector.sources")

    for module_info in pkgutil.iter_modules(package.__path__):
        if module_info.name.startswith("_") or module_info.name in SKIP_MODULES:
            continue
        importlib.import_module(f"{package.__name__}.{module_info.name}")

    return dict(sorted(SourceAdapter.registry.items()))
