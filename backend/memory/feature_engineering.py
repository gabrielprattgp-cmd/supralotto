"""
feature_engineering.py

Small, dependency-light helper functions shared by lotto_analyzer.py and
color_game_analyzer.py. Kept explainable and side-effect free — pure
functions over plain Python lists/dicts.
"""

from __future__ import annotations

import re
from itertools import combinations
from typing import Iterable


def parse_numbers(combination: str) -> list[int]:
    """Extract numbers from a 'Winning Combination' string, e.g. '05-12-23-34-45-56' -> [5,12,23,34,45,56]."""
    return [int(x) for x in re.findall(r"\d+", combination or "")]


_PRIMES_UP_TO_60 = {2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59}


def is_prime(n: int) -> bool:
    return n in _PRIMES_UP_TO_60


def odd_even_ratio(numbers: Iterable[int]) -> str:
    nums = list(numbers)
    odd = sum(1 for n in nums if n % 2 == 1)
    even = len(nums) - odd
    return f"{odd}-{even}"


def low_high_ratio(numbers: Iterable[int], max_number: int) -> str:
    nums = list(numbers)
    midpoint = max_number / 2
    low = sum(1 for n in nums if n <= midpoint)
    high = len(nums) - low
    return f"{low}-{high}"


def combination_sum(numbers: Iterable[int]) -> int:
    return sum(numbers)


def number_spread(numbers: Iterable[int]) -> int:
    nums = list(numbers)
    return max(nums) - min(nums) if nums else 0


def consecutive_count(numbers: Iterable[int]) -> int:
    nums = sorted(numbers)
    count = 0
    for a, b in zip(nums, nums[1:]):
        if b - a == 1:
            count += 1
    return count


def last_digit_distribution(numbers: Iterable[int]) -> dict[str, int]:
    dist: dict[str, int] = {}
    for n in numbers:
        d = str(n % 10)
        dist[d] = dist.get(d, 0) + 1
    return dist


def decade_distribution(numbers: Iterable[int]) -> dict[str, int]:
    dist: dict[str, int] = {}
    for n in numbers:
        d = f"{(n // 10) * 10}s"
        dist[d] = dist.get(d, 0) + 1
    return dist


def prime_count(numbers: Iterable[int]) -> int:
    return sum(1 for n in numbers if is_prime(n))


def multiple_count(numbers: Iterable[int], of: int = 5) -> int:
    return sum(1 for n in numbers if n % of == 0)


def all_pairs(numbers: Iterable[int]) -> list[tuple[int, int]]:
    return list(combinations(sorted(numbers), 2))


def all_triplets(numbers: Iterable[int]) -> list[tuple[int, int, int]]:
    return list(combinations(sorted(numbers), 3))


def rolling_window_slices(items: list, windows: list[int]) -> dict[int, list]:
    """Return {window_size: items[:window_size]} assuming items are newest-first."""
    return {w: items[:w] for w in windows}


def safe_div(a: float, b: float) -> float:
    return a / b if b else 0.0
