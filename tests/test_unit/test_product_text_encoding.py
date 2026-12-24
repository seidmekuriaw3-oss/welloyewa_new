from apps.products.models import Product
from apps.products.text_encoding import repair_cp437_mojibake


def test_repairs_cp437_mojibake_and_leaves_clean_utf8_unchanged():
    clean = "ቀሚስ"
    mojibake = clean.encode("utf-8").decode("cp437")

    assert mojibake == "ßëÇßêÜßê╡"
    assert repair_cp437_mojibake(mojibake) == clean
    assert repair_cp437_mojibake(clean) == clean
    assert repair_cp437_mojibake("Kettle") == "Kettle"
    assert repair_cp437_mojibake(None) is None


def test_product_model_normalizes_mojibake_on_text_assignment():
    clean = "ቀሚስ"
    mojibake = clean.encode("utf-8").decode("cp437")

    product = Product(
        name=mojibake,
        name_am=mojibake,
        description=mojibake,
        description_am=clean,
    )

    assert product.name == clean
    assert product.name_am == clean
    assert product.description == clean
    assert product.description_am == clean


def test_repair_utility_registers_all_models_before_mapper_configuration():
    from scripts import repair_product_cp437_mojibake

    repair_product_cp437_mojibake.configure_mappers()
