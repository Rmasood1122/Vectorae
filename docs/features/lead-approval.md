# Lead Approval UI

**Status:** Shipped 2026-12-05 · `d881cd0` on `master`

## Behavior

Flagged leads (those with risky or unconfirmed email addresses, or missing role information) are held in `FLAGGED` status and cannot be enrolled into sequences until manually approved.

**User flow:**
1. Navigate to a flagged lead's detail page
2. Click **"Approve & Verify"** button
3. Enter a reason (required, non-blank)
4. Click **Approve**
5. Lead transitions to `VERIFIED` status
6. Lead can now be enrolled in sequences and receive email

**Error handling:**
- **Blank reason:** "Please provide a reason" (error stays in modal)
- **Lead not flagged:** "This lead is not awaiting approval" (closes modal)
- **Lead not found:** "Lead could not be found" (closes modal)
- **No permission:** "You aren't allowed to approve this lead" (closes modal)

## Implementation

### Backend

**Service:** `app/services/lead_approval.py`

```python
def approve_lead(
    db: Session,
    lead_id: UUID,
    strategy_id: UUID,
    reason: str,
) -> Lead:
    """Approve a flagged lead.
    
    - Checks lead exists and belongs to strategy (R-C4 tenant isolation)
    - Requires status == FLAGGED
    - Requires non-blank reason
    - Transitions FLAGGED → VERIFIED
    - Logs approval action with reason
    
    Raises:
        ResourceNotFoundError: lead not found or belongs to different strategy (404)
        HTTPException(409): lead is not FLAGGED (lead_not_flagged)
        HTTPException(422): reason is blank (approval_reason_required)
    """
```

**Route:** `app/api/leads.py:POST /strategies/{strategy_id}/leads/{lead_id}/approve`

```
POST /strategies/{strategy_id}/leads/{lead_id}/approve
Content-Type: application/json

{
  "reason": "Email verified with custom mailbox"
}
```

Returns `{status: "approved", lead: LeadOut}`

Requires user to own the strategy. Another user's lead returns 404 (R-C4).

**Error codes:**
- `lead_not_flagged` (409): Lead status is not FLAGGED
- `approval_reason_required` (422): Reason is blank or missing

**Audit:** One `ComplianceAuditLog` row per approval, decision `lead_manually_approved`, with the user's id and timestamp.

### Frontend

**Component:** `frontend/src/components/leads/ApproveLeadButton.tsx`

Renders only when `lead.status === "flagged"`. On click, opens a modal with:
- Text input: "Why are you approving this lead?"
- Cancel button
- Approve button (disabled until reason is non-blank)

On "Approve", sends POST request with `{"reason": trimmed_input}`.

**Success:** Closes modal, refreshes lead query, shows toast "Lead approved and ready to send"

**Error:**
- 422 `approval_reason_required`: Shows error in modal, doesn't close
- 409/404/403: Shows error toast, closes modal

## Tests

**Backend:**
- Happy path (lead FLAGGED → VERIFIED)
- 404 for missing lead
- 404 for another strategy's lead (tenant isolation)
- 409 for non-FLAGGED statuses (verified, dropped, etc.)
- 422 for blank reason
- Audit row created

**Frontend:**
- Button hidden for non-flagged leads
- Modal opens/closes correctly
- Approve button disabled until reason is non-blank
- POST carries correct reason
- Success toast and refresh
- Error handling (422 stays open, others close)
- Loading state while request in flight

## Notes

- Reason is required and audited for compliance documentation
- Approval is permanent; there is no "unapprove" action
- The approval mechanism is strictly for the UI approval button; connector tools and other callers must check strategy ownership (R-C4) before calling the service
