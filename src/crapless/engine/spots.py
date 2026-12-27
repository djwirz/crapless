"""What may be put on a spot, as the core answers it."""

from dataclasses import dataclass


@dataclass(frozen=True)
class SpotOptions:
    amount: int
    """The chips there now."""
    step: int
    """A bet here must be a multiple of this to pay out evenly."""
    low: int | None
    """The smallest total that can be set now. None if the spot cannot be bet."""
    high: int | None
    """The largest, allowing for the table limit and the player's bankroll."""
    removable: bool
    """Whether the chips there can be taken down."""
