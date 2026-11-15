from app import util
from app.models import Store
from app.models import get as get_value

from .util import dump


def run(values: dict[str, int]) -> str:
    store = Store()
    for key, value in values.items():
        store.put(key, value)
    first = get_value(store, "a")
    second = util.get(values, "b")
    return dump({"first": first, "second": second, "n": len(values)})
