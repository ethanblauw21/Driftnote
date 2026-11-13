__all__ = ["LIMIT"]
LIMIT = 10
QUERY = "MATCH (n) RETURN n"
TIMEOUT: float = 2.5
cache = {}


def helper():
    return LIMIT  # reads a module-level variable


def uses_query():
    return QUERY.format()  # reads QUERY; the method call on a str value proves no target


def shadowed():
    LIMIT = 3
    return LIMIT  # a local of the same name: not the module variable


def param_shadow(TIMEOUT):
    return TIMEOUT  # a parameter of the same name: not the module variable


def nested():
    def inner():
        return cache  # a nested function reads the module variable

    return inner
