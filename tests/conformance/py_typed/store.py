from pathlib import Path


class Store:
    def rows(self, q):
        return [q]

    def walk(self):
        return self.rows("w")


class Child(Store):
    pass


def build(srv: Store):
    def tool(name):
        return srv.rows(name)  # closure over an annotated parameter of the enclosing function

    return tool


def typed_default(srv: "Store" = None):
    return srv.walk()  # string annotation


def optional(srv: Store | None = None, other=None):
    other.rows("x")  # no annotation
    return srv.rows("y")  # X | None


def inherited(c: Child):
    return c.walk()  # member inherited from Store


def local_annotation():
    s: Store = Store()
    return s.rows("z")  # annotated local


def ambiguous(u: Store | int):
    return u.rows("q")  # a union of two real types names no single class


def missing(srv: Store):
    return srv.nope()  # Store defines no such member


def external(p: Path):
    return p.exists()  # an imported library type


def constructed():
    e = Store()
    return e.rows("c")  # no annotation: the type is not inferred from the constructor


def not_imported(w: "Widget"):
    return w.spin()  # Widget exists in other.py but isn't imported here, so nothing proves which class it is


def make_store():
    return Store()


def reassigned():
    e = Store()
    e = Child()
    return e.rows("r")  # bound twice: which class it holds here isn't known


def from_factory():
    e = make_store()
    return e.rows("f")  # a factory function's result has no stated type


def shadowed(srv: Store):
    def inner():
        srv = make_store()
        return srv.rows("s")  # the inner binding hides the annotated parameter

    return inner


def shadowed_by_name(srv: Store, other):
    def inner():
        srv = other
        return srv.rows("a")  # a plain rebinding hides the annotated parameter too

    return inner
