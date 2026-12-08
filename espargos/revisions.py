"""Hardware revisions recognized by the SDK."""

from .hardware.espargos_one.board import EspargosOne
from .hardware.revision import BoardRevision

BoardRevisionDensiflorus = EspargosOne

__all__ = ["BoardRevision", "EspargosOne", "BoardRevisionDensiflorus"]

_ALL_REVISIONS = (EspargosOne(),)
