import os

from .base import DmsAdapter


def get_adapter() -> DmsAdapter:
    """ADAPTER=mock（默认）/ dms"""
    kind = os.environ.get("ADAPTER", "mock").lower()
    if kind == "dms":
        from .dms import DmsConsoleAdapter
        return DmsConsoleAdapter()
    from .mock import MockAdapter
    return MockAdapter()
