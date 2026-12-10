"""begin_part (design_snap.py): each part's build first gives the surface objects the pass wrote for the part before
their values as recognised, then forgets them (so they are neither touched again nor kept alive), and empties the
frame cache; unsnap_objects then reaches this part's objects only.
usage: python -I check_begin_part.py <engine folder>"""
import gc
import sys
import weakref

import numpy as np

sys.path.insert(0, sys.argv[1])
from flatface import design_snap as ds  # noqa: E402
from flatface.rebuild_recognise import Cylinder  # noqa: E402


def snapped(obj, radius):                      # what to_engine does to a curved surface (registering it first)
    if id(obj) not in ds.ORIGINALS:
        ds.ORIGINALS[id(obj)] = (obj, ds._values_of(obj))
    obj.radius, obj.design = radius, {'relations': ['test'], 'direction': None}


def as_recognised(obj, radius):
    return obj.radius == radius and not hasattr(obj, 'design')


a = Cylinder(np.array([0.0, 0.0, 1.0]), np.array([1.0, 2.0, 0.0]), 5.0001)
ds.begin_part()                                     # part A
snapped(a, 5.0)
ds.frame_of(np.array([0.6, 0.8, 0.0]))
assert len(ds.ORIGINALS) == 1 and len(ds._FRAMES) == 1

b = Cylinder(np.array([1.0, 0.0, 0.0]), np.array([0.0, 3.0, 4.0]), 2.4999)
ds.begin_part()                                     # part B: A's object as recognised, then forgotten
assert not ds.ORIGINALS and not ds._FRAMES and as_recognised(a, 5.0001)
snapped(b, 2.5)
saved = ds.unsnap_objects()
assert len(saved) == 1 and saved[0][0] is b and as_recognised(b, 2.4999), 'unsnap reached beyond the part'
ds.resnap_objects(saved)
assert b.radius == 2.5 and b.design is not None

snapped(a, 5.0)                                     # A's recognition built again after B ...
ds.begin_part()
assert as_recognised(a, 5.0001) and as_recognised(b, 2.4999)
snapped(a, 5.0)                                     # ... and twice in a row
ds.begin_part()
assert as_recognised(a, 5.0001)

c = Cylinder(np.array([0.0, 1.0, 0.0]), np.array([7.0, 0.0, 1.0]), 1.0)
gone = weakref.ref(c)
snapped(c, 1.25)
del c
gc.collect()
assert gone() is not None, 'an entry should hold its object (so its id stays its own)'
ds.begin_part()
gc.collect()
assert gone() is None, 'an earlier part was kept alive'
print('begin_part: ok')
