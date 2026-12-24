#!/usr/bin/env python3
"""Dry-run-first repair for product text previously decoded as CP437."""

import argparse
import asyncio

from sqlalchemy import select, update
from sqlalchemy.orm import configure_mappers

import apps.inventory.models
import apps.marketing.models
import apps.orders.models
import apps.products.models
import apps.support.models
import apps.users.models  # noqa: F401
from apps.products.models import Product
from apps.products.text_encoding import repair_cp437_mojibake
from infrastructure.database.session import AsyncSessionLocal, close_db, init_db

TEXT_FIELDS = ("name", "name_am", "description", "description_am")


async def repair_products(*, apply: bool = False) -> int:
    """Report candidates, committing updates only when explicitly requested."""
    configure_mappers()
    await init_db()
    changed_count = 0
    try:
        async with AsyncSessionLocal() as session:
            columns = [getattr(Product, field) for field in TEXT_FIELDS]
            rows = (
                await session.execute(select(Product.id, *columns).order_by(Product.id))
            ).all()
            for row in rows:
                updates = {}
                for field in TEXT_FIELDS:
                    old_value = getattr(row, field)
                    new_value = repair_cp437_mojibake(old_value)
                    if new_value != old_value:
                        updates[field] = new_value
                        print(
                            f"product_id={row.id} field={field} "
                            f"before={old_value!a} after={new_value!a}"
                        )

                if updates:
                    changed_count += 1
                    if apply:
                        await session.execute(
                            update(Product).where(Product.id == row.id).values(**updates)
                        )

            if apply:
                await session.commit()
            else:
                await session.rollback()
    finally:
        await close_db()

    action = "Updated" if apply else "Would update"
    print(f"{action} {changed_count} product row(s).")
    return changed_count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    execution_mode = parser.add_mutually_exclusive_group()
    execution_mode.add_argument(
        "--apply",
        action="store_true",
        help="commit the exact CP437-to-UTF-8 repairs shown by the default dry run",
    )
    execution_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="list candidate repairs without changing database rows (the default)",
    )
    args = parser.parse_args()
    if not args.apply:
        print("Dry run only; pass --apply to commit listed changes.")
    asyncio.run(repair_products(apply=args.apply))


if __name__ == "__main__":
    main()
