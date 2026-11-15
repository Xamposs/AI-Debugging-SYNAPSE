from shop.pricing import discount, subtotal, tax


def checkout(prices: list[int], percent: int) -> int:
    net = discount(subtotal(prices), percent)
    return net + tax(net)


def is_free(prices: list[int]) -> bool:
    return len(prices) == 0 or subtotal(prices) == 0
