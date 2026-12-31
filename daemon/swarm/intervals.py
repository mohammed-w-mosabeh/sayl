"""Sets of byte positions as sorted, disjoint, half-open [start, end) intervals."""

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator


class Intervals:
    def __init__(self, items: Iterable[tuple[int, int]] = ()) -> None:
        self._starts: list[int] = []
        self._ends: list[int] = []
        for start, end in items:
            self.add(start, end)

    def __iter__(self) -> Iterator[tuple[int, int]]:
        return iter(list(zip(self._starts, self._ends, strict=True)))

    def __bool__(self) -> bool:
        return bool(self._starts)

    @property
    def size(self) -> int:
        return sum(self._ends) - sum(self._starts)

    def add(self, start: int, end: int) -> int:
        """Returns how many positions were new."""
        if start >= end:
            return 0
        low = bisect_left(self._ends, start)
        high = bisect_right(self._starts, end)
        old = sum(self._ends[low:high]) - sum(self._starts[low:high])
        if low < high:
            start, end = min(start, self._starts[low]), max(end, self._ends[high - 1])
        self._starts[low:high] = [start]
        self._ends[low:high] = [end]
        return end - start - old

    def remove(self, start: int, end: int) -> None:
        if start >= end:
            return
        low = bisect_right(self._ends, start)
        high = bisect_left(self._starts, end)
        if low >= high:
            return
        left, right = (self._starts[low], start), (end, self._ends[high - 1])
        kept = [(first, last) for first, last in (left, right) if first < last]
        self._starts[low:high] = [first for first, _ in kept]
        self._ends[low:high] = [last for _, last in kept]

    def covers(self, start: int, end: int) -> bool:
        index = bisect_right(self._starts, start) - 1
        return start >= end or (index >= 0 and self._ends[index] >= end)

    def first(self, size: int) -> tuple[int, int] | None:
        """The lowest interval, cut to at most `size`."""
        if not self._starts:
            return None
        return self._starts[0], min(self._ends[0], self._starts[0] + size)
