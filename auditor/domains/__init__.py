"""The seven blind domain agents.

Each declares ``DOMAIN``, ``READS`` (the only tools it may call) and
``CHECKS`` (every id it can emit). The runner gives each a view that refuses
everything outside ``READS``, keeps a separate call log per view, and uses
``CHECKS`` -- not the ids a run happened to emit -- so a check that ran and
found nothing still counts as having run.
"""
from auditor.domains import (  # noqa: F401
    cadence, copy, identity, leads, limits, platform, sending,
)

ALL = (sending, leads, cadence, copy, limits, platform, identity)
