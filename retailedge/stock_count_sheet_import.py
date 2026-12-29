"""Bounded, non-executing parser for the governed stock count spreadsheet."""

from __future__ import annotations

import csv
from io import BytesIO, StringIO
from pathlib import PurePath
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

HEADERS = ("Count Reference", "Item Code", "Item Name", "Stock Unit", "Physical Quantity", "Reason for Difference")
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_EXPANDED_BYTES = 32 * 1024 * 1024


def read_count_sheet(content: bytes, filename: str, max_items: int) -> list:
	"""Read only the exact template, reject formulas and oversized content."""
	if not isinstance(content, bytes) or not content or len(content) > MAX_FILE_BYTES:
		raise ValueError("Choose an Excel or CSV file no larger than 5 MB.")
	suffix = PurePath(filename or "").suffix.lower()
	try:
		if suffix == ".csv":
			source = csv.reader(StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
			return _read_rows(source, max_items)
		if suffix != ".xlsx":
			raise ValueError("Choose an Excel (.xlsx) or CSV file.")
		with ZipFile(BytesIO(content)) as archive:
			members = archive.infolist()
			if sum(member.file_size for member in members) > MAX_EXPANDED_BYTES:
				raise ValueError("The spreadsheet is too large. Use the count sheet template.")
		workbook = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
		try:
			if len(workbook.sheetnames) != 1 or workbook.active is None:
				raise ValueError("Use the one-sheet stock count template.")
			sheet = workbook.active
			# Do not trust a potentially incorrect stored worksheet dimension.
			sheet.reset_dimensions()

			def cells():
				for row in sheet.iter_rows():
					if any(cell.data_type == "f" for cell in row):
						raise ValueError("Formulas are not accepted. Enter the actual physical quantities.")
					yield [cell.value for cell in row]

			return _read_rows(cells(), max_items)
		finally:
			workbook.close()
	except (BadZipFile, InvalidFileException, UnicodeError, csv.Error, OSError, KeyError) as exc:
		raise ValueError("The spreadsheet could not be read. Use the stock count template.") from exc


def _read_rows(source, max_items):
	rows = []
	for number, row in enumerate(source, 1):
		if number > max_items + 1:
			raise ValueError("The spreadsheet has more rows than the saved count sheet.")
		if number == 1:
			if tuple(row) != HEADERS:
				raise ValueError("The spreadsheet columns do not match the stock count template.")
			continue
		if not any(value not in (None, "") for value in row):
			continue
		if len(row) > len(HEADERS):
			if any(value not in (None, "") for value in row[len(HEADERS):]):
				raise ValueError(f"Row {number}: unexpected spreadsheet columns.")
			row = row[:len(HEADERS)]
		rows.append((number, list(row) + [None] * (len(HEADERS) - len(row))))
	if not rows:
		raise ValueError("No physical quantities were found in the spreadsheet.")
	return rows
