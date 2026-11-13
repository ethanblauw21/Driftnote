from config import LIMIT, helper
from os import sep


def run():
    helper()
    return LIMIT + 1  # reads a variable imported from another module of the repo


def library_constant():
    return sep  # a library's value: not a variable of this repo


def as_value():
    return [helper]  # a function used as a value: not a variable, so no READS edge
