from shop.cart import checkout, is_free
from shop.pricing import discount, subtotal, tax


def test_subtotal() -> None:
    assert subtotal([10, 20]) == 30


def test_discount() -> None:
    assert discount(200, 10) == 180


def test_discount_over_100() -> None:
    assert discount(200, 150) == 0


def test_tax() -> None:
    assert tax(100) == 24


def test_checkout() -> None:
    assert checkout([100, 100], 50) == 124


def test_is_free_empty() -> None:
    assert is_free([]) is True


def test_is_free_zero_prices() -> None:
    assert is_free([0, 0]) is True


def test_is_free_paid() -> None:
    assert is_free([5]) is False
