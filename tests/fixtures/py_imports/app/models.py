class Store:
    def __init__(self) -> None:
        self.items: dict[str, int] = {}

    def put(self, key: str, value: int) -> None:
        self.items[key] = self._clean(value)

    def _clean(self, value: int) -> int:
        return max(0, value)


def get(store: Store, key: str) -> int:
    return store.items.get(key, 0)
