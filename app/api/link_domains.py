"""Links in outgoing mail on the sender's own domain.

GET    /link-domains              every sending domain of the caller's mailboxes,
                                  whether its links match, and the CNAME target
PUT    /link-domains              set the link host of one sending domain
POST   /link-domains/{id}/verify  check whose domain it is and open the link
                                  host now; the answer is stored, and a failed
                                  check is a 200 with `last_error`
DELETE /link-domains/{id}         links go back to the deployment's own host

Rules and the operator's part: app/services/link_domains.py.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import link_domains as svc

router = APIRouter(prefix="/link-domains", tags=["link-domains"])

#: A check opens a connection to a host the caller chose.
VERIFY_LIMIT_SETTING = "RATE_LIMIT_CRM_WRITE"


class LinkDomainIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sending_domain: str = Field(min_length=1, max_length=255)
    link_host: str = Field(min_length=1, max_length=255)


class LinkDomainOut(BaseModel):
    id: uuid.UUID | None
    sending_domain: str
    link_host: str | None
    status: str                 # not_set | pending | verified | failed
    links_use: str              # the host this domain's links are on today
    mismatch: bool              # links_use is outside sending_domain
    mailboxes: int
    verified_at: str | None
    last_checked_at: str | None
    last_error: str | None
    proof_needed: bool          # the TXT record has to be added first
    txt_name: str
    txt_value: str


class LinkDomainsOut(BaseModel):
    cname_target: str | None
    items: list[LinkDomainOut]


def _http(exc: svc.LinkDomainError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.detail)


@router.get("", response_model=LinkDomainsOut)
def list_link_domains(db: Session = Depends(get_db),
                      current_user: User = Depends(get_current_user)) -> dict:
    return svc.overview(db, current_user.id)


@router.put("", response_model=LinkDomainOut)
def set_link_domain(body: LinkDomainIn, db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_user)) -> dict:
    try:
        return svc.item(db, svc.save(db, current_user.id, sending_domain=body.sending_domain,
                                     link_host=body.link_host))
    except svc.LinkDomainError as exc:
        raise _http(exc) from None


@router.post("/{link_domain_id}/verify", response_model=LinkDomainOut)
def verify_link_domain(link_domain_id: uuid.UUID, db: Session = Depends(get_db),
                       current_user: User = Depends(get_current_user)) -> dict:
    enforce_rate_limit(str(current_user.id), "link_domain_verify", VERIFY_LIMIT_SETTING)
    try:
        return svc.item(db, svc.verify(db, current_user.id, link_domain_id))
    except svc.LinkDomainError as exc:
        raise _http(exc) from None


@router.delete("/{link_domain_id}", status_code=status.HTTP_204_NO_CONTENT,
               response_model=None)
def delete_link_domain(link_domain_id: uuid.UUID, db: Session = Depends(get_db),
                       current_user: User = Depends(get_current_user)) -> None:
    try:
        svc.delete(db, current_user.id, link_domain_id)
    except svc.LinkDomainError as exc:
        raise _http(exc) from None
