# ============================
# WOLLOYEWA STORE BOT - PRODUCTS API TESTS
# ============================
"""Tests for product management endpoints."""

import pytest
from httpx import AsyncClient


@pytest.mark.api
class TestProductEndpoints:
    """Tests for product endpoints."""

    async def test_get_products(self, client: AsyncClient):
        """Test getting list of products."""
        response = await client.get("/api/v1/products/")

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert "total" in data
        assert "page" in data
        assert "page_size" in data

    async def test_get_products_with_pagination(self, client: AsyncClient):
        """Test getting products with pagination."""
        response = await client.get("/api/v1/products/?page=1&page_size=5")

        assert response.status_code == 200
        data = response.json()
        assert data["page"] == 1
        assert data["page_size"] == 5

    async def test_get_products_with_filters(self, client: AsyncClient):
        """Test getting products with filters."""
        response = await client.get(
            "/api/v1/products/?category=electronics&min_price=100&max_price=5000"
        )

        assert response.status_code == 200
        data = response.json()
        assert "items" in data

    async def test_get_featured_products(self, client: AsyncClient):
        """Test getting featured products."""
        response = await client.get("/api/v1/products/featured?limit=5")

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)

    async def test_get_new_arrivals(self, client: AsyncClient):
        """Test getting new arrivals."""
        response = await client.get("/api/v1/products/new-arrivals?limit=5")

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)

    async def test_get_product_by_id(self, client: AsyncClient):
        """Test getting product by ID."""
        # First get a product ID from the list
        list_response = await client.get("/api/v1/products/")
        products = list_response.json().get("items", [])

        if products:
            product_id = products[0]["id"]
            response = await client.get(f"/api/v1/products/{product_id}")

            assert response.status_code == 200
            data = response.json()
            assert data["id"] == product_id
        else:
            pytest.skip("No products found to test")

    async def test_get_product_not_found(self, client: AsyncClient):
        """Test getting non-existent product."""
        response = await client.get("/api/v1/products/99999")

        assert response.status_code == 404

    async def test_search_products(self, client: AsyncClient):
        """Test product search."""
        response = await client.get("/api/v1/products/?search=phone")

        assert response.status_code == 200
        data = response.json()
        assert "items" in data


class TestProductReviewsEndpoints:
    """Tests for product review endpoints."""

    async def test_get_product_reviews(self, client: AsyncClient):
        """Test getting product reviews."""
        # First get a product ID
        list_response = await client.get("/api/v1/products/")
        products = list_response.json().get("items", [])

        if products:
            product_id = products[0]["id"]
            response = await client.get(f"/api/v1/products/{product_id}/reviews")

            assert response.status_code == 200
            data = response.json()
            assert "items" in data
            assert "total" in data

    async def test_get_product_review_summary(self, client: AsyncClient):
        """Test getting product review summary."""
        list_response = await client.get("/api/v1/products/")
        products = list_response.json().get("items", [])

        if products:
            product_id = products[0]["id"]
            response = await client.get(f"/api/v1/products/{product_id}/reviews/summary")

            assert response.status_code == 200
            data = response.json()
            assert "total_reviews" in data
            assert "average_rating" in data

    async def test_create_product_review(self, client: AsyncClient, sample_user_data, auth_token):
        """Test creating product review."""
        # Register user
        await client.post("/api/v1/users/register", json=sample_user_data)

        # Get a product ID
        list_response = await client.get("/api/v1/products/")
        products = list_response.json().get("items", [])

        if products:
            product_id = products[0]["id"]

            review_data = {
                "rating": 5,
                "title": "Great product!",
                "comment": "I really love this product.",
            }
            headers = {"Authorization": f"Bearer {auth_token}"}
            response = await client.post(
                f"/api/v1/products/{product_id}/reviews", json=review_data, headers=headers
            )

            assert response.status_code == 201
            data = response.json()
            assert data["rating"] == 5


class TestCategoryEndpoints:
    """Tests for category endpoints."""

    async def test_get_categories(self, client: AsyncClient):
        """Test getting all categories."""
        response = await client.get("/api/v1/products/categories")

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)

    async def test_get_category_tree(self, client: AsyncClient):
        """Test getting category tree."""
        response = await client.get("/api/v1/products/categories/tree")

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)

    async def test_category_list_response_includes_afaan_oromo_without_changing_identity(
        self, monkeypatch
    ):
        from datetime import datetime
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock

        from infrastructure.api.v1.endpoints import products as products_endpoint

        category = SimpleNamespace(
            id=37,
            name="Appliances",
            name_am="AM_TRANSLATION",
            name_om="OM_TRANSLATION",
            slug="appliances",
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        service = SimpleNamespace(get_all_categories=AsyncMock(return_value=[category]))
        monkeypatch.setattr(products_endpoint, "CategoryService", lambda _db: service)

        response = await products_endpoint.get_categories(db=Mock())

        assert len(response) == 1
        assert response[0].model_dump()["id"] == 37
        assert response[0].model_dump()["name"] == "Appliances"
        assert response[0].model_dump()["name_am"] == "AM_TRANSLATION"
        assert response[0].model_dump()["name_om"] == "OM_TRANSLATION"
        assert response[0].model_dump()["slug"] == "appliances"

    async def test_category_tree_route_keeps_localized_names_and_parent_ids(self, monkeypatch):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock

        from infrastructure.api.v1.endpoints import products as products_endpoint

        tree = [
            {
                "id": 37,
                "name": "Appliances",
                "name_am": None,
                "name_om": "OM_TRANSLATION",
                "slug": "appliances",
                "children": [],
            }
        ]
        service = SimpleNamespace(get_category_tree=AsyncMock(return_value=tree))
        monkeypatch.setattr(products_endpoint, "CategoryService", lambda _db: service)

        response = await products_endpoint.get_category_tree(db=Mock())

        assert response[0]["id"] == 37
        assert response[0]["name"] == "Appliances"
        assert response[0]["name_am"] is None
        assert response[0]["name_om"] == "OM_TRANSLATION"

    async def test_category_tree_builders_include_name_om(self, monkeypatch):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock

        from apps.products.category_manager import CategoryManager
        from apps.products.repository import CategoryRepository

        parent = SimpleNamespace(
            id=37,
            name="Appliances",
            name_am=None,
            name_om="OM_TRANSLATION",
            slug="appliances",
            parent_id=None,
            image_url=None,
            description=None,
            icon_url=None,
            product_count=2,
            is_active=True,
            is_featured=False,
            display_order=1,
        )
        child = SimpleNamespace(
            id=38,
            name="Cookware",
            name_am=None,
            name_om=None,
            slug="cookware",
            parent_id=37,
            image_url=None,
            description=None,
            icon_url=None,
            product_count=1,
            is_active=True,
            is_featured=False,
            display_order=2,
        )
        repository = CategoryRepository(Mock())
        monkeypatch.setattr(
            repository, "get_all", AsyncMock(return_value=[parent, child])
        )

        repository_tree = await repository.get_tree()
        query_result = Mock()
        query_result.scalars.return_value.all.return_value = [parent, child]
        manager = CategoryManager(Mock())
        manager.db.execute = AsyncMock(return_value=query_result)
        manager_tree = await manager.get_category_tree()

        assert repository_tree[0]["name_om"] == "OM_TRANSLATION"
        assert repository_tree[0]["children"][0]["name_om"] is None
        assert manager_tree[0]["name_om"] == "OM_TRANSLATION"
        assert manager_tree[0]["children"][0]["id"] == 38

    async def test_category_update_omitted_or_blank_translations_are_preserved(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock

        from apps.products.schemas import CategoryUpdate
        from apps.products.services import CategoryService

        category = SimpleNamespace(
            id=37,
            name="Appliances",
            slug="appliances",
            parent_id=None,
            name_am="AM_EXISTING",
            name_om="OM_EXISTING",
        )
        service = CategoryService(Mock())
        service.get_category = AsyncMock(return_value=category)
        service.category_repo.get_by_slug = AsyncMock(return_value=None)
        service.category_repo.update = AsyncMock(return_value=category)

        await service.update_category(
            37,
            CategoryUpdate(name="Home Appliances", name_am="  ", name_om=""),
        )
        await service.update_category(37, CategoryUpdate(name="Another Name"))

        update_data = service.category_repo.update.await_args_list[0].args[1]
        assert update_data["name"] == "Home Appliances"
        assert update_data["slug"] == "home-appliances"
        assert "name_am" not in update_data
        assert "name_om" not in update_data
        omitted_data = service.category_repo.update.await_args_list[1].args[1]
        assert "name_am" not in omitted_data
        assert "name_om" not in omitted_data


class TestVendorProductEndpoints:
    """Tests for vendor product management endpoints."""

    async def test_pending_vendor_cannot_access_products(
        self, client: AsyncClient, sample_user_data, sample_vendor_application_data, auth_token
    ):
        """A submitted but unapproved application must not grant vendor access."""
        # Register as vendor
        await client.post("/api/v1/users/register", json=sample_user_data)
        vendor_data = sample_vendor_application_data
        headers = {"Authorization": f"Bearer {auth_token}"}
        await client.post("/api/v1/users/vendor/register", json=vendor_data, headers=headers)

        # Get vendor products
        response = await client.get("/api/v1/products/vendor/products", headers=headers)

        assert response.status_code == 403

    async def test_create_product(
        self,
        client: AsyncClient,
        sample_user_data,
        sample_product_data,
        sample_vendor_application_data,
        auth_token,
    ):
        """A pending vendor application cannot create products."""
        # Register as vendor
        await client.post("/api/v1/users/register", json=sample_user_data)
        vendor_data = sample_vendor_application_data
        headers = {"Authorization": f"Bearer {auth_token}"}
        await client.post("/api/v1/users/vendor/register", json=vendor_data, headers=headers)

        # Create product
        response = await client.post("/api/v1/products/", json=sample_product_data, headers=headers)

        assert response.status_code == 403


__all__ = [
    "TestCategoryEndpoints",
    "TestProductEndpoints",
    "TestProductReviewsEndpoints",
    "TestVendorProductEndpoints",
]
