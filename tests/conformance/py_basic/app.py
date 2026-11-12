import pkg
from pkg import Engine


def main():
    e = Engine()
    e.start()
    pkg.core.make()
