---
paths:
  - "app/integrations/**"
  - "app/services/**"
  - "app/workers/**"
  - "app/agents/**"
  - "app/api/unsubscribe.py"
  - "app/api/webhooks*.py"
  - "app/api/whatsapp_*.py"
  - "app/mcp/**"
---

# Outreach-compliance rules (load when touching send, consent or AI code)

Mirrored line-for-line in `/.clauderules`. The sealed guard tests in `evals/compliance_testset.yaml` prove these.

- R-L1 MUST NOT add a send path that bypasses the channel adapter's checks: suppression, consent or opt-in, unsubscribe, WhatsApp 24 h window and approved template, daily send approval, AI-disclosure on calls.
- R-L2 MUST include a working unsubscribe in every commercial email, with RFC 8058 one-click headers (`rfc8058_one_click_unsubscribe`).
- R-L3 MUST NOT add automated LinkedIn actions, held member sessions or scraping. LinkedIn is L0 tasks and L3 consent import only (gap register GAP-LI-01, option a).
- R-L4 MUST NOT build cold outreach to consumers or import patient lists (DECISIONS LOCAL-BIZ). Win-back is consent-only.
- R-L5 MUST pass untrusted text (lead data, replies, fetched pages, tool results) through `app/services/prompt_safety.py` or `app/mcp/untrusted.py` before it reaches a model.
- R-L6 MUST raise `ComplianceError` with a `compliance_code` for a compliance refusal; MUST NOT catch it and continue the send.
- R-L7 MUST fetch user-supplied URLs only through `app/services/safe_fetch.py`.
