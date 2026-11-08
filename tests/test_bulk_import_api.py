"""Tests for bulk import API endpoints."""

import io
import uuid

from app.db.models import BulkImport, BulkImportStatus
from tests.conftest import auth_headers


def test_bulk_import_upload_endpoint(client, test_user):
    """Verify POST /bulk-import/upload creates a BulkImport record."""
    csv_content = b"""client_name,email,company,title
John Doe,john@example.com,Acme Inc,CEO"""

    files = {'file': ('leads.csv', io.BytesIO(csv_content))}

    response = client.post(
        "/bulk-import/upload",
        files=files,
        headers=auth_headers(test_user),
    )

    assert response.status_code == 200
    data = response.json()
    assert 'import_id' in data
    assert data['status'] in ['validating', 'ready_for_preview', 'failed']


def test_bulk_import_preview_endpoint(client, test_user, db_session):
    """Verify GET /bulk-import/{id}/preview returns preview."""
    # Create a bulk import job
    job = BulkImport(
        id=uuid.uuid4(),
        user_id=test_user.id,
        filename="test.csv",
        status=BulkImportStatus.READY_FOR_PREVIEW,
        total_rows=2,
        valid_rows=2,
        failed_rows=0,
        preview_json=[
            {
                'row_number': 1,
                'email': 'john@example.com',
                'client_name': 'John Doe',
                'company': 'Acme Inc',
                'status': 'valid',
                'error': ''
            },
            {
                'row_number': 2,
                'email': 'jane@example.com',
                'client_name': 'Jane Smith',
                'company': 'TechCorp',
                'status': 'valid',
                'error': ''
            }
        ]
    )
    db_session.add(job)
    db_session.commit()

    response = client.get(
        f"/bulk-import/{job.id}/preview",
        headers=auth_headers(test_user),
    )

    assert response.status_code == 200
    data = response.json()
    assert 'preview' in data
    assert 'valid_count' in data
    assert 'error_count' in data


def test_bulk_import_confirm_endpoint(client, test_user, db_session):
    """Verify POST /bulk-import/{id}/confirm starts import."""
    # Create a bulk import job
    job = BulkImport(
        id=uuid.uuid4(),
        user_id=test_user.id,
        filename="test.csv",
        status=BulkImportStatus.READY_FOR_PREVIEW,
        total_rows=1,
        valid_rows=1,
        failed_rows=0,
        preview_json=[
            {
                'row_number': 1,
                'email': 'john@example.com',
                'client_name': 'John Doe',
                'company': 'Acme Inc',
                'status': 'valid',
                'error': ''
            }
        ]
    )
    db_session.add(job)
    db_session.commit()

    response = client.post(
        f"/bulk-import/{job.id}/confirm",
        headers=auth_headers(test_user),
    )

    assert response.status_code == 200
    data = response.json()
    assert data['status'] == 'importing'


def test_bulk_import_upload_non_csv_file(client, test_user):
    """Verify non-CSV file upload is rejected."""
    files = {'file': ('data.txt', io.BytesIO(b'not csv'))}

    response = client.post(
        "/bulk-import/upload",
        files=files,
        headers=auth_headers(test_user),
    )

    assert response.status_code == 400
    assert 'CSV' in response.json()['detail']


def test_bulk_import_preview_not_found(client, test_user):
    """Verify preview endpoint returns 404 for missing job."""
    fake_id = uuid.uuid4()

    response = client.get(
        f"/bulk-import/{fake_id}/preview",
        headers=auth_headers(test_user),
    )

    assert response.status_code == 404


def test_bulk_import_list_endpoint(client, test_user, db_session):
    """Verify GET /bulk-import/jobs returns paginated import history."""
    # Create 3 bulk import jobs for the user
    jobs = []
    for i in range(3):
        job = BulkImport(
            id=uuid.uuid4(),
            user_id=test_user.id,
            filename=f"test_{i}.csv",
            status=BulkImportStatus.COMPLETED,
            total_rows=10,
            valid_rows=10,
            failed_rows=0,
            created_leads=10,
        )
        db_session.add(job)
        jobs.append(job)
    db_session.commit()

    response = client.get(
        "/bulk-import/jobs",
        headers=auth_headers(test_user),
    )

    assert response.status_code == 200
    data = response.json()
    assert 'items' in data
    assert 'total' in data
    assert len(data['items']) >= 3  # At least 3 jobs

    # Verify all created files are present
    filenames = [item['filename'] for item in data['items']]
    assert 'test_0.csv' in filenames
    assert 'test_1.csv' in filenames
    assert 'test_2.csv' in filenames

    # Verify structure of first item
    first_item = data['items'][0]
    assert 'import_id' in first_item
    assert 'status' in first_item
    assert first_item['status'] == 'completed'
    assert first_item['total_rows'] == 10
    assert first_item['created_leads'] == 10


def test_bulk_import_list_pagination(client, test_user, db_session):
    """Verify pagination works correctly on list endpoint."""
    # Create 5 bulk import jobs for the user
    for i in range(5):
        job = BulkImport(
            id=uuid.uuid4(),
            user_id=test_user.id,
            filename=f"test_{i}.csv",
            status=BulkImportStatus.COMPLETED,
            total_rows=10,
            valid_rows=10,
            failed_rows=0,
            created_leads=10,
        )
        db_session.add(job)
    db_session.commit()

    # Test limit parameter
    response = client.get(
        "/bulk-import/jobs?limit=2",
        headers=auth_headers(test_user),
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data['items']) <= 2
    assert data['total'] >= 5

    # Test skip parameter
    response = client.get(
        "/bulk-import/jobs?skip=1&limit=2",
        headers=auth_headers(test_user),
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data['items']) <= 2
    assert data['total'] >= 5
