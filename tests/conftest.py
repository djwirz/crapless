"""`CRAPLESS_CORE=<module>` runs every test through that core instead of the Python engine.

The module offers the boundary of docs/core-boundary.md. `core_reference` is the Python engine
behind it; a native core would be installed the same way. Unset, nothing changes.

The server's own default is the native core (ADR 0019). The tests ask for the Python engine unless
`CRAPLESS_ENGINE` says otherwise: a server on the core leaves it installed for the tests that run
after it, and the engine's own tests would then not be testing the Python engine.
"""

import importlib
import os

os.environ.setdefault("CRAPLESS_ENGINE", "python")

if name := os.environ.get("CRAPLESS_CORE"):
    import core_adapter

    core_adapter.install(importlib.import_module(name))
