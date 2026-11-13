from pkg.store import Store


def run(values: dict[str, int]) -> int:
    store = Store()
    for key, value in values.items():
        store.put(key, value)
    return total(store, list(values))


def total(store: Store, keys: list[str]) -> int:
    return sum(store.get(key) for key in keys)
