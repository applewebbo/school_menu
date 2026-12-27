import logging

from django.utils import timezone

from school_menu.models import School
from school_menu.utils import (
    calculate_week,
    get_closure_info,
    get_current_date,
    get_meals,
    get_meals_for_annual_menu,
    get_season,
    get_special_meal,
    get_target_date,
)

logger = logging.getLogger(__name__)


def build_closure_notification_payload(school, is_previous_day=False, end_date=None):
    """Payload for a closure day or start of a closure period (#333, #341)."""
    if is_previous_day:
        head = f"Scuola chiusa domani {school.name}"
        body = (
            f"La scuola sarà chiusa fino al {end_date:%d/%m/%Y}."
            if end_date is not None
            else "La scuola sarà chiusa domani."
        )
    else:
        head = f"Scuola chiusa oggi {school.name}"
        body = (
            f"La scuola è chiusa fino al {end_date:%d/%m/%Y}."
            if end_date is not None
            else "La scuola è chiusa oggi."
        )
    return {"head": head, "body": body}


def build_menu_notification_payload(school, is_previous_day=False, meal_type="S"):
    """
    Builds the payload (head and body) for the daily menu notification for a given school.

    Args:
        school: School instance
        is_previous_day: If True, builds payload for tomorrow's menu
        meal_type: Meal type code to filter by (default 'S' for Standard)

    Note: meals_for_today is a list (not QuerySet) after caching implementation.
    """
    now = timezone.now()
    logger.info(
        f"[Notification Debug] Building menu for school '{school.name}' (ID={school.id}), "
        f"is_previous_day={is_previous_day}, meal_type={meal_type}, "
        f"current_time={now.isoformat()}, timezone={now.tzname()}"
    )

    # A closure overrides everything, regardless of menu_type/annual_menu (#333).
    if school.has_closures:
        is_closed, _, end_date = get_closure_info(
            school, get_target_date(next_day=is_previous_day)
        )
        if is_closed:
            return build_closure_notification_payload(
                school, is_previous_day, end_date=end_date
            )

    if school.annual_menu:
        logger.info(
            f"[Notification Debug] Using annual menu for school '{school.name}'"
        )
        _, meals_for_today = get_meals_for_annual_menu(school, next_day=is_previous_day)
    else:
        current_week, day = get_current_date(next_day=is_previous_day)
        season = get_season(school)
        week = calculate_week(current_week, school.week_bias)

        logger.info(
            f"[Notification Debug] School '{school.name}': ISO_week={current_week}, "
            f"weekday={day}, season={season}, bias={school.week_bias}, "
            f"calculated_menu_week={week} (formula: ({current_week}+{school.week_bias})%4)"
        )

        _, meals_for_today = get_meals(school, season, week, day)

    special_meal = None
    if not school.annual_menu and school.has_special_days:
        target_date = get_target_date(next_day=is_previous_day)
        special_meal = get_special_meal(school, target_date, meal_type)

    if special_meal is not None:
        meals_for_today = [special_meal]
    else:
        # Filter meals by the requested meal type
        meals_for_today = [m for m in meals_for_today if m.type == meal_type]

    # meals_for_today is a list, check if it's not empty
    if not meals_for_today:
        logger.warning(
            f"[Notification Debug] No meals found for school '{school.name}' "
            f"(is_previous_day={is_previous_day})"
        )
        return None

    logger.info(
        f"[Notification Debug] Found {len(meals_for_today)} meal(s) for school '{school.name}'"
    )

    body = "Nessun menu previsto."
    head = f"Menu {school.name}"
    if is_previous_day:
        head = f"Menu di domani {school.name}"

    # Get first meal from the list
    meal = meals_for_today[0]
    body_parts = []
    if school.annual_menu:
        if meal.menu:
            body_parts.append(meal.menu)
        if meal.snack:
            body_parts.append(meal.snack)
    elif school.menu_type == School.Types.SIMPLE:
        if meal.morning_snack:
            body_parts.append(meal.morning_snack)
        if meal.menu:
            body_parts.append(meal.menu)
        if meal.afternoon_snack:
            body_parts.append(meal.afternoon_snack)
    else:  # DetailedMeal
        body_parts.append(meal.first_course)
        body_parts.append(meal.second_course)
        body_parts.append(meal.side_dish)

    if body_parts:
        body = "\n".join(filter(None, body_parts))
        if not any(body_parts):
            body = "Nessun menu previsto."

    return {"head": head, "body": body}
