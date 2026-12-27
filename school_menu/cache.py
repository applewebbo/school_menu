"""
Cache utility functions for consistent cache key generation and management.

This module provides utilities for caching meal data, school menus, and other
frequently accessed data. It supports cache invalidation using pattern matching
with django-redis.

Cache Key Patterns:
- Meals: meal:{school_id}:{week}:{day}:{season}:{meal_type}
- Types Menu: types_menu:{school_id}
- School Menu Page: school_page:{school_slug}

Default TTL: 24 hours (86400 seconds)
"""

import logging
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from django.core.cache import cache

from school_menu.constants import CACHE_TTL_24_HOURS

logger = logging.getLogger(__name__)


def get_meal_cache_key(
    school_id: int,
    week: int,
    day: int,
    season: str,
    meal_type: str,
) -> str:
    """
    Generate a consistent cache key for meal data.

    Args:
        school_id: The school's database ID
        week: Week number (1-4)
        day: Day of week (1=Monday, 5=Friday)
        season: Season identifier (e.g., 'INVERNALE', 'PRIMAVERILE')
        meal_type: Meal type (e.g., 'STANDARD', 'NO_GLUTINE')

    Returns:
        Cache key string in format: meal:{school_id}:{week}:{day}:{season}:{meal_type}

    Example:
        >>> get_meal_cache_key(1, 2, 3, 'INVERNALE', 'STANDARD')
        'meal:1:2:3:INVERNALE:STANDARD'
    """
    return f"meal:{school_id}:{week}:{day}:{season}:{meal_type}"


def get_types_menu_cache_key(school_id: int) -> str:
    """
    Generate a cache key for school meal types menu.

    Args:
        school_id: The school's database ID

    Returns:
        Cache key string in format: types_menu:{school_id}

    Example:
        >>> get_types_menu_cache_key(1)
        'types_menu:1'
    """
    return f"types_menu:{school_id}"


def get_school_menu_cache_key(school_slug: str) -> str:
    """
    Generate a cache key for school menu page.

    Args:
        school_slug: The school's slug identifier

    Returns:
        Cache key string in format: school_page:{school_slug}

    Example:
        >>> get_school_menu_cache_key('my-school-city')
        'school_page:my-school-city'
    """
    return f"school_page:{school_slug}"


def invalidate_school_meals(school_id: int) -> int:
    """
    Clear all cached meals for a specific school using pattern matching.

    This function uses django-redis's delete_pattern() to remove all meal
    caches for a school. This is useful when meal data is updated.

    Args:
        school_id: The school's database ID

    Returns:
        Number of cache keys deleted

    Example:
        >>> invalidate_school_meals(1)
        12  # Deleted 12 cache keys
    """
    pattern = f"*meal:{school_id}:*"

    # Check if cache backend supports delete_pattern (Redis backend)
    if hasattr(cache, "delete_pattern"):
        return cache.delete_pattern(pattern)

    # Fallback for non-redis backends (e.g., database cache, dummy cache)
    # In these cases, we can't use pattern matching, so just return 0
    return 0


def invalidate_school_page(school_slug: str) -> None:
    """
    Clear cached school menu page.

    Args:
        school_slug: The school's slug identifier

    Example:
        >>> invalidate_school_page('my-school-city')
    """
    cache_key = get_school_menu_cache_key(school_slug)
    cache.delete(cache_key)


def invalidate_types_menu(school_id: int) -> None:
    """
    Clear cached meal types menu for a school.

    Args:
        school_id: The school's database ID

    Example:
        >>> invalidate_types_menu(1)
    """
    cache_key = get_types_menu_cache_key(school_id)
    cache.delete(cache_key)


def get_cached_or_query(
    key: str,
    query_func: Callable[[], Any],
    timeout: int = CACHE_TTL_24_HOURS,
) -> Any:
    """
    Generic cache-or-query helper function.

    This function checks if data exists in cache. If it does, return cached data.
    If not, execute the query function, cache the result, and return it.

    Args:
        key: Cache key to use
        query_func: Callable that returns the data to cache (executed only on cache miss)
        timeout: Cache timeout in seconds (default: 86400 = 24 hours)

    Returns:
        Cached data or result of query_func

    Example:
        >>> def get_expensive_data():
        ...     return expensive_database_query()
        >>> data = get_cached_or_query('my_key', get_expensive_data, timeout=3600)
    """
    cached_data = cache.get(key)

    if cached_data is not None:
        logger.debug(f"Cache HIT: key={key}, ttl={timeout}s")
        return cached_data

    # Cache miss - execute query function
    logger.debug(f"Cache MISS: key={key}, ttl={timeout}s")
    data = query_func()

    # Cache the result
    cache.set(key, data, timeout)
    logger.debug(f"Cache SET: key={key}, ttl={timeout}s")

    return data


def invalidate_meal_cache(school_id: int) -> int:
    """
    Clear all meal-related caches for a specific school.

    This includes:
    - Individual meal caches (meal:*)
    - Weekly meal caches (meals:*)
    - Annual meal caches (annual_meals:*)
    - Types menu caches (types_menu:*)
    - JSON API cache (json_api:*)

    Args:
        school_id: The school's database ID

    Returns:
        Total number of cache keys deleted

    Example:
        >>> invalidate_meal_cache(1)
        45  # Deleted 45 cache keys
    """
    total_deleted = 0

    # Patterns to delete
    patterns = [
        f"*meal:{school_id}:*",  # Individual meals
        f"*meals:{school_id}:*",  # Weekly meals
        f"*annual_meals:{school_id}:*",  # Annual meals
        f"*special_meal:{school_id}:*",  # Special per-day override meals
        f"*school_closure:{school_id}:*",  # School closures (boolean)
        f"*school_closure_info:{school_id}:*",  # School closure details (#341)
        f"*types_menu:{school_id}*",  # Types menus
        "*json_api*",  # JSON API cache (all schools, as cache_page uses complex keys)
    ]

    # Check if cache backend supports delete_pattern (Redis backend)
    if hasattr(cache, "delete_pattern"):
        for pattern in patterns:
            total_deleted += cache.delete_pattern(pattern)
    # Fallback for non-redis backends (e.g., database cache, dummy cache)
    # In these cases, we can't use pattern matching, so just return 0

    return total_deleted


def invalidate_closure_dates(
    school_id: int, start_date: date, end_date: date | None = None
) -> None:
    """Clear closure cache keys for the given date range."""
    last_date = end_date or start_date
    keys = []
    current = start_date
    while current <= last_date:
        day_iso = current.isoformat()
        keys.append(f"school_closure:{school_id}:{day_iso}")
        keys.append(f"school_closure_info:{school_id}:{day_iso}")
        current += timedelta(days=1)
    if keys:  # pragma: no branch
        cache.delete_many(keys)


def invalidate_special_meal_date(school_id: int, meal_date: date) -> None:
    """Clear special-meal cache keys for the given date across all meal types."""
    cache.delete_many(
        [
            f"special_meal:{school_id}:{meal_date.isoformat()}:{meal_type}"
            for meal_type in ("S", "G", "L", "V", "P")
        ]
    )


def invalidate_school_cache(school_id: int, school_slug: str | None = None) -> int:
    """
    Clear ALL caches for a specific school.

    This is used when school settings change (menu_type, season_choice,
    week_bias, alternative menu flags) which affect display even without
    modifying meals.

    Clears:
    - All meal-related caches (via invalidate_meal_cache)
    - School page cache
    - School list cache (public pages)

    Args:
        school_id: The school's database ID
        school_slug: The school's slug identifier (optional, will skip page cache if not provided)

    Returns:
        Total number of cache keys deleted

    Example:
        >>> invalidate_school_cache(1, 'my-school-city')
        48  # Deleted 48 cache keys
    """
    # Clear all meal caches
    total_deleted = invalidate_meal_cache(school_id)

    # Clear school page cache if slug provided
    if school_slug:
        invalidate_school_page(school_slug)
        total_deleted += 1

    # Clear public school list cache
    invalidate_school_list_cache()
    total_deleted += 1

    return total_deleted


def invalidate_site_settings_cache() -> None:
    """
    Clear the cached SiteSettings singleton (#327).

    Called from SiteSettings.save() so an admin edit is reflected on the very next
    request, without waiting for the cache TTL to expire.
    """
    cache.delete("site_settings")


def invalidate_school_list_cache() -> int:
    """
    Clear cached public school list and search results.

    This should be called when school settings change that affect
    the public school list display (is_published, name, city, etc.)

    Clears:
    - School list page cache (school_list:*)
    - Schools JSON API cache (schools_json:*)
    - Search results cache (search:*)

    Returns:
        Total number of cache keys deleted

    Example:
        >>> invalidate_school_list_cache()
        3  # Deleted 3 cache keys
    """
    total_deleted = 0

    # Patterns to delete
    patterns = [
        "*school_list*",  # School list page
        "*schools_json*",  # Schools JSON API
        "*search*",  # Search results
    ]

    # Check if cache backend supports delete_pattern (Redis backend)
    if hasattr(cache, "delete_pattern"):
        for pattern in patterns:
            total_deleted += cache.delete_pattern(pattern)
    else:
        # Fallback for non-redis backends
        # Try to delete common keys
        cache.delete("school_list_public")
        total_deleted = 1

    return total_deleted
