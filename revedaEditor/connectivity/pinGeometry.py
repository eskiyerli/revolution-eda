# This software is proprietary and confidential.
# Unauthorized copying, modification, distribution, or use of this software,
# via any medium, is strictly prohibited.
#
# (C) 2026 Revolution Semiconductor

"""Symbol-pin record geometry — Qt-free.

A ``type:"pin"`` record in a symbol ``.json`` stores ``st`` (the pin's
connection point in item-local coords), ``loc`` (item position), ``ang``
(rotation, Qt degrees) and ``fl`` (mirror tuple).  The live editor builds
``symbolPin(start=st)`` then applies ``setPos(loc)``, ``angle = ang`` and
``flipTuple = fl`` — i.e. the local point maps as
``loc + fl * (R(ang) * st)``: ``QTransform.scale`` post-multiplies the
rotation, so the flip applies to the rotated point (verified against a
live ``symbolPin`` over the full ang/fl grid).  Record-path consumers
(symbol pin locators, netlist manifests) must apply the SAME transform or
pins land on the wrong nets (e.g. a vertically flipped pin's D and S
collapsing onto one wire)."""

from __future__ import annotations

import math


def pin_point(st, loc, ang=0, fl=(1, 1)):
    """Connection point of a pin record in symbol coordinates.

    ``st``, ``loc``, ``ang``, ``fl`` are the record fields; missing/None
    means the identity.  Returns ``(x, y)`` floats — identical to the
    point the live editor computes for the pin's ``start``."""

    st = st or (0, 0)
    loc = loc or (0, 0)
    fl = fl or (1, 1)
    x, y = float(st[0]), float(st[1])
    if ang:
        rad = math.radians(float(ang))
        c, s = math.cos(rad), math.sin(rad)
        x, y = x * c - y * s, x * s + y * c
    return (loc[0] + fl[0] * x, loc[1] + fl[1] * y)
