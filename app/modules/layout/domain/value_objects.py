"""Layout documents: the presentation state from ui-contract.md, kept apart from meaning (I6)."""

from enum import StrEnum

from app.shared.entity import Document


class Lens(StrEnum):
    ARCHITECT = "architect"
    NETWORK = "network"
    SECOPS = "secops"
    COST = "cost"


class Side(StrEnum):
    TOP = "top"
    RIGHT = "right"
    BOTTOM = "bottom"
    LEFT = "left"


class Point(Document):
    x: float
    y: float


class Size(Document):
    width: float
    height: float


class Colors(Document):
    background: str | None = None
    border: str | None = None
    text: str | None = None


class EdgePoints(Document):
    """Which of the four connection handles are enabled."""

    left: bool = True
    right: bool = True
    top: bool = True
    bottom: bool = True


class Spacing(Document):
    auto_margin: bool = True
    auto_padding: bool = True
    margin: float | None = None  # reserved space, grows with connections


class NodeLayout(Document):
    """Position is relative to the parent container, so moving a VPC moves its children."""

    position: Point
    size: Size
    relative_to: str = "parent"
    color: Colors | None = None
    edges: EdgePoints | None = None
    spacing: Spacing | None = None
    collapsed: bool = False
    pinned: bool = False  # False = auto-layout (ELK) owns the position
    z: int = 0


class EdgeLayout(Document):
    source_side: Side | None = None
    target_side: Side | None = None
    waypoints: list[Point] = []
    label_offset: float = 0.5


class Viewport(Document):
    x: float = 0
    y: float = 0
    zoom: float = 1
