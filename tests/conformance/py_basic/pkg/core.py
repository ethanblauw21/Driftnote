import json
from .util import helper, Base as B


class Engine(B):
    """Runs things."""

    def start(self):
        self.step()
        return helper(1)

    def step(self):
        json.dumps({})
        print("x")
        self.fail()


def make():
    return Engine()
