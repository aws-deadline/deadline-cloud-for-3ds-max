# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Find every file of a cache sequence from the one file that 3ds Max reports.

Simulation caches such as tyCache and OpenVDB are stored as one file per frame, and a cache
object in the scene holds a single filename. 3ds Max's Asset Tracking System (which the
submitter's ``get_referenced_files`` reads) reports that single file: the frame shown in the
viewport when the submitter opens. Attaching only that file means a worker finds the cache for
that frame and nothing for the rest of the job.

``expand_file_sequences`` takes the reported paths and adds, for each one that belongs to a cache
sequence, the other frames of the sequence found next to it on disk.

A path belongs to a sequence when:

* its extension is in ``SEQUENCE_CACHE_EXTENSIONS``, and
* its name ends with a frame number that follows a ``.``, ``_`` or ``-`` separator
  (``smoke_0012.vdb``, ``smoke.12.vdb``, ``tyCache_00000.tyc``), or ends with a ``#`` run that a
  plugin reports in place of the frame number (``smoke_####.vdb``).

The separator rule keeps a versioned single file such as ``explosion_v2.vdb`` from pulling in
``explosion_v1.vdb``. Frame numbers may be padded or not, and negative frames are found
(``smoke_-001.vdb``). Each other frame must use the same prefix and extension. For tyCache, the
mesh and material files written next to the frames (``<name>__tyMesh.tyc``) are added too: without
the mesh file a tyCache can't be loaded.

This module is pure Python so it runs unchanged in 3ds Max and in unit tests. 3ds Max runs on
Windows only, so names are compared without regard to case, as Windows compares them.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Dict, Iterable, List, Optional, Pattern, Set, Tuple

_logger = logging.getLogger(__name__)

# Cache formats that store one file per frame:
#   .tyc  tyFlow tyCache          .prt  PRT particles (tyFlow, Krakatoa)
#   .vdb  OpenVDB volumes         .aur  Chaos Phoenix simulation caches
#   .fxd  FumeFX simulation caches
SEQUENCE_CACHE_EXTENSIONS = frozenset({".tyc", ".prt", ".vdb", ".aur", ".fxd"})

_TYCACHE_EXTENSION = ".tyc"

# <prefix><frame><ext>, where the frame is a digit run (or a run of '#') at the end of the name and
# the prefix is empty or ends with a separator. A negative frame keeps its '-' in the prefix
# ("smoke_-001" is prefix "smoke_-", frame "001"), so the separator check sees the '-'.
_SEQUENCE_MEMBER = re.compile(r"^(?P<prefix>(?:.*[._-])?)(?P<frame>\d+|#+)(?P<ext>\.[^.]+)$")


def _sequence_pattern(filename: str) -> Optional[Tuple[Pattern[str], Optional[Pattern[str]]]]:
    """
    Return (frame pattern, tyCache sidecar pattern) for a sequence filename, or None if the
    filename isn't a frame of a cache sequence.
    """
    _, ext = os.path.splitext(filename)
    if ext.lower() not in SEQUENCE_CACHE_EXTENSIONS:
        return None
    match = _SEQUENCE_MEMBER.match(filename)
    if match is None:
        return None

    prefix = match.group("prefix")
    # "smoke_-001" was split as prefix "smoke_-"; drop that '-' so frame -1 and frame 1 (and
    # every other frame) match the same "smoke_" prefix.
    if prefix.endswith("-") and prefix[:-1][-1:] in ("_", "."):
        prefix = prefix[:-1]
    escaped_prefix = re.escape(prefix)
    escaped_ext = re.escape(match.group("ext"))
    frames = re.compile(rf"^{escaped_prefix}-?\d+{escaped_ext}$", re.IGNORECASE)

    sidecars = None
    if ext.lower() == _TYCACHE_EXTENSION:
        # tyCache writes its mesh file as "<filename base>_tyMesh.tyc" next to the frames, where the
        # base usually ends in "_" ("tyCache_" -> "tyCache__tyMesh.tyc"). Match one or more
        # underscores so both spellings are found, plus any other "_ty<Name>" sidecar.
        base = re.escape(prefix.rstrip("._-"))
        if base:
            sidecars = re.compile(rf"^{base}_+ty[A-Za-z]+{escaped_ext}$", re.IGNORECASE)
    return frames, sidecars


def expand_file_sequences(paths: Iterable[str]) -> Set[str]:
    """
    Return ``paths`` plus every other frame of the cache sequences they belong to.

    Paths that aren't part of a cache sequence are returned unchanged. A path is never removed,
    even one that doesn't exist, so the result is always a superset of the input. Paths must be
    absolute, since sequence members are found by listing the directory of each path. Added paths
    are joined to that directory with ``os.path.join``.

    :param paths: absolute file paths, for example the auto-detected job attachments
    :returns: the input paths and the sequence members found on disk
    """
    result: Set[str] = set(paths)
    listings: Dict[str, Optional[List[str]]] = {}
    # A sequence is scanned once, however many of its frames are in ``paths``: the first frame's
    # scan finds all the others. The frame pattern doesn't depend on the frame number.
    scanned: Set[Tuple[str, str]] = set()
    added = 0

    for path in sorted(result):
        directory, filename = os.path.split(path)
        patterns = _sequence_pattern(filename)
        if patterns is None or not directory:
            continue
        frames, sidecars = patterns
        if (directory, frames.pattern) in scanned:
            continue
        scanned.add((directory, frames.pattern))

        if directory not in listings:
            try:
                listings[directory] = os.listdir(directory)
            except OSError as e:
                _logger.debug(f"Could not list {directory} to find cache sequence files: {e}")
                listings[directory] = None
        entries = listings[directory]
        if not entries:
            continue

        for entry in entries:
            if entry == filename:
                continue
            if frames.match(entry) or (sidecars is not None and sidecars.match(entry)):
                member = os.path.join(directory, entry)
                if member not in result and os.path.isfile(member):
                    result.add(member)
                    added += 1

    if added:
        _logger.info(f"Added {added} cache sequence file(s) to the job attachments")
    return result
