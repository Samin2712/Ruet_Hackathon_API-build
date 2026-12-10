def jtype(value):
    return {
        type(None): "null",
        bool: "bool",
        int: "int",
        str: "str",
        list: "list",
        dict: "obj",
    }.get(type(value), "other")


def strict_eq(left, right):
    if type(left) is not type(right):
        return False
    if type(left) is list:
        return len(left) == len(right) and all(
            strict_eq(a, b) for a, b in zip(left, right)
        )
    if type(left) is dict:
        return left.keys() == right.keys() and all(
            strict_eq(left[key], right[key]) for key in left
        )
    return left == right


def field(obj, path):
    for key in path.split("."):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj
