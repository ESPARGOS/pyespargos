"""Hardware revisions recognized by the SDK."""

from .hardware.espargos_one.densiflorus import BoardRevisionDensiflorus
from .hardware.revision import BoardRevision

__all__ = ["BoardRevision", "BoardRevisionDensiflorus"]

_ALL_REVISIONS = (BoardRevisionDensiflorus(),)
