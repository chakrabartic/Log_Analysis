"""Opt-in compatibility aliases for the ``a2a`` SDK.

``sequential_multi_agent_development_guide.md`` (Failure Point A) recommends
aliasing ``DataPart``/``TextPart`` onto ``a2a.types`` when ``a2ui-agent-sdk``
is used with an SDK version that doesn't export them.

The original implementation went further. When ``a2a`` was *not installed*,
it fabricated fake ``a2a`` and ``a2a.types`` modules and injected them into
``sys.modules`` at import time. Every later ``import a2a`` in the process
then silently received a stub, and the real failure was masked. Nothing in
this codebase imports ``a2a``, so that was pure risk. This version only ever
touches a *real*, installed SDK, never invents modules, and is idempotent.
"""

from __future__ import annotations

import importlib
import logging

logger = logging.getLogger(__name__)

_ALIASED_TYPES = ("DataPart", "TextPart")


def apply_a2a_type_aliases() -> bool:
    """Aliases v0.3 part types onto ``a2a.types`` if the real SDK needs it.

    Returns:
        True if the SDK is installed and the aliases are in place, False if
        the SDK (or its v0.3 compat module) is unavailable. Never raises.
    """
    try:
        a2a_types = importlib.import_module("a2a.types")
        compat = importlib.import_module("a2a.compat.v0_3.types")
    except ImportError:
        logger.debug("a2a SDK not installed; no type aliases applied.")
        return False
    for name in _ALIASED_TYPES:
        if not hasattr(a2a_types, name) and hasattr(compat, name):
            setattr(a2a_types, name, getattr(compat, name))
    return all(hasattr(a2a_types, name) for name in _ALIASED_TYPES)
