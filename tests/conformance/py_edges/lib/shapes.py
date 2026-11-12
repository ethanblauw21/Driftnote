__all__ = ["Square"]


def registry(cls):
    return cls


class Shape:
    def __init__(self, name):
        self.name = name

    def area(self):
        return 0


@registry
class Square(Shape):
    def __init__(self, side):
        super().__init__("square")
        self.side = side

    @property
    def size(self):
        return self.side

    @size.setter
    def size(self, value):
        self.side = value

    @classmethod
    def unit(cls):
        return cls(1)

    @staticmethod
    def describe():
        return Square.unit().area()

    def area(self):
        return self.side * self.side
