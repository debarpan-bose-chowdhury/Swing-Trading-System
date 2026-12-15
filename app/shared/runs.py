"""Run plumbing shared by the stages: the error a stage's run lock raises when another run holds it."""


class Busy(Exception):
    """Another stage holds the run lock."""
