class Store:
    def __init__(self) -> None:
        self.items: dict[str, int] = {}

    def put(self, key: str, value: int) -> None:
        self.items[key] = normalize(value)

    def get(self, key: str) -> int:
        return self.items[key]


def normalize(value: int) -> int:
    return max(0, value)
