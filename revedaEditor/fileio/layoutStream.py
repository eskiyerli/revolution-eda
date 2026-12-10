# SPDX-License-Identifier: MPL-2.0
#
# Revolution EDA
# Copyright (c) 2024-2026 Revolution Semiconductor

"""Read and write layout stream files in either format, GDS or OASIS.

Every place that takes a layout file should go through here so both formats
work wherever one does. The format is told from the file's first bytes when
it exists, so a wrongly named file still reads, and from its name when
writing.
"""

from __future__ import annotations

from pathlib import Path

import gdstk

OASIS_SUFFIXES = (".oas", ".oasis")
GDS_SUFFIXES = (".gds", ".gds2", ".gdsii")
LAYOUT_SUFFIXES = GDS_SUFFIXES + OASIS_SUFFIXES
FILE_FILTER = (
    "Layout files (*.gds *.gds2 *.gdsii *.oas *.oasis);;"
    "GDS files (*.gds *.gds2 *.gdsii);;"
    "OASIS files (*.oas *.oasis)"
)
IMPORT_DIALOG_TITLE = "Select layout file."

_OASIS_MAGIC = b"%SEMI-OASIS\r\n"
# A GDS stream opens with a six-byte HEADER record: length 6, record type 0x00,
# data type 0x02.
_GDS_MAGIC = bytes([0x00, 0x06, 0x00, 0x02])


def isOasis(path) -> bool:
    """Whether ``path`` is an OASIS file: by its content, else by its name."""
    path = Path(path)
    try:
        with open(path, "rb") as handle:
            head = handle.read(len(_OASIS_MAGIC))
        if head == _OASIS_MAGIC:
            return True
        if head[: len(_GDS_MAGIC)] == _GDS_MAGIC:
            return False
    except OSError:
        pass
    return path.suffix.lower() in OASIS_SUFFIXES


def formatName(path) -> str:
    return "OASIS" if isOasis(path) else "GDS"


def readLayout(path, **options) -> gdstk.Library:
    """The file as a gdstk library, whichever of the two formats it is in."""
    if isOasis(path):
        return gdstk.read_oas(str(path), **options)
    return gdstk.read_gds(str(path), **options)


def writeLayout(library: gdstk.Library, path) -> None:
    """Write ``library`` in the format the file's name asks for (GDS unless
    the name ends in .oas or .oasis)."""
    if Path(path).suffix.lower() in OASIS_SUFFIXES:
        library.write_oas(str(path))
    else:
        library.write_gds(str(path))
