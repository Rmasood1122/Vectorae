"""ICP criteria CRUD service layer.

Provides functions to get and update ICP criteria for strategies,
with ownership checks (R-C4).
"""

from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.db.models import Product, Strategy


def get_icp_criteria(db: Session, strategy_id: uuid.UUID, user_id: uuid.UUID) -> dict:
    """Retrieve ICP criteria for a strategy.

    Args:
        db: SQLAlchemy session
        strategy_id: ID of the strategy
        user_id: ID of the requesting user (must own the strategy)

    Returns:
        dict: ICP criteria, or {} if NULL

    Raises:
        HTTPException: 404 if strategy not found or user does not own it (R-C4)
    """
    strategy = db.query(Strategy).filter(Strategy.id == strategy_id).first()
    if not strategy:
        raise HTTPException(status_code=404, detail={"error": "strategy_not_found"})

    # R-C4: Check ownership via Product
    product = db.query(Product).filter(Product.id == strategy.product_id).first()
    if not product or product.user_id != user_id:
        raise HTTPException(status_code=404, detail={"error": "strategy_not_found"})

    # Return empty dict if NULL, otherwise return the criteria
    return strategy.icp_criteria_json or {}


def update_icp_criteria(
    db: Session,
    strategy_id: uuid.UUID,
    user_id: uuid.UUID,
    criteria: dict,
) -> dict:
    """Update ICP criteria for a strategy.

    Args:
        db: SQLAlchemy session
        strategy_id: ID of the strategy
        user_id: ID of the requesting user (must own the strategy)
        criteria: New ICP criteria dict

    Returns:
        dict: {"strategy_id": str, "icp": dict, "summary": str}

    Raises:
        HTTPException: 404 if strategy not found or user does not own it (R-C4)
    """
    strategy = db.query(Strategy).filter(Strategy.id == strategy_id).first()
    if not strategy:
        raise HTTPException(status_code=404, detail={"error": "strategy_not_found"})

    # R-C4: Check ownership via Product
    product = db.query(Product).filter(Product.id == strategy.product_id).first()
    if not product or product.user_id != user_id:
        raise HTTPException(status_code=404, detail={"error": "strategy_not_found"})

    # Update the criteria
    strategy.icp_criteria_json = criteria
    db.commit()

    # Generate summary from criteria
    summary = _generate_summary(criteria)

    return {
        "strategy_id": str(strategy.id),
        "icp": criteria,
        "summary": summary,
    }


def _generate_summary(criteria: dict) -> str:
    """Generate a readable summary string from ICP criteria.

    Args:
        criteria: ICP criteria dict with optional 'industries' and 'locations'

    Returns:
        str: Human-readable summary, e.g., "HVAC, Plumbing in California, Texas"
    """
    parts = []

    # Add industries if present
    industries = criteria.get("industries", [])
    if industries:
        parts.append(", ".join(industries))

    # Add locations if present
    locations = criteria.get("locations", [])
    if locations:
        location_part = "in " + ", ".join(locations)
        parts.append(location_part)

    return " ".join(parts)
