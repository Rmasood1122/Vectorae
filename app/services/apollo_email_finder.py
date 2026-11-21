"""Apollo.io email finder for LinkedIn connections without email addresses.

Enriches LinkedIn connections with email addresses using Apollo's API.
Only called when explicitly requested (privacy-first approach).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

import httpx
from app.config import settings

logger = logging.getLogger(__name__)

__all__ = ["find_email_for_linkedin_profile", "ApolloError"]


class ApolloError(Exception):
    """Apollo API error."""
    pass


async def find_email_for_linkedin_profile(
    linkedin_url: str,
    full_name: Optional[str] = None,
    company: Optional[str] = None,
) -> Optional[str]:
    """Find email address for a LinkedIn profile using Apollo.io API.

    Args:
        linkedin_url: LinkedIn profile URL (e.g. https://www.linkedin.com/in/john-doe)
        full_name: Person's full name (optional, improves accuracy)
        company: Company name (optional, improves accuracy)

    Returns:
        Email address if found, None otherwise

    Raises:
        ApolloError: If Apollo API fails or is not configured
    """
    if not settings.APOLLO_API_KEY:
        logger.warning("Apollo API key not configured; email finding unavailable")
        return None

    if not linkedin_url:
        return None

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                "https://api.apollo.io/v1/people/match",
                json={
                    "linkedin_url": linkedin_url.lower(),
                    "first_name": (full_name or "").split()[0] if full_name else None,
                    "last_name": " ".join((full_name or "").split()[1:]) if full_name and len(full_name.split()) > 1 else None,
                    "organization_name": company,
                },
                headers={"Authorization": f"Bearer {settings.APOLLO_API_KEY}"},
            )
            response.raise_for_status()
            data = response.json()

            # Apollo returns person data if match found
            if data.get("person") and data["person"].get("email"):
                return data["person"]["email"]
            return None

    except httpx.HTTPError as e:
        logger.error(f"Apollo API error finding email for {linkedin_url}: {e}")
        raise ApolloError(f"Failed to find email: {e}") from e
    except Exception as e:
        logger.error(f"Unexpected error in Apollo email finder: {e}")
        raise ApolloError(f"Unexpected error: {e}") from e


async def bulk_find_emails(
    connections: list[dict],
    batch_size: int = 10,
) -> dict[str, Optional[str]]:
    """Bulk find emails for multiple LinkedIn connections.

    Args:
        connections: List of dicts with keys: linkedin_url, full_name, company
        batch_size: Number of concurrent requests (default 10, Apollo rate limit)

    Returns:
        Dict mapping linkedin_url -> email (None if not found)
    """
    if not connections:
        return {}

    results: dict[str, Optional[str]] = {}

    # Process in batches to respect rate limits
    for i in range(0, len(connections), batch_size):
        batch = connections[i:i + batch_size]
        batch_results = await asyncio.gather(
            *[
                find_email_for_linkedin_profile(
                    c.get("linkedin_url"),
                    full_name=c.get("full_name"),
                    company=c.get("company"),
                )
                for c in batch
            ],
            return_exceptions=True,
        )

        for conn, result in zip(batch, batch_results):
            url = conn.get("linkedin_url")
            if isinstance(result, Exception):
                logger.warning(f"Error finding email for {url}: {result}")
                results[url] = None
            else:
                results[url] = result

    return results
