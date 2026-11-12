class Base:
    def fail(self):
        raise ValueError("no")


def helper(n):
    return n


def unknown_caller(x):
    x.anything()
