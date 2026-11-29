#!/usr/bin/env python3
"""
Bulk import leads into Vectorae via the API.

This script creates 3 leads and imports them into a specified strategy using
the Vectorae bulk import API. It includes authentication, error handling,
logging, and status polling.

Usage:
    python import_leads.py

Environment variables required:
    VECTORAE_API_KEY: Personal API key for authentication
    VECTORAE_BASE_URL: Base URL of the Vectorae API (default: https://api.calendarharvest.com)
    VECTORAE_STRATEGY_ID: Strategy UUID to import leads into

Example:
    export VECTORAE_API_KEY=your_api_key_here
    export VECTORAE_STRATEGY_ID=5b304b4f-87ff-47c8-a3e9-1cca20568fbd
    python import_leads.py
"""

import csv
import io
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from typing import Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("import_leads.log"),
    ],
)
logger = logging.getLogger(__name__)


@dataclass
class Lead:
    """Represents a single lead to import."""

    full_name: str
    title: str
    company: str
    phone: str
    email: str
    location: str


class VectoraeAPI:
    """Client for Vectorae API bulk import operations."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.calendarharvest.com",
        timeout: int = 30,
    ):
        """Initialize the Vectorae API client.

        Args:
            api_key: Personal API key for authentication
            base_url: Base URL of the Vectorae API
            timeout: Request timeout in seconds

        Raises:
            ValueError: If api_key is empty
        """
        if not api_key:
            raise ValueError("VECTORAE_API_KEY environment variable is required")

        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

        # Create session with retry strategy
        self.session = requests.Session()
        retry_strategy = Retry(
            total=3,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["HEAD", "GET", "POST"],
            backoff_factor=1,
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)

        # Set default headers
        self.session.headers.update(
            {
                "X-API-Key": self.api_key,
                "Accept": "application/json",
            }
        )

    def _handle_response(self, response: requests.Response) -> dict:
        """Handle API response and raise exceptions for errors.

        Args:
            response: Response object from requests

        Returns:
            Parsed JSON response

        Raises:
            requests.HTTPError: For HTTP errors
            ValueError: For invalid JSON responses
        """
        try:
            response.raise_for_status()
        except requests.HTTPError as e:
            error_detail = ""
            try:
                error_data = response.json()
                error_detail = error_data.get("detail", str(error_data))
            except (ValueError, json.JSONDecodeError):
                error_detail = response.text

            logger.error(f"API Error {response.status_code}: {error_detail}")
            raise requests.HTTPError(
                f"API Error {response.status_code}: {error_detail}"
            ) from e

        try:
            return response.json()
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON in response: {response.text}")
            raise ValueError(f"Invalid JSON response: {response.text}") from e

    def upload_leads(
        self, csv_content: str, strategy_id: str
    ) -> dict:
        """Upload leads via bulk import endpoint.

        Args:
            csv_content: CSV content as string
            strategy_id: UUID of the target strategy

        Returns:
            Import job details with import_id and status

        Raises:
            requests.HTTPError: For API errors
            ValueError: For invalid responses
        """
        url = f"{self.base_url}/bulk-import/upload"

        # Prepare multipart form data
        files = {
            "file": ("leads.csv", csv_content, "text/csv"),
        }
        data = {
            "strategy_id": strategy_id,
        }

        logger.info(f"Uploading leads to strategy {strategy_id}...")

        response = self.session.post(
            url,
            files=files,
            data=data,
            timeout=self.timeout,
        )

        result = self._handle_response(response)
        logger.info(f"Upload successful. Import ID: {result.get('import_id')}")
        return result

    def get_preview(self, import_id: str) -> dict:
        """Get preview of imported leads before confirmation.

        Args:
            import_id: ID of the import job

        Returns:
            Preview data including leads and validation status

        Raises:
            requests.HTTPError: For API errors
        """
        url = f"{self.base_url}/bulk-import/{import_id}/preview"

        logger.info(f"Getting preview for import {import_id}...")

        response = self.session.get(url, timeout=self.timeout)
        return self._handle_response(response)

    def confirm_import(self, import_id: str) -> dict:
        """Confirm and process the bulk import.

        Args:
            import_id: ID of the import job

        Returns:
            Confirmation status and results

        Raises:
            requests.HTTPError: For API errors
        """
        url = f"{self.base_url}/bulk-import/{import_id}/confirm"

        logger.info(f"Confirming import {import_id}...")

        response = self.session.post(url, timeout=self.timeout)
        return self._handle_response(response)

    def close(self):
        """Close the session."""
        self.session.close()


def create_csv(leads: list[Lead]) -> str:
    """Create CSV content from lead list.

    The Vectorae API bulk import expects: full_name, title, company, phone,
    email, and location fields (at minimum).

    Args:
        leads: List of Lead objects

    Returns:
        CSV content as string
    """
    output = io.StringIO()
    writer = csv.DictWriter(
        output,
        fieldnames=["full_name", "title", "company", "phone", "email", "location"],
    )

    writer.writeheader()
    for lead in leads:
        writer.writerow(
            {
                "full_name": lead.full_name,
                "title": lead.title,
                "company": lead.company,
                "phone": lead.phone,
                "email": lead.email,
                "location": lead.location,
            }
        )

    return output.getvalue()


def wait_for_import(
    client: VectoraeAPI,
    import_id: str,
    max_wait_seconds: int = 300,
    poll_interval: int = 5,
) -> dict:
    """Poll import status until completion.

    Args:
        client: VectoraeAPI client instance
        import_id: ID of the import job
        max_wait_seconds: Maximum time to wait in seconds
        poll_interval: Seconds between polls

    Returns:
        Final import status

    Raises:
        TimeoutError: If import doesn't complete within max_wait_seconds
    """
    start_time = time.time()
    while True:
        try:
            preview = client.get_preview(import_id)
        except (requests.HTTPError, ValueError) as e:
            logger.warning(f"Error getting preview: {e}. Retrying...")
            time.sleep(poll_interval)
            continue

        status = preview.get("status", "").lower()

        if status in ["ready_for_preview", "failed"]:
            logger.info(f"Import validation complete. Status: {status}")
            return preview

        elapsed = time.time() - start_time
        if elapsed > max_wait_seconds:
            raise TimeoutError(
                f"Import did not complete within {max_wait_seconds} seconds"
            )

        logger.debug(
            f"Import status: {status}. Waiting... ({elapsed:.0f}s elapsed)"
        )
        time.sleep(poll_interval)


def main():
    """Main function to run the bulk import process."""
    # Get configuration from environment
    api_key = os.getenv("VECTORAE_API_KEY")
    base_url = os.getenv("VECTORAE_BASE_URL", "https://api.calendarharvest.com")
    strategy_id = os.getenv("VECTORAE_STRATEGY_ID")

    # Validate required environment variables
    if not api_key:
        logger.error("VECTORAE_API_KEY environment variable is required")
        sys.exit(1)

    if not strategy_id:
        logger.error("VECTORAE_STRATEGY_ID environment variable is required")
        sys.exit(1)

    # Create the 3 leads to import
    leads = [
        Lead(
            full_name="James Lemaster",
            title="President",
            company="Done Right Plumbing",
            phone="(804) 814-2509",
            email="donerightplumbingllc@gmail.com",
            location="Aylett, VA",
        ),
        Lead(
            full_name="Steve Akian",
            title="Founder",
            company="Akian Plumbing",
            phone="(617) 394-1921",
            email="info@akianplumbing.com",
            location="Watertown, MA",
        ),
        Lead(
            full_name="Matt Kidd",
            title="CEO",
            company="Endless Energy",
            phone="(508) 501-9990",
            email="mattk@goendlessenergy.com",
            location="Marlborough, MA",
        ),
    ]

    logger.info(f"Starting bulk import of {len(leads)} leads")
    logger.info(f"Strategy ID: {strategy_id}")
    logger.info(f"API Base URL: {base_url}")

    client = VectoraeAPI(api_key, base_url)

    try:
        # Create CSV content
        csv_content = create_csv(leads)
        logger.debug(f"CSV content:\n{csv_content}")

        # Step 1: Upload CSV
        upload_result = client.upload_leads(csv_content, strategy_id)
        import_id = upload_result["import_id"]

        logger.info(f"Upload result:")
        logger.info(f"  Import ID: {import_id}")
        logger.info(f"  Status: {upload_result.get('status')}")
        logger.info(f"  Total rows: {upload_result.get('total_rows')}")
        logger.info(f"  Valid rows: {upload_result.get('valid_rows')}")
        logger.info(f"  Failed rows: {upload_result.get('failed_rows')}")

        # Check for validation errors
        if upload_result.get("error"):
            logger.error(f"Validation error: {upload_result['error']}")

        # Step 2: Wait for validation to complete
        logger.info("Waiting for import validation to complete...")
        preview = wait_for_import(client, import_id)

        logger.info(f"Preview result:")
        logger.info(f"  Status: {preview.get('status')}")
        logger.info(f"  Leads ready to import: {len(preview.get('leads', []))}")

        # Step 3: Confirm the import
        logger.info("Confirming import...")
        confirm_result = client.confirm_import(import_id)

        logger.info(f"Import confirmation result:")
        logger.info(f"  Status: {confirm_result.get('status')}")
        logger.info(f"  Imported: {confirm_result.get('imported_count', 0)} leads")

        logger.info(f"Successfully imported {len(leads)} leads to strategy {strategy_id}")
        return 0

    except (requests.HTTPError, ValueError, TimeoutError) as e:
        logger.error(f"Import failed: {e}")
        return 1
    except Exception as e:
        logger.error(f"Unexpected error: {e}", exc_info=True)
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
