"""Per-stage services for Run Pipeline v2.

Only the run record lives here today (P0.2 of
docs/program/run-pipeline-v2/STEPS.yaml). The orchestrator seam that was to
sit beside it (P0.1) is deferred, so nothing in this package calls the
pipeline: callers write the record themselves.
"""
