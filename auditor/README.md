# auditor — the read-only audit service ("the Doctor")

A **separate service** from Vectorae, deployed on its own hostname. It reads
Vectorae and writes nothing to it, ever.

## It is NOT `app/services/doctor.py`

Vectorae already ships a thing called the Doctor — `app/services/doctor.py`,
`app/services/doctor_fixes.py`, `POST /doctor/fix`, a beat entry
`doctor-sweep`, and a system setting `doctor_autofix_enabled` whose default
is **on**. That one **writes**: it restarts research pipelines and marks
stuck pipelines failed.

This package is named `auditor` on purpose. Two things called Doctor, one of
which writes, is how a future reader wires a suggestion into an action by
accident. This package:

- never imports `app.services.doctor_fixes`;
- never reuses `doctor_actions`, the `/doctor` routes, or `doctor_*`
  settings;
- holds a credential the **server** refuses writes to, so read-only does not
  depend on this code being correct.

## Why four barriers and not one

`MEMORY.md` M-89: `reschedule_messages`, a tool that moves a send queue, was
callable with a **read-scoped** token, because the write-tool union is
hand-written per module and that module was missing from it. GAP-OUT-16
found a second module missing from the same union. In this repository a
property resting on one mechanism is one PR from being untrue. So:

1. a read-only credential the server enforces;
2. a hard allowlist in `auditor/readonly.py`, enumerated, not inferred;
3. no executable suggestion — a fix is `str`, never an id dispatched;
4. a structural test over the module graph.
