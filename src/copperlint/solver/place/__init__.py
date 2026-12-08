"""Placer search: configuration, objective, move set, stages. Pure (no KiCad, network or file writing)."""

from copperlint.solver.place.config import BodySpec, PlaceConfig
from copperlint.solver.place.run import PlaceResult, place

__all__ = ["BodySpec", "PlaceConfig", "PlaceResult", "place"]
