"""`CRAPLESS_CORE=<module>` runs every test through that core instead of the Python engine.

The module offers the boundary of docs/core-boundary.md. `core_reference` is the Python engine
behind it; a native core would be installed the same way. Unset, nothing changes.
"""

import importlib
import os

if name := os.environ.get("CRAPLESS_CORE"):
    import core_adapter

    core_adapter.install(importlib.import_module(name))
