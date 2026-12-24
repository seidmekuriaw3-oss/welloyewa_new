#!/usr/bin/env python3
"""Dry-run-first importer for reviewed category translations."""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.products.models import Category
from infrastructure.database.session import AsyncSessionLocal, close_db, init_db

EXPECTED_FIELDS = (
    "id",
    "slug",
    "parent_path",
    "name",
    "name_am",
    "name_om",
    "reviewer",
    "approved",
)
REQUIRED_ROW_FIELDS = ("id", "slug", "parent_path", "name", "reviewer", "approved")
TRANSLATION_FIELDS = ("name_am", "name_om")


class ImportInputError(ValueError):
    """Raised when an input file is malformed or incomplete."""


class ImportConflictError(ValueError):
    """Raised when category identity or translation values conflict."""

    def __init__(self, message: str, plan: ImportPlan | None = None):
        super().__init__(message)
        self.plan = plan


@dataclass(frozen=True)
class CategoryTranslationUpdate:
    category_id: int
    slug: str
    values: dict[str, str]


@dataclass(frozen=True)
class ImportPlan:
    total_rows: int
    approved_rows: int
    skipped_unapproved: int
    skipped_empty_fields: int
    already_filled_fields: int
    updates: tuple[CategoryTranslationUpdate, ...]


def _parse_approved(value: Any, row_number: int) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized == "true":
            return True
        if normalized == "false":
            return False
    raise ImportInputError(
        f"Row {row_number}: approved must be explicitly true or false."
    )


def _normalize_row(row: Any, row_number: int) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise ImportInputError(f"Row {row_number}: expected an object.")

    missing = [field for field in REQUIRED_ROW_FIELDS if field not in row]
    if missing:
        raise ImportInputError(
            f"Row {row_number}: missing required field(s): {', '.join(missing)}."
        )

    raw_id = row["id"]
    if isinstance(raw_id, bool):
        raise ImportInputError(f"Row {row_number}: id must be a positive integer.")
    try:
        category_id = int(raw_id)
    except (TypeError, ValueError) as exc:
        raise ImportInputError(f"Row {row_number}: id must be a positive integer.") from exc
    if category_id <= 0 or str(raw_id).strip() != str(category_id):
        raise ImportInputError(f"Row {row_number}: id must be a positive integer.")

    normalized: dict[str, Any] = {"id": category_id}
    for field in ("slug", "parent_path", "name", "reviewer"):
        value = row.get(field)
        if not isinstance(value, str):
            raise ImportInputError(f"Row {row_number}: {field} must be text.")
        normalized[field] = value.strip()
    for field in ("slug", "name", "reviewer"):
        if not normalized[field]:
            raise ImportInputError(f"Row {row_number}: {field} cannot be blank.")

    for field in TRANSLATION_FIELDS:
        value = row.get(field, "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise ImportInputError(f"Row {row_number}: {field} must be text.")
        normalized[field] = value.strip()

    normalized["approved"] = _parse_approved(row["approved"], row_number)
    return normalized


def load_translation_rows(path: str | Path) -> list[dict[str, Any]]:
    """Load and validate the supported CSV or JSON review format."""
    input_path = Path(path)
    try:
        content = input_path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ImportInputError(f"Unable to read input file: {input_path}") from exc

    suffix = input_path.suffix.lower()
    if suffix == ".csv":
        reader = csv.DictReader(content.splitlines())
        if reader.fieldnames is None:
            raise ImportInputError("CSV input must include a header row.")
        if any(not isinstance(field, str) or not field.strip() for field in reader.fieldnames):
            raise ImportInputError("CSV input contains a blank column name.")
        if len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ImportInputError("CSV input contains duplicate column names.")
        missing_headers = [field for field in EXPECTED_FIELDS if field not in reader.fieldnames]
        if missing_headers:
            raise ImportInputError(
                f"CSV input is missing column(s): {', '.join(missing_headers)}."
            )
        unexpected_headers = [field for field in reader.fieldnames if field not in EXPECTED_FIELDS]
        if unexpected_headers:
            raise ImportInputError(
                f"CSV input has unexpected column(s): {', '.join(unexpected_headers)}."
            )
        raw_rows = []
        for row_number, row in enumerate(reader, start=2):
            if None in row:
                raise ImportInputError(f"Row {row_number}: too many CSV fields.")
            raw_rows.append(row)
    elif suffix == ".json":
        try:
            decoded = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ImportInputError(f"Invalid JSON input at line {exc.lineno}.") from exc
        if isinstance(decoded, dict):
            raw_rows = decoded.get("categories")
        else:
            raw_rows = decoded
        if not isinstance(raw_rows, list):
            raise ImportInputError("JSON input must be an array of category objects.")
    else:
        raise ImportInputError("Input file extension must be .csv or .json.")

    return [_normalize_row(row, index) for index, row in enumerate(raw_rows, start=2)]


def build_import_plan(rows: list[dict[str, Any]], categories: list[Category]) -> ImportPlan:
    """Validate category identity and plan only fills of blank translation fields."""
    normalized_rows = [
        _normalize_row(row, index) for index, row in enumerate(rows, start=1)
    ]
    categories_by_id = {int(category.id): category for category in categories}
    proposed: dict[int, dict[str, str]] = {}
    category_slugs: dict[int, str] = {}
    conflicts: list[str] = []
    skipped_unapproved = 0
    skipped_empty_fields = 0
    already_filled_fields = 0
    approved_rows = 0

    for row_number, row in enumerate(normalized_rows, start=1):
        if not row["approved"]:
            skipped_unapproved += 1
            continue
        approved_rows += 1

        category = categories_by_id.get(row["id"])
        if category is None:
            conflicts.append(
                f"Row {row_number}: category ID {row['id']} does not exist."
            )
            continue
        if category.slug != row["slug"]:
            conflicts.append(
                f"Row {row_number}: category ID {row['id']} has a different slug."
            )
            continue

        category_slugs[row["id"]] = row["slug"]
        for field in TRANSLATION_FIELDS:
            value = row[field]
            if not value:
                skipped_empty_fields += 1
                continue

            existing = getattr(category, field) or ""
            if existing.strip():
                if existing.strip() == value:
                    already_filled_fields += 1
                else:
                    conflicts.append(
                        f"Row {row_number}: category ID {row['id']} field {field} "
                        "already contains a different value."
                    )
                continue

            previous = proposed.setdefault(row["id"], {}).get(field)
            if previous is not None and previous != value:
                conflicts.append(
                    f"Row {row_number}: conflicting proposed values for category "
                    f"ID {row['id']} field {field}."
                )
            else:
                proposed[row["id"]][field] = value

    updates = tuple(
        CategoryTranslationUpdate(category_id, category_slugs[category_id], values)
        for category_id, values in proposed.items()
        if values
    )
    plan = ImportPlan(
        total_rows=len(normalized_rows),
        approved_rows=approved_rows,
        skipped_unapproved=skipped_unapproved,
        skipped_empty_fields=skipped_empty_fields,
        already_filled_fields=already_filled_fields,
        updates=updates,
    )
    if conflicts:
        raise ImportConflictError(
            "Import conflicts:\n- " + "\n- ".join(conflicts),
            plan=plan,
        )
    return plan


async def import_category_rows(
    session: AsyncSession,
    rows: list[dict[str, Any]],
    *,
    apply: bool = False,
) -> ImportPlan:
    """Plan the import and mutate ORM objects only when explicitly requested."""
    statement = select(Category).order_by(Category.id)
    if apply:
        statement = statement.with_for_update()
    categories = list((await session.scalars(statement)).all())
    plan = build_import_plan(rows, categories)
    if apply:
        categories_by_id = {int(category.id): category for category in categories}
        for update in plan.updates:
            category = categories_by_id[update.category_id]
            for field, value in update.values.items():
                setattr(category, field, value)
        await session.flush()
    return plan


def _print_plan(plan: ImportPlan, *, apply: bool) -> None:
    action = "Updated" if apply else "Would update"
    for update in plan.updates:
        values = ", ".join(
            f"{field}={value!r}" for field, value in update.values.items()
        )
        print(f"{action} category_id={update.category_id} slug={update.slug}: {values}")
    updated_fields = sum(len(update.values) for update in plan.updates)
    print(
        f"Rows: {plan.total_rows}; approved: {plan.approved_rows}; "
        f"skipped unapproved: {plan.skipped_unapproved}; "
        f"already-filled fields: {plan.already_filled_fields}; "
        f"blank proposals: {plan.skipped_empty_fields}; "
        f"{action.lower()} fields: {updated_fields}."
    )


async def run_import(path: Path, *, apply: bool = False) -> ImportPlan:
    rows = load_translation_rows(path)
    await init_db()
    try:
        async with AsyncSessionLocal() as session:
            if apply:
                async with session.begin():
                    plan = await import_category_rows(session, rows, apply=True)
            else:
                plan = await import_category_rows(session, rows)
                await session.rollback()
    finally:
        await close_db()

    _print_plan(plan, apply=apply)
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Reviewed category translation CSV or JSON")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write approved translations; default is a read-only dry run",
    )
    args = parser.parse_args()

    if not args.apply:
        print("Dry run only; no database changes will be made.")
    try:
        asyncio.run(run_import(args.input, apply=args.apply))
    except ImportConflictError as exc:
        if exc.plan is not None:
            _print_plan(exc.plan, apply=False)
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from None
    except ImportInputError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from None
    except SQLAlchemyError:
        print(
            "Database operation failed; connection details were not displayed.",
            file=sys.stderr,
        )
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
