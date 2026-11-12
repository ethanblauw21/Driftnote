from .. import shapes
from ..shapes import Shape as S
import lib.shapes as sh


def total(items, scale=shapes.Shape("x").area()):
    def one(item):
        return item.area()

    return sum(one(i) for i in items) + scale


def build():
    a = shapes.Square(2)
    b = sh.Square.unit()
    return total([a, b, S("y")])
