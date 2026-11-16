"""Address immutable projected rows without caching any authority decision."""

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from threading import RLock
from operator import attrgetter

from .schema_core import FrozenModel


_INDEXES = OrderedDict()
_LOCK = RLock()
_MAX_INDEXES = 64
_MAX_INDEX_ROWS = 250_000
_MAX_RETAINED_ROWS = 1_000_000
_RETAINED_ROWS = 0
_BUILD_AFTER_LOOKUPS = 4
_BLOCK_SIZE = 1024
_REPLAY_INDEXES = ContextVar("projection_replay_indexes", default=None)


class _ChunkedIndex:
    __slots__ = (
        "attribute",
        "sealed_len",
        "sealed_first",
        "sealed_last",
        "sealed_groups",
        "tail_first",
        "tail_last",
        "tail_groups",
    )

    def __init__(
        self,
        attribute: str,
        sealed_len: int,
        sealed_first: dict,
        sealed_last: dict,
        sealed_groups: dict,
        tail_first: dict,
        tail_last: dict,
        tail_groups: dict,
    ) -> None:
        self.attribute = attribute
        self.sealed_len = sealed_len
        self.sealed_first = sealed_first
        self.sealed_last = sealed_last
        self.sealed_groups = sealed_groups
        self.tail_first = tail_first
        self.tail_last = tail_last
        self.tail_groups = tail_groups

    def get_first(self, value):
        row = self.sealed_first.get(value)
        return row if row is not None else self.tail_first.get(value)

    def get_last(self, value):
        row = self.tail_last.get(value)
        return row if row is not None else self.sealed_last.get(value)

    def get_all(self, value) -> tuple:
        head = self.sealed_groups.get(value, ()) if self.sealed_groups is not None else ()
        tail = self.tail_groups.get(value, ()) if self.tail_groups is not None else ()
        if head and tail:
            return head + tail
        return head or tail


def _extract_pairs(rows, attribute: str):
    pairs = []
    path = attribute.split(".")
    valid_types: dict[tuple[type, str], bool] = {}
    if len(path) == 1:
        part = path[0]
        last_type = None
        for row in rows:
            row_type = type(row)
            if row_type is not last_type:
                ok = valid_types.get((row_type, part))
                if ok is None:
                    ok = (
                        isinstance(row, FrozenModel)
                        and row_type.model_config.get("frozen") is True
                        and part in row_type.__pydantic_fields__
                    )
                    valid_types[(row_type, part)] = ok
                if not ok:
                    return False
                last_type = row_type
            key = getattr(row, part)
            if not isinstance(key, (str, int, type(None))):
                return False
            pairs.append((key, row))
        return pairs
    for row in rows:
        key = row
        for part in path:
            row_type = type(key)
            ok = valid_types.get((row_type, part))
            if ok is None:
                ok = (
                    isinstance(key, FrozenModel)
                    and row_type.model_config.get("frozen") is True
                    and part in row_type.model_fields
                )
                valid_types[(row_type, part)] = ok
            if not ok:
                return False
            key = getattr(key, part)
        if not isinstance(key, (str, int, type(None))):
            return False
        pairs.append((key, row))
    return pairs


def _group_map_from_pairs(pairs) -> dict:
    groups: dict = {}
    for key, row in pairs:
        existing = groups.get(key)
        if existing is None:
            groups[key] = (row,)
        elif type(existing) is list:
            existing.append(row)
        else:
            groups[key] = [existing[0], row]
    for key, val in groups.items():
        if type(val) is list:
            groups[key] = tuple(val)
    return groups


def _maps_from_pairs(pairs, *, include_groups: bool = False) -> tuple[dict, dict, dict | None]:
    first: dict = {}
    last: dict = {}
    if not include_groups:
        for key, row in pairs:
            first.setdefault(key, row)
            last[key] = row
        return first, last, None
    groups: dict = {}
    for key, row in pairs:
        first.setdefault(key, row)
        last[key] = row
        existing = groups.get(key)
        if existing is None:
            groups[key] = (row,)
        elif type(existing) is list:
            existing.append(row)
        else:
            groups[key] = [existing[0], row]
    for key, val in groups.items():
        if type(val) is list:
            groups[key] = tuple(val)
    return first, last, groups


def _build_or_extend_chunked(
    rows: tuple, attribute: str, *, force_full: bool, need_groups: bool = False
):
    sealed_len = (len(rows) // _BLOCK_SIZE) * _BLOCK_SIZE
    for cand_rows, cand_idx, _ in reversed(_INDEXES.values()):
        if not isinstance(cand_idx, _ChunkedIndex) or cand_idx.attribute != attribute:
            continue
        if cand_idx.sealed_len == sealed_len and cand_rows[:sealed_len] == rows[:sealed_len]:
            sg = cand_idx.sealed_groups
            if need_groups and sg is None:
                sealed_pairs = _extract_pairs(rows[:sealed_len], attribute)
                if sealed_pairs is False:
                    return False
                sg = _group_map_from_pairs(sealed_pairs)
            tail_pairs = _extract_pairs(rows[sealed_len:], attribute)
            if tail_pairs is False:
                return False
            tf, tl, tg = _maps_from_pairs(tail_pairs, include_groups=need_groups)
            return _ChunkedIndex(
                attribute,
                sealed_len,
                cand_idx.sealed_first,
                cand_idx.sealed_last,
                sg,
                tf,
                tl,
                tg,
            )
        if (
            0 < cand_idx.sealed_len < sealed_len
            and sealed_len - cand_idx.sealed_len <= _BLOCK_SIZE * 4
            and cand_rows[: cand_idx.sealed_len] == rows[: cand_idx.sealed_len]
        ):
            ext_pairs = _extract_pairs(rows[cand_idx.sealed_len : sealed_len], attribute)
            tail_pairs = _extract_pairs(rows[sealed_len:], attribute)
            if ext_pairs is False or tail_pairs is False:
                return False
            ef, el, eg = _maps_from_pairs(ext_pairs, include_groups=need_groups)
            sf = dict(cand_idx.sealed_first)
            for k, v in ef.items():
                sf.setdefault(k, v)
            sl = dict(cand_idx.sealed_last)
            sl.update(el)
            sg = None
            if need_groups:
                if cand_idx.sealed_groups is None:
                    sealed_pairs = _extract_pairs(rows[: cand_idx.sealed_len], attribute)
                    if sealed_pairs is False:
                        return False
                    sg = _group_map_from_pairs(sealed_pairs)
                else:
                    sg = dict(cand_idx.sealed_groups)
                if eg is not None:
                    for k, v in eg.items():
                        prev = sg.get(k)
                        sg[k] = prev + v if prev is not None else v
            tf, tl, tg = _maps_from_pairs(tail_pairs, include_groups=need_groups)
            return _ChunkedIndex(attribute, sealed_len, sf, sl, sg, tf, tl, tg)
    if not force_full:
        return None
    sealed_pairs = _extract_pairs(rows[:sealed_len], attribute)
    if sealed_pairs is False:
        return False
    tail_pairs = _extract_pairs(rows[sealed_len:], attribute)
    if tail_pairs is False:
        return False
    sf, sl, sg = _maps_from_pairs(sealed_pairs, include_groups=need_groups)
    tf, tl, tg = _maps_from_pairs(tail_pairs, include_groups=need_groups)
    return _ChunkedIndex(attribute, sealed_len, sf, sl, sg, tf, tl, tg)


def _acquire_chunked_index(
    rows: tuple,
    attribute: str,
    *,
    build_immediately: bool = False,
    need_groups: bool = False,
):
    global _RETAINED_ROWS
    cache_key = (id(rows), attribute, "chunked")
    with _LOCK:
        cached = _INDEXES.get(cache_key)
        if cached is not None and cached[0] is rows:
            _INDEXES.move_to_end(cache_key)
            index = cached[1]
            uses = cached[2] + 1
        else:
            index, uses = None, 1
        if index is None or (
            need_groups
            and isinstance(index, _ChunkedIndex)
            and (index.sealed_groups is None or index.tail_groups is None)
        ):
            index = _build_or_extend_chunked(
                rows,
                attribute,
                force_full=build_immediately or uses >= _BUILD_AFTER_LOOKUPS,
                need_groups=need_groups,
            )
        if cached is None or cached[0] is not rows:
            _RETAINED_ROWS += len(rows) - (len(cached[0]) if cached is not None else 0)
        _INDEXES[cache_key] = (rows, index, uses)
        while len(_INDEXES) > _MAX_INDEXES or _RETAINED_ROWS > _MAX_RETAINED_ROWS:
            _, evicted = _INDEXES.popitem(last=False)
            _RETAINED_ROWS -= len(evicted[0])
    return index


@contextmanager
def replay_lookup_indexes():
    """Temporary indexes for tuples constructed by this one replay only."""
    token = _REPLAY_INDEXES.set({})
    try:
        yield
    finally:
        _REPLAY_INDEXES.reset(token)


def _group_lists_from_pairs(pairs) -> dict:
    groups: dict = {}
    for key, row in pairs:
        bucket = groups.get(key)
        if bucket is None:
            groups[key] = [row]
        else:
            bucket.append(row)
    return groups


def _scoped_index(indexes, key, rows):
    entry = indexes.get(key)
    if entry is None:
        return None
    position = True if entry[0] is rows else False if entry[3] is rows else None
    if position is None:
        return None
    if position != entry[5]:
        delta = entry[4]
        groups = entry[6]
        if delta is not None:
            value, row, first, last = delta
            if position:
                entry[1].setdefault(value, row)
                entry[2][value] = row
                if isinstance(groups, dict):
                    bucket = groups.get(value)
                    if bucket is None:
                        groups[value] = [row]
                    else:
                        bucket.append(row)
            else:
                for index, previous in ((entry[1], first), (entry[2], last)):
                    if previous is None:
                        index.pop(value, None)
                    else:
                        index[value] = previous
                if isinstance(groups, dict):
                    bucket = groups.get(value)
                    if bucket:
                        bucket.pop()
                    if not bucket:
                        groups.pop(value, None)
        entry = (*entry[:5], position, groups)
        indexes[key] = entry
    return entry


def append_indexed(rows, item, attribute: str | tuple[str, ...]):
    """Construct the exact append, retaining first-match addresses in replay.

    No prefix is guessed from length/cursor. This function creates the new tuple
    itself; only that exact tuple may read its index. Old/changed snapshots use
    their own lookup path. The scope releases all auxiliary memory on exit.
    """
    appended = (*rows, item)
    indexes = _REPLAY_INDEXES.get()
    if indexes is not None and type(rows) is tuple:
        attrs = (attribute,) if isinstance(attribute, str) else attribute
        for attr in attrs:
            key = (type(item), attr)
            # Legacy Acceptance validation trial-reduces and discards an append.
            # Retain exactly one reversible delta, never a chain of old snapshots.
            prior = _scoped_index(indexes, key, rows)
            index = prior[1] if prior is not None else _build_index(rows, attr)
            last = prior[2] if prior is not None else _build_index(tuple(reversed(rows)), attr)
            groups = prior[6] if prior is not None else None
            tail = _build_index((item,), attr)
            delta = None
            if index is not False and last is not False and tail is not False:
                for value, row in tail.items():
                    delta = (value, row, index.get(value), last.get(value))
                    index.setdefault(value, row)
                    last[value] = row
                    if isinstance(groups, dict):
                        bucket = groups.get(value)
                        if bucket is None:
                            groups[value] = [row]
                        else:
                            bucket.append(row)
            else:
                index = last = False
                groups = False
            indexes[key] = (appended, index, last, rows, delta, True, groups)
    return appended


def lookup_last(rows, attribute, value, *, predicate=None, build_immediately: bool = False):
    """Preserve last-row semantics of existing authority dictionaries."""
    global _RETAINED_ROWS
    get_key = attrgetter(attribute)
    if predicate is not None:
        if type(rows) is tuple and _BLOCK_SIZE <= len(rows) <= _MAX_INDEX_ROWS:
            return next(
                (
                    row
                    for row in reversed(lookup_all(rows, attribute, value))
                    if predicate(row)
                ),
                None,
            )
        return next(
            (row for row in reversed(rows) if get_key(row) == value and predicate(row)),
            None,
        )
    def scan():
        return next((row for row in reversed(rows) if get_key(row) == value), None)

    replay = _REPLAY_INDEXES.get()
    scoped = _scoped_index(replay, (type(rows[0]), attribute), rows) if replay is not None and type(rows) is tuple and rows else None
    if scoped is not None and scoped[2] is not False:
        try:
            return scoped[2].get(value)
        except TypeError:
            return scan()
    if type(rows) is not tuple or not 8 <= len(rows) <= _MAX_INDEX_ROWS:
        return scan()
    if len(rows) >= _BLOCK_SIZE:
        chunked = _acquire_chunked_index(rows, attribute, build_immediately=build_immediately)
        if chunked is None or chunked is False:
            return scan()
        try:
            return chunked.get_last(value)
        except TypeError:
            return scan()
    cache_key = (id(rows), attribute, "last")
    with _LOCK:
        cached = _INDEXES.get(cache_key)
        if cached is not None and cached[0] is rows:
            _INDEXES.move_to_end(cache_key)
            index = cached[1]
            uses = cached[2] + 1
        else:
            index, uses = None, 1
        if index is None and uses >= _BUILD_AFTER_LOOKUPS:
            index = _build_index(tuple(reversed(rows)), attribute)
        if cached is None or cached[0] is not rows:
            _RETAINED_ROWS += len(rows) - (len(cached[0]) if cached is not None else 0)
        _INDEXES[cache_key] = (rows, index, uses)
        while len(_INDEXES) > _MAX_INDEXES or _RETAINED_ROWS > _MAX_RETAINED_ROWS:
            _, evicted = _INDEXES.popitem(last=False)
            _RETAINED_ROWS -= len(evicted[0])
    if index is None or index is False:
        return scan()
    try:
        return index.get(value)
    except TypeError:
        return scan()


def _build_index(rows, attribute):
    index = {}
    path = attribute.split(".")
    valid_types: dict[tuple[type, str], bool] = {}
    if len(path) == 1:
        part = path[0]
        last_type = None
        for row in rows:
            row_type = type(row)
            if row_type is not last_type:
                ok = valid_types.get((row_type, part))
                if ok is None:
                    ok = (
                        isinstance(row, FrozenModel)
                        and row_type.model_config.get("frozen") is True
                        and part in row_type.__pydantic_fields__
                    )
                    valid_types[(row_type, part)] = ok
                if not ok:
                    return False
                last_type = row_type
            key = getattr(row, part)
            if not isinstance(key, (str, int, type(None))):
                return False
            index.setdefault(key, row)
        return index
    for row in rows:
        key = row
        for part in path:
            row_type = type(key)
            ok = valid_types.get((row_type, part))
            if ok is None:
                ok = (
                    isinstance(key, FrozenModel)
                    and row_type.model_config.get("frozen") is True
                    and part in row_type.model_fields
                )
                valid_types[(row_type, part)] = ok
            if not ok:
                return False
            key = getattr(key, part)
        if not isinstance(key, (str, int, type(None))):
            return False
        index.setdefault(key, row)
    return index


def lookup_first(rows, attribute: str, value, *, predicate=None, build_immediately: bool = False):
    """Equivalent to the first matching row in this exact current collection.

    Strongly retaining the tuple prevents object-id reuse. Different snapshots
    or collections never share an index, even if their cursors are equal.
    Mutable collections/rows and non-scalar keys use the ordinary scan. The
    caller must still verify the returned row's current provenance and access.
    """
    global _RETAINED_ROWS
    get_key = attrgetter(attribute)
    def scan():
        return next((row for row in rows if get_key(row) == value
                     and (predicate is None or predicate(row))), None)

    replay = _REPLAY_INDEXES.get()
    scoped = _scoped_index(replay, (type(rows[0]), attribute), rows) if replay is not None and type(rows) is tuple and rows else None
    if scoped is not None and scoped[1] is not False:
        try:
            row = scoped[1].get(value)
        except TypeError:
            return scan()
        return row if row is None or predicate is None or predicate(row) else scan()

    if type(rows) is not tuple or not 8 <= len(rows) <= _MAX_INDEX_ROWS:
        return scan()
    if len(rows) >= _BLOCK_SIZE:
        chunked = _acquire_chunked_index(rows, attribute, build_immediately=build_immediately)
        if chunked is None or chunked is False:
            return scan()
        try:
            row = chunked.get_first(value)
        except TypeError:
            return scan()
        if row is None or predicate is None or predicate(row):
            return row
        return scan()
    cache_key = (id(rows), attribute)
    with _LOCK:
        cached = _INDEXES.get(cache_key)
        if cached is not None and cached[0] is rows:
            _INDEXES.move_to_end(cache_key)
            index = cached[1]
            uses = cached[2] + 1
        else:
            index, uses = None, 1
        # Single-use commit projections should not pay for a whole-history
        # index. Build only when this same collection is repeatedly addressed.
        if index is None and uses >= _BUILD_AFTER_LOOKUPS:
            index = _build_index(rows, attribute)
        if cached is None or cached[0] is not rows:
            _RETAINED_ROWS += len(rows) - (len(cached[0]) if cached is not None else 0)
        _INDEXES[cache_key] = (rows, index, uses)
        while len(_INDEXES) > _MAX_INDEXES or _RETAINED_ROWS > _MAX_RETAINED_ROWS:
            _, evicted = _INDEXES.popitem(last=False)
            _RETAINED_ROWS -= len(evicted[0])
    # Never hold the cache mutex while executing a caller's predicate or a
    # mutable-row fallback scan. Index dictionaries are immutable after build.
    if index is None or index is False:
        return scan()
    try:
        row = index.get(value)
    except TypeError:
        return scan()
    if row is None or predicate is None or predicate(row):
        return row
    # A further current-state predicate is never cached. Preserve the old
    # first-match semantics even for a collection with duplicate addresses.
    return scan()


def lookup_all(rows, attribute: str, value) -> tuple:
    """Return all matching rows in exact collection order without authority caching."""
    get_key = attrgetter(attribute)

    def scan() -> tuple:
        return tuple(row for row in rows if get_key(row) == value)

    replay = _REPLAY_INDEXES.get()
    if replay is not None and type(rows) is tuple and rows:
        key = (type(rows[0]), attribute)
        scoped = _scoped_index(replay, key, rows)
        if scoped is not None and scoped[6] is not False:
            groups = scoped[6]
            if groups is None and len(rows) >= 8:
                pairs = _extract_pairs(rows, attribute)
                groups = False if pairs is False else _group_lists_from_pairs(pairs)
                replay[key] = (*scoped[:6], groups)
            if isinstance(groups, dict):
                try:
                    return tuple(groups.get(value, ()))
                except TypeError:
                    return scan()

    if type(rows) is not tuple or not _BLOCK_SIZE <= len(rows) <= _MAX_INDEX_ROWS:
        return scan()
    chunked = _acquire_chunked_index(
        rows, attribute, build_immediately=True, need_groups=True
    )
    if chunked is None or chunked is False:
        return scan()
    try:
        return chunked.get_all(value)
    except TypeError:
        return scan()
