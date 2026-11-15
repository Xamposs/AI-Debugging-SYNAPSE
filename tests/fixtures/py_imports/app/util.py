import json


def get(data: dict[str, int], key: str) -> int:
    return data.get(key, 0)


def dump(data: dict[str, int]) -> str:
    return json.dumps(data)
