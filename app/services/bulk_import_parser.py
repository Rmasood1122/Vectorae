"""CSV parser and validator for bulk lead imports."""

import csv
import re
from dataclasses import dataclass
from typing import List, Dict, Tuple


class ParseError(Exception):
    """Raised when CSV parsing fails."""
    pass


@dataclass
class ParseResult:
    """Result of parsing a CSV file."""
    headers: List[str]
    rows: List[Dict[str, str]]


# Valid payment frequencies
VALID_FREQUENCIES = {'monthly', 'quarterly', 'annual', 'one-time'}

#: Values compared or deduplicated, never shown to a prospect: lower-cased.
LOWERCASED_FIELDS = frozenset({'email', 'payment_frequency'})

# Email regex pattern
EMAIL_PATTERN = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'


#: Common column names -> the field the import reads. Compared after
#: lower-casing and collapsing spaces/dashes to "_". Covers LinkedIn's
#: Connections.csv ("Email Address", "Position", "URL", "First Name") and
#: Jonathan-style exports ("Verified Email", "LinkedIn URL", "Job Title").
HEADER_ALIASES: Dict[str, str] = {
    'email': 'email', 'email_address': 'email', 'e_mail': 'email',
    'e_mail_address': 'email', 'work_email': 'email', 'business_email': 'email',
    'verified_email': 'email',
    'client_name': 'client_name', 'name': 'client_name', 'full_name': 'client_name',
    'contact_name': 'client_name',
    'first_name': 'first_name', 'firstname': 'first_name',
    'last_name': 'last_name', 'lastname': 'last_name', 'surname': 'last_name',
    'title': 'title', 'position': 'title', 'job_title': 'title',
    'company': 'company', 'company_name': 'company', 'organization': 'company',
    'organisation': 'company',
    'phone': 'phone', 'phone_number': 'phone', 'mobile': 'phone',
    'linkedin_url': 'linkedin_url', 'linkedin': 'linkedin_url',
    'profile_url': 'linkedin_url', 'url': 'linkedin_url',
}

#: How far down the file the header row may be. Exports such as LinkedIn's
#: start with a few lines of notes before the real header.
MAX_PREAMBLE_LINES = 20


def _canonical(header: str) -> str:
    key = re.sub(r'[\s\-]+', '_', (header or '').strip().lower())
    return HEADER_ALIASES.get(key, key)


def _find_header(lines: List[List[str]]) -> int:
    """Index of the first line, within MAX_PREAMBLE_LINES, that looks like a
    header. Triggers on an email column OR on first_name+last_name together
    (LinkedIn/Jonathan CSVs where email is optional or blank).  -1 if none."""
    for index, cells in enumerate(lines[:MAX_PREAMBLE_LINES]):
        canonical = {_canonical(cell) for cell in cells}
        if 'email' in canonical:
            return index
        if 'first_name' in canonical and 'last_name' in canonical:
            return index
    return -1


def parse_csv_file(file_obj) -> ParseResult:
    """Parse CSV file and return headers and rows.

    The header row is the first line with an email column (any of
    HEADER_ALIASES), so notes above it are skipped. Column names are mapped to
    the fields the import reads; a row with First/Last Name and no full name
    gets client_name built from them.

    Raises:
        ParseError: If CSV is empty or missing required fields
    """
    lines = list(csv.reader(file_obj))
    if not any(any(cell.strip() for cell in line) for line in lines):
        raise ParseError("CSV file is empty")

    header_index = _find_header(lines)
    if header_index < 0:
        raise ParseError(
            "CSV must contain an email column (e.g. 'Email Address') or "
            "both 'First Name' and 'Last Name' columns (e.g. LinkedIn export)"
        )

    headers = [_canonical(cell) for cell in lines[header_index]]
    rows = []

    for cells in lines[header_index + 1:]:
        if not any(cell.strip() for cell in cells):
            continue  # blank line
        # Keep values as written (names, companies and titles are what
        # personalised messages say: "Hi John", not "Hi john"), except the
        # fields that are matched, not shown.
        normalized_row: Dict[str, str] = {}
        for key, value in zip(headers, cells):  # extra cells are dropped
            if not key or (key in normalized_row and normalized_row[key]):
                continue
            normalized_value = value.strip()
            if key in LOWERCASED_FIELDS and normalized_value:
                normalized_value = normalized_value.lower()
            normalized_row[key] = normalized_value
        for key in headers:
            normalized_row.setdefault(key, '')
        if not normalized_row.get('client_name'):
            full = ' '.join(part for part in (normalized_row.get('first_name', ''),
                                              normalized_row.get('last_name', '')) if part)
            if full:
                normalized_row['client_name'] = full
        rows.append(normalized_row)

    if len(rows) == 0:
        raise ParseError("CSV file has no data rows")

    return ParseResult(headers=headers, rows=rows)


def validate_row(row: Dict[str, str], row_number: int) -> List[str]:
    """Validate a single CSV row.

    Args:
        row: Dictionary representing one CSV row
        row_number: 1-indexed row number (for error messages)

    Returns:
        List of error strings. Empty list if valid.
    """
    errors = []

    # Email is validated when present but NOT required: LinkedIn exports and
    # other contact lists may omit it. Rows without an email are still imported
    # as leads (enrichment will attempt to find one later).
    email = row.get('email', '').strip()
    if email and not re.match(EMAIL_PATTERN, email):
        errors.append(f"Row {row_number}: email is invalid format")

    # Validate monthly_retainer if present
    retainer = row.get('monthly_retainer', '').strip()
    if retainer:
        try:
            float(retainer)
        except ValueError:
            errors.append(f"Row {row_number}: monthly_retainer must be a number")

    # Validate payment_frequency if present
    frequency = row.get('payment_frequency', '').strip()
    if frequency and frequency not in VALID_FREQUENCIES:
        errors.append(f"Row {row_number}: payment_frequency must be one of {sorted(VALID_FREQUENCIES)}")

    return errors


def validate_all_rows(rows: List[Dict[str, str]]) -> Tuple[List[Dict[str, str]], List[Tuple[int, List[str]]]]:
    """Validate all rows in a list.

    Args:
        rows: List of row dictionaries

    Returns:
        Tuple of (valid_rows, errors_list) where errors_list contains
        (1-indexed_row_number, error_strings) for invalid rows
    """
    valid_rows = []
    errors_list = []

    for idx, row in enumerate(rows):
        # Row numbers are 1-indexed, with header as row 1, first data row as 2
        row_number = idx + 2

        row_errors = validate_row(row, row_number)
        if row_errors:
            errors_list.append((row_number, row_errors))
        else:
            valid_rows.append(row)

    return valid_rows, errors_list
