import csv
import json
from datetime import datetime

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.products.models import Category
from scripts.import_category_translations import (
    ImportConflictError,
    ImportInputError,
    build_import_plan,
    import_category_rows,
    load_translation_rows,
)


@pytest.fixture
async def category_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Category.__table__.create)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        now = datetime.now()
        session.add_all(
            [
                Category(
                    id=1,
                    name="Electronics",
                    name_am=" ",
                    name_om=None,
                    slug="electronics",
                    created_at=now,
                    updated_at=now,
                ),
                Category(
                    id=2,
                    name="Books",
                    name_am="AM_EXISTING",
                    name_om=" ",
                    slug="books",
                    parent_id=1,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        await session.commit()
        yield session

    await engine.dispose()


def translation_row(
    category_id=1,
    slug="electronics",
    *,
    name_am="AM_PROPOSED",
    name_om="OM_PROPOSED",
    approved=True,
):
    return {
        "id": category_id,
        "slug": slug,
        "parent_path": "",
        "name": "Electronics",
        "name_am": name_am,
        "name_om": name_om,
        "reviewer": "reviewer-1",
        "approved": approved,
    }


@pytest.mark.asyncio
async def test_importer_dry_run_does_not_change_category_translations(category_session):
    plan = await import_category_rows(category_session, [translation_row()])

    assert len(plan.updates) == 1
    await category_session.rollback()
    category = await category_session.get(Category, 1)
    assert category.name_am == " "
    assert category.name_om is None
    assert category.name == "Electronics"


@pytest.mark.asyncio
async def test_importer_apply_fills_only_blank_fields_and_preserves_ids_and_relationships(
    category_session,
):
    rows = [
        translation_row(),
        translation_row(
            category_id=2,
            slug="books",
            name_am="AM_EXISTING",
            name_om="OM_CHILD",
        ),
    ]

    async with category_session.begin():
        plan = await import_category_rows(category_session, rows, apply=True)

    root = await category_session.get(Category, 1)
    child = await category_session.get(Category, 2)
    assert plan.already_filled_fields == 1
    assert root.name_am == "AM_PROPOSED"
    assert root.name_om == "OM_PROPOSED"
    assert root.name == "Electronics"
    assert child.name_am == "AM_EXISTING"
    assert child.name_om == "OM_CHILD"
    assert child.parent_id == root.id == 1


def test_importer_skips_unapproved_rows():
    plan = build_import_plan(
        [translation_row(category_id=999, slug="not-found", approved="false")],
        [],
    )

    assert plan.skipped_unapproved == 1
    assert plan.approved_rows == 0
    assert not plan.updates


@pytest.mark.asyncio
async def test_importer_aborts_on_id_slug_mismatch(category_session):
    with pytest.raises(ImportConflictError, match="different slug"):
        await import_category_rows(
            category_session,
            [translation_row(slug="wrong-slug")],
        )
    await category_session.rollback()


@pytest.mark.asyncio
async def test_importer_conflict_aborts_without_partial_updates(category_session):
    rows = [
        translation_row(),
        translation_row(
            category_id=2,
            slug="books",
            name_am="AM_DIFFERENT",
            name_om="OM_CHILD",
        ),
    ]

    with pytest.raises(ImportConflictError, match="already contains a different value"):
        async with category_session.begin():
            await import_category_rows(category_session, rows, apply=True)

    root = await category_session.get(Category, 1)
    assert root.name_am == " "
    assert root.name_om is None


def test_importer_loads_csv_and_json_and_rejects_malformed_fields(tmp_path):
    csv_path = tmp_path / "translations.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=translation_row().keys())
        writer.writeheader()
        writer.writerow(translation_row())
    json_path = tmp_path / "translations.json"
    json_path.write_text(json.dumps([translation_row()]), encoding="utf-8")
    malformed_path = tmp_path / "malformed.json"
    malformed_path.write_text(json.dumps([{"id": 1, "slug": "electronics"}]), encoding="utf-8")

    assert load_translation_rows(csv_path)[0]["approved"] is True
    assert load_translation_rows(json_path)[0]["name_om"] == "OM_PROPOSED"
    with pytest.raises(ImportInputError, match="missing required field"):
        load_translation_rows(malformed_path)


def test_importer_rejects_approval_values_other_than_explicit_boolean():
    with pytest.raises(ImportInputError, match="explicitly true or false"):
        build_import_plan(
            [translation_row(approved="yes")],
            [],
        )
