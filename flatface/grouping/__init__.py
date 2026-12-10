"""Merge smooth facet patches (experimental, off by default): the grouping pass as a post-pass on the rebuild's
STL-surface result. See merge.py for what it does, the checks every merged face passes, and the Fusion caveats."""
from .merge import GroupingTimeUp, merge_smooth_patches

__all__ = ['GroupingTimeUp', 'merge_smooth_patches']
