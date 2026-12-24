from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from apps.products.default_categories import MARKETPLACE_CATEGORY_ADDITIONS
from scripts import seed_data
from scripts.seed_data import CATEGORIES, PRODUCT_PHOTOS, PRODUCTS, product_img


def test_marketplace_category_defaults_are_additive_and_three_levels_deep():
    original_slugs = {
        "electronics",
        "clothing",
        "food",
        "beauty",
        "home",
        "sports",
        "smartphones",
        "habesha-kemis",
        "injera-teff",
        "coffee",
    }
    added_by_slug = {category["slug"]: category for category in MARKETPLACE_CATEGORY_ADDITIONS}
    known_slugs = original_slugs | set(added_by_slug)

    assert [category["slug"] for category in CATEGORIES[:10]] == [
        "electronics",
        "clothing",
        "food",
        "beauty",
        "home",
        "sports",
        "smartphones",
        "habesha-kemis",
        "injera-teff",
        "coffee",
    ]
    assert len(added_by_slug) == len(MARKETPLACE_CATEGORY_ADDITIONS)
    assert not (original_slugs & set(added_by_slug))
    assert all(
        category.get("parent_slug") is None or category["parent_slug"] in known_slugs
        for category in MARKETPLACE_CATEGORY_ADDITIONS
    )
    assert added_by_slug["vehicles-auto-services"]["parent_slug"] == "vehicles"
    assert added_by_slug[
        "vehicles-auto-services-servicing-mechanical-repairs"
    ]["parent_slug"] == "vehicles-auto-services"
    assert added_by_slug["fashion-womens-fashion-womens-clothing"]["parent_slug"] == (
        "fashion-womens-fashion"
    )
    assert len(MARKETPLACE_CATEGORY_ADDITIONS) == 185
    assert all(category.get("name_am") is None for category in MARKETPLACE_CATEGORY_ADDITIONS)
    assert all("name_om" not in category for category in MARKETPLACE_CATEGORY_ADDITIONS)

    expected_children = {
        "beauty-personal-care": {
            "Hair Beauty",
            "Face Care",
            "Oral Care",
            "Body Care",
            "Fragrance",
            "Makeup",
            "Sexual Wellness",
            "Tools & Accessories",
            "Vitamins & Supplements",
            "Massagers",
            "Health & Beauty Services",
        },
        "services": {
            "Business Support & Language Services",
            "Design & Digital Marketing",
            "Agriculture & Farm Services",
            "Building & Trades Services",
            "Auto Services",
            "Computer & IT Services",
            "Device & Equipment Repair",
            "Cleaning Services",
            "Printing Services",
            "Manufacturing Services",
            "Logistics Services",
            "Legal Services",
            "Accounting, Tax & Financial Services",
        },
        "repair-construction": {
            "Electrical Equipment",
            "Building Materials & Supplies",
            "Plumbing & Water Systems",
            "Electrical Hand Tools",
            "Hand Tools",
            "Measuring & Testing Tools",
            "Hardware & Fasteners",
            "Doors & Security",
            "Windows & Glass",
            "Other Repair & Construction Items",
            "Building & Trades Services",
            "Device & Equipment Repair",
        },
        "repair-construction-electrical-equipment": {
            "Generators",
            "Solar & Renewable",
            "Inverters & Backup Batteries",
            "Stabilizers & Voltage Protection",
            "Switches, Sockets & Distribution",
            "Welding Machinery & Construction",
            "Industrial Electrical & Automation",
            "Cables & Wires",
            "Electronic Components & Sensors",
        },
        "repair-construction-building-trades-services": {
            "Painting & Wall Finishes",
            "Flooring & Tiling",
            "Ceiling, Drywall & Partition Installation",
            "Borehole, Water Tank & Pool Services",
            "Security & Access Control Installation",
            "Welding, Metalwork & Steel Structures",
            "Plumbing & Sanitation Services",
            "Electrical Services",
            "Solar, Inverter & Backup Power Installation",
            "Masonry, Concrete & Plastering",
            "Architecture, Engineering & Surveying",
            "Roofing & Waterproofing",
        },
        "repair-construction-device-equipment-repair": {
            "TV, Audio, Camera & Game Console Repair",
            "Kitchen & Laundry Appliance Repair",
            "Mobile Phone & Tablet Repair",
            "Furniture, Upholstery & Furnishings Repair",
            "Computer & Office Equipment Repair",
            "Generators, Power Tools & Equipment Repair",
            "Personal Goods & Accessories Repair",
            "Bicycle, E-Bike & Small Mobility Repair",
            "Machinery & Commercial Equipment Repair",
            "Keys, Locks & Safes",
            "Specialist Equipment & Devices Repair",
            "Agricultural, Workshop & Field Equipment Repair",
        },
        "commercial-equipment-tools": {
            "Medical Equipment & Supplies",
            "Safety Equipment & Protective Gear",
            "Manufacturing Equipment",
            "Manufacturing Materials & Supplies",
            "Retail & Store Equipment",
            "Restaurant & Catering Equipment",
            "Stationery & Office Equipment",
            "Salon & Beauty Equipment",
            "Printing & Graphics Equipment",
            "Stage & Event Equipment",
            "Manufacturing Services",
        },
        "seeking-work-cvs": {
            "Accounting & Finance CVs",
            "Advertising & Marketing CVs",
            "Arts & Entertainment CVs",
            "Childcare & Babysitting CVs",
            "Clerical & Administrative CVs",
            "Computing & IT CVs",
            "Construction & Skilled Trade CVs",
            "Consulting & Strategy CVs",
            "Customer Service CVs",
            "Driver CVs",
            "Engineering & Architecture CVs",
            "Farming & Veterinary CVs",
            "Gardening & Landscaping CVs",
            "Health & Beauty CVs",
            "Healthcare & Nursing CVs",
        },
        "business-industry": {
            "Business for Sale & Investment",
            "Import/Export & Logistics",
            "Wholesale & Bulk",
            "Business Services",
            "Commercial Property For Rent",
            "Commercial Property For Sale",
        },
    }
    for parent_slug, expected_names in expected_children.items():
        assert {
            category["name"]
            for category in MARKETPLACE_CATEGORY_ADDITIONS
            if category.get("parent_slug") == parent_slug
        } == expected_names


@pytest.mark.asyncio
async def test_seed_categories_skips_categories_with_existing_slugs(monkeypatch):
    existing = SimpleNamespace(id=42, slug="existing-category")
    query_result = Mock()
    query_result.scalars.return_value.first.return_value = existing
    session = SimpleNamespace(
        execute=AsyncMock(return_value=query_result),
        add=Mock(),
        flush=AsyncMock(),
    )
    monkeypatch.setattr(
        seed_data,
        "CATEGORIES",
        [{"name": "Existing", "name_am": None, "slug": "existing-category"}],
    )

    categories_by_slug = await seed_data._seed_categories(session)

    assert categories_by_slug == {"existing-category": existing}
    session.add.assert_not_called()
    session.flush.assert_not_awaited()


def test_seed_photos_cover_twenty_distinct_demo_products():
    assert len(PRODUCT_PHOTOS) == 20
    assert len(set(PRODUCT_PHOTOS.values())) == 20
    assert set(PRODUCT_PHOTOS).issubset({product["slug"] for product in PRODUCTS})


def test_seed_photo_url_is_pexels_for_curated_products_and_picsum_for_rest():
    curated = next(
        product for product in PRODUCTS if product["slug"] == "samsung-galaxy-a34-5g"
    )
    uncurated = next(
        product for product in PRODUCTS if product["slug"] == "solar-led-lantern-30w"
    )

    assert product_img(curated).startswith("https://images.pexels.com/photos/")
    assert product_img(uncurated).startswith("https://picsum.photos/seed/")


def test_homepage_uses_configurable_video_ads_with_empty_state():
    template = (
        Path(__file__).resolve().parents[2]
        / "bot"
        / "web_app"
        / "templates"
        / "index.html"
    )
    content = template.read_text(encoding="utf-8")

    assert '<section class="home-video-ads"' in content
    assert 'id="homeVideoAdsTrack"' in content
    assert 'id="homeVideoAdsEmpty"' in content
    assert "const HOME_VIDEO_ADS =" in content
    assert "initHomeVideoAds();" in content
