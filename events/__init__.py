"""Shared event reader for the offline authoring tools.
离线制作工具共用的事件读取器。
"""

from .authoring import local_templates, source_inputs
from .bosses import remembrances
from .index import EventIndex, Location, Resolution
from .rewards import Award, TUTORIAL, lot_chain, object_roots, rewards

__all__ = ["Award", "EventIndex", "Location", "Resolution", "TUTORIAL",
           "local_templates", "lot_chain", "object_roots", "remembrances", "rewards", "source_inputs"]
