from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from notifications.utils import (
    build_closure_notification_payload,
    build_menu_notification_payload,
)
from school_menu.models import (
    AnnualMeal,
    DetailedMeal,
    Meal,
    School,
    SchoolClosure,
    SimpleMeal,
    SpecialSimpleMeal,
)

User = get_user_model()
pytestmark = pytest.mark.django_db


@pytest.fixture
def user():
    return User.objects.create_user("test@test.com", "test")


@pytest.fixture
def school(user):
    return School.objects.create(
        name="Test School", city="Test City", user=user, menu_type=School.Types.SIMPLE
    )


@pytest.fixture
def detailed_school(user):
    return School.objects.create(
        name="Detailed School",
        city="Test City",
        user=User.objects.create_user("test2@test.com", "test"),
        menu_type=School.Types.DETAILED,
    )


@pytest.fixture
def annual_school(user):
    return School.objects.create(
        name="Annual School",
        city="Test City",
        user=User.objects.create_user("test3@test.com", "test"),
        annual_menu=True,
    )


@pytest.mark.parametrize(
    "is_previous_day",
    [False, True],
)
def test_build_menu_notification_payload_annual_menu(annual_school, is_previous_day):
    """Test payload building for annual menus for today and tomorrow."""
    meal_date = timezone.now().date()
    if is_previous_day:
        meal_date += timedelta(days=1)

    # If the date is a weekend, move to next Monday to match app logic
    if meal_date.weekday() >= 5:
        meal_date += timedelta(days=(7 - meal_date.weekday()))

    AnnualMeal.objects.create(
        school=annual_school,
        date=meal_date,
        menu="Annual Menu",
        snack="Annual Snack",
        is_active=True,
    )
    payload = build_menu_notification_payload(
        annual_school, is_previous_day=is_previous_day
    )
    expected_head = (
        f"Menu di domani {annual_school.name}"
        if is_previous_day
        else f"Menu {annual_school.name}"
    )
    assert payload is not None
    assert payload["head"] == expected_head
    assert "Annual Menu" in payload["body"]
    assert "Annual Snack" in payload["body"]


@pytest.mark.parametrize(
    "meal_data, expected_body",
    [
        ({"morning_snack": "Snack", "menu": "", "afternoon_snack": ""}, "Snack"),
        ({"morning_snack": "", "menu": "Menu", "afternoon_snack": ""}, "Menu"),
        (
            {"morning_snack": "", "menu": "", "afternoon_snack": "Snack"},
            "Snack",
        ),
        (
            {"morning_snack": "", "menu": "", "afternoon_snack": ""},
            "Nessun menu previsto.",
        ),
    ],
)
def test_build_menu_notification_payload_simple_menu_empty_parts(
    school, meal_data, expected_body
):
    """Test payload building for simple menu with some empty fields."""
    SimpleMeal.objects.create(
        school=school,
        day=1,
        week=1,
        season=School.Seasons.PRIMAVERILE,
        **meal_data,
    )
    with (
        patch("notifications.utils.get_current_date", return_value=(1, 1)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
    ):
        payload = build_menu_notification_payload(school)
        assert payload["body"] == expected_body


@pytest.mark.parametrize(
    "meal_data, expected_body",
    [
        ({"first_course": "Primo", "second_course": "", "side_dish": ""}, "Primo"),
        ({"first_course": "", "second_course": "Secondo", "side_dish": ""}, "Secondo"),
        (
            {"first_course": "", "second_course": "", "side_dish": "Contorno"},
            "Contorno",
        ),
        (
            {"first_course": "", "second_course": "", "side_dish": ""},
            "Nessun menu previsto.",
        ),
    ],
)
def test_build_menu_notification_payload_detailed_menu_empty_parts(
    detailed_school, meal_data, expected_body
):
    """Test payload building for detailed menu with some empty fields."""
    DetailedMeal.objects.create(
        school=detailed_school,
        day=1,
        week=1,
        season=School.Seasons.PRIMAVERILE,
        **meal_data,
    )
    with (
        patch("notifications.utils.get_current_date", return_value=(1, 1)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
    ):
        payload = build_menu_notification_payload(detailed_school)
        assert payload["body"] == expected_body


@pytest.mark.parametrize(
    "school_fixture, meal_model, meal_data",
    [
        (
            "school",
            SimpleMeal,
            {
                "menu": "Simple Menu",
                "morning_snack": "Morning Snack",
                "afternoon_snack": "Afternoon Snack",
            },
        ),
        (
            "detailed_school",
            DetailedMeal,
            {
                "first_course": "First Course",
                "second_course": "Second Course",
                "side_dish": "Side Dish",
            },
        ),
    ],
)
@pytest.mark.parametrize("is_previous_day", [False, True])
def test_build_menu_notification_payload_weekly_menus(
    request,
    school_fixture,
    meal_model,
    meal_data,
    is_previous_day,
    monkeypatch,
):
    """Test payload building for simple and detailed weekly menus."""
    school = request.getfixturevalue(school_fixture)
    target_date = timezone.now()
    if is_previous_day:
        target_date += timedelta(days=1)

    # Ensure we are not on a weekend
    if target_date.weekday() >= 5:
        target_date += timedelta(days=(7 - target_date.weekday()))

    week, day = target_date.isocalendar()[1], target_date.weekday() + 1

    from school_menu.utils import calculate_week

    # ... (omitting unchanged parts of the file for brevity)

    monkeypatch.setattr(
        "notifications.utils.get_current_date", lambda next_day=False: (week, day)
    )
    monkeypatch.setattr(
        "notifications.utils.get_season", lambda school: School.Seasons.PRIMAVERILE
    )

    # Use the real calculate_week function to ensure consistency
    calculated_week = calculate_week(week, school.week_bias)

    meal_model.objects.create(
        school=school,
        day=day,
        week=calculated_week,
        season=School.Seasons.PRIMAVERILE,
        **meal_data,
    )

    payload = build_menu_notification_payload(school, is_previous_day=is_previous_day)

    expected_head = (
        f"Menu di domani {school.name}" if is_previous_day else f"Menu {school.name}"
    )
    assert payload is not None, "Payload should not be None"
    assert payload["head"] == expected_head
    for key, value in meal_data.items():
        assert value in payload["body"]


def test_build_menu_notification_payload_no_meal_found(school):
    """Test that payload is None when no meal is found."""
    with (
        patch("notifications.utils.get_current_date", return_value=(1, 1)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
    ):
        payload = build_menu_notification_payload(school)
        assert payload is None


def test_build_menu_notification_payload_annual_menu_empty_parts(annual_school):
    """Test payload for annual menu with empty menu and snack."""
    meal_date = timezone.now().date()
    if meal_date.weekday() >= 5:
        meal_date += timedelta(days=(7 - meal_date.weekday()))

    AnnualMeal.objects.create(
        school=annual_school,
        date=meal_date,
        menu="",
        snack="",
        is_active=True,
    )
    payload = build_menu_notification_payload(annual_school)
    assert payload is not None
    assert payload["body"] == "Nessun menu previsto."


@pytest.fixture
def school_with_gluten(user):
    return School.objects.create(
        name="Gluten School",
        city="Test City",
        user=User.objects.create_user("gluten@test.com", "test"),
        menu_type=School.Types.SIMPLE,
        no_gluten=True,
    )


@pytest.mark.parametrize(
    "meal_type, expected_menu",
    [
        (Meal.Types.STANDARD, "Standard Menu"),
        (Meal.Types.GLUTEN_FREE, "Gluten Free Menu"),
    ],
)
def test_build_menu_notification_payload_filters_by_meal_type(
    school_with_gluten, meal_type, expected_menu
):
    """Regression test: notification must send the correct meal type, not a random one."""
    SimpleMeal.objects.create(
        school=school_with_gluten,
        day=1,
        week=1,
        season=School.Seasons.PRIMAVERILE,
        type=Meal.Types.STANDARD,
        menu="Standard Menu",
    )
    SimpleMeal.objects.create(
        school=school_with_gluten,
        day=1,
        week=1,
        season=School.Seasons.PRIMAVERILE,
        type=Meal.Types.GLUTEN_FREE,
        menu="Gluten Free Menu",
    )
    with (
        patch("notifications.utils.get_current_date", return_value=(1, 1)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
    ):
        payload = build_menu_notification_payload(
            school_with_gluten, meal_type=meal_type
        )
    assert payload is not None
    assert expected_menu in payload["body"]


def test_build_menu_notification_payload_uses_special_day_override_for_today(school):
    """Decision 6/Notifications: today's special day replaces the regular menu."""
    target_date = timezone.now().date()
    school.has_special_days = True
    school.save()
    SimpleMeal.objects.create(
        school=school,
        day=1,
        week=1,
        season=School.Seasons.PRIMAVERILE,
        type=Meal.Types.STANDARD,
        menu="Regular Menu",
    )
    SpecialSimpleMeal.objects.create(
        school=school, date=target_date, type=Meal.Types.STANDARD, menu="Special Menu"
    )

    with (
        patch("notifications.utils.get_current_date", return_value=(1, 1)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
        patch("notifications.utils.get_target_date", return_value=target_date),
    ):
        payload = build_menu_notification_payload(school)

    assert payload is not None
    assert "Special Menu" in payload["body"]
    assert "Regular Menu" not in payload["body"]


def test_build_menu_notification_payload_uses_special_day_override_for_next_day(
    school,
):
    """The "domani" notification (is_previous_day=True) also honors the override."""
    target_date = timezone.now().date() + timedelta(days=1)
    school.has_special_days = True
    school.save()
    SpecialSimpleMeal.objects.create(
        school=school,
        date=target_date,
        type=Meal.Types.STANDARD,
        menu="Special Menu Tomorrow",
    )

    with (
        patch("notifications.utils.get_current_date", return_value=(1, 2)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
        patch("notifications.utils.get_target_date", return_value=target_date),
    ):
        payload = build_menu_notification_payload(school, is_previous_day=True)

    assert payload is not None
    assert "Special Menu Tomorrow" in payload["body"]


def test_build_menu_notification_payload_falls_back_without_special_day(school):
    """has_special_days=True but no override for the target date: regular menu wins."""
    target_date = timezone.now().date()
    school.has_special_days = True
    school.save()
    SimpleMeal.objects.create(
        school=school,
        day=1,
        week=1,
        season=School.Seasons.PRIMAVERILE,
        type=Meal.Types.STANDARD,
        menu="Regular Menu",
    )

    with (
        patch("notifications.utils.get_current_date", return_value=(1, 1)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
        patch("notifications.utils.get_target_date", return_value=target_date),
    ):
        payload = build_menu_notification_payload(school)

    assert payload is not None
    assert "Regular Menu" in payload["body"]


def test_build_menu_notification_payload_skips_special_day_lookup_when_flag_is_false(
    school,
):
    """has_special_days=False gates the extra query entirely (decision 5)."""
    target_date = timezone.now().date()
    SpecialSimpleMeal.objects.create(
        school=school, date=target_date, type=Meal.Types.STANDARD, menu="Special Menu"
    )
    SimpleMeal.objects.create(
        school=school,
        day=1,
        week=1,
        season=School.Seasons.PRIMAVERILE,
        type=Meal.Types.STANDARD,
        menu="Regular Menu",
    )
    school.has_special_days = False  # in-memory override, bypassing the model sync

    with (
        patch("notifications.utils.get_current_date", return_value=(1, 1)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
        patch("notifications.utils.get_target_date") as mock_get_target_date,
    ):
        payload = build_menu_notification_payload(school)
        mock_get_target_date.assert_not_called()

    assert payload is not None
    assert "Regular Menu" in payload["body"]


def test_build_closure_notification_payload_today():
    school = School(name="Test School")
    payload = build_closure_notification_payload(school)

    assert payload == {
        "head": "Scuola chiusa oggi Test School",
        "body": "La scuola è chiusa oggi.",
    }


def test_build_closure_notification_payload_tomorrow():
    school = School(name="Test School")
    payload = build_closure_notification_payload(school, is_previous_day=True)

    assert payload == {
        "head": "Scuola chiusa domani Test School",
        "body": "La scuola sarà chiusa domani.",
    }


def test_build_closure_notification_payload_period_today():
    school = School(name="Test School")
    payload = build_closure_notification_payload(school, end_date=date(2027, 1, 6))

    assert payload == {
        "head": "Scuola chiusa oggi Test School",
        "body": "La scuola è chiusa fino al 06/01/2027.",
    }


def test_build_closure_notification_payload_period_tomorrow():
    school = School(name="Test School")
    payload = build_closure_notification_payload(
        school, is_previous_day=True, end_date=date(2027, 1, 6)
    )

    assert payload == {
        "head": "Scuola chiusa domani Test School",
        "body": "La scuola sarà chiusa fino al 06/01/2027.",
    }


def test_build_menu_notification_payload_uses_closure_override_for_today(school):
    """A closure overrides the regular menu entirely (#333)."""
    target_date = timezone.now().date()
    school.has_closures = True
    school.save()
    SimpleMeal.objects.create(
        school=school,
        day=1,
        week=1,
        season=School.Seasons.PRIMAVERILE,
        type=Meal.Types.STANDARD,
        menu="Regular Menu",
    )
    SchoolClosure.objects.create(school=school, date=target_date)

    with (
        patch("notifications.utils.get_current_date", return_value=(1, 1)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
        patch("notifications.utils.get_target_date", return_value=target_date),
    ):
        payload = build_menu_notification_payload(school)

    assert payload == build_closure_notification_payload(school)


def test_build_menu_notification_payload_closure_overrides_special_day(school):
    """A closure takes priority over a special-day override (#333)."""
    target_date = timezone.now().date()
    school.has_closures = True
    school.has_special_days = True
    school.save()
    SpecialSimpleMeal.objects.create(
        school=school, date=target_date, type=Meal.Types.STANDARD, menu="Special Menu"
    )
    SchoolClosure.objects.create(school=school, date=target_date)

    with (
        patch("notifications.utils.get_current_date", return_value=(1, 1)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
        patch("notifications.utils.get_target_date", return_value=target_date),
    ):
        payload = build_menu_notification_payload(school)

    assert payload == build_closure_notification_payload(school)


def test_build_menu_notification_payload_skips_closure_lookup_when_flag_is_false(
    school,
):
    """has_closures=False gates the extra query entirely, mirroring decision 5."""
    target_date = timezone.now().date()
    SimpleMeal.objects.create(
        school=school,
        day=1,
        week=1,
        season=School.Seasons.PRIMAVERILE,
        type=Meal.Types.STANDARD,
        menu="Regular Menu",
    )
    school.has_closures = False  # in-memory override, bypassing the model sync

    with (
        patch("notifications.utils.get_current_date", return_value=(1, 1)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
        patch("notifications.utils.get_target_date", return_value=target_date),
    ):
        payload = build_menu_notification_payload(school)

    assert payload is not None
    assert "Regular Menu" in payload["body"]


def test_build_menu_notification_payload_when_has_closures_true_but_date_not_closed(
    school,
):
    """When has_closures=True but target_date is not closed, fall through to regular menu."""
    target_date = date(2026, 12, 14)
    SimpleMeal.objects.create(
        school=school,
        day=1,
        week=1,
        season=School.Seasons.PRIMAVERILE,
        type=Meal.Types.STANDARD,
        menu="Regular Menu",
    )
    school.has_closures = True
    school.save()

    with (
        patch("notifications.utils.get_current_date", return_value=(1, 1)),
        patch("notifications.utils.calculate_week", return_value=1),
        patch(
            "notifications.utils.get_season", return_value=School.Seasons.PRIMAVERILE
        ),
        patch("notifications.utils.get_target_date", return_value=target_date),
    ):
        payload = build_menu_notification_payload(school)

    assert payload is not None
    assert "Regular Menu" in payload["body"]
