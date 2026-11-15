def subtotal(prices: list[int]) -> int:
    total = 0
    for price in prices:
        total = total + price
    return total


def discount(amount: int, percent: int) -> int:
    if percent > 100:
        return 0
    return amount - amount * percent // 100


def tax(amount: int) -> int:
    return amount * 24 // 100
