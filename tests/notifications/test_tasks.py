import json
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

import pytest
import time_machine
from django.conf import settings
from django.contrib.auth import get_user_model
from pywebpush import WebPushException

from notifications.models import (
    AnonymousMenuNotification,
    BroadcastNotification,
    DailyNotification,
    Newsletter,
    NewsletterTemplate,
    NotificationDeliveryMarker,
)
from notifications.tasks import (
    _already_delivered,
    _build_newsletter_email,
    _has_menu_for_date,
    _is_school_in_session,
    _send_menu_notifications,
    purge_notification_markers,
    send_broadcast_notification,
    send_newsletter,
    send_previous_day_6pm_menu_notification,
    send_same_day_6pm_menu_notification,
    send_same_day_9am_menu_notification,
    send_same_day_12pm_menu_notification,
    send_test_notification,
)
from school_menu.models import School
from tests.notifications.factories import (
    AnonymousMenuNotificationFactory,
    BroadcastNotificationFactory,
    NewsletterFactory,
)
from tests.school_menu.factories import (
    AnnualMealFactory,
    DetailedMealFactory,
    SchoolClosureFactory,
    SchoolFactory,
    SimpleMealFactory,
)
from tests.users.factories import UserFactory

User = get_user_model()
pytestmark = pytest.mark.django_db


@pytest.fixture
def school_in_session():
    """
    Creates a school that is currently in session with a simple menu type.
    """
    today = date(2025, 8, 18)  # A Monday
    start_month = (today.month - 1) if today.month > 1 else 12
    end_month = (today.month + 1) if today.month < 12 else 1
    school = SchoolFactory(
        start_month=start_month, end_month=end_month, menu_type=School.Types.SIMPLE
    )
    return school


@pytest.fixture
def school_not_in_session():
    """
    Creates a school that is currently not in session with a simple menu type.
    """
    today = date(2025, 8, 18)  # A Monday
    start_month = (today.month + 1) if today.month < 12 else 1
    end_month = (today.month + 2) if today.month < 11 else 1
    school = SchoolFactory(
        start_month=start_month, end_month=end_month, menu_type=School.Types.SIMPLE
    )
    return school


def create_simple_meals_for_all_seasons_and_weeks(school, day):
    """Helper function to create SimpleMeal for all seasons and weeks."""
    from school_menu.models import Meal

    for season in School.Seasons.values:
        for week in range(1, 5):  # Weeks 1 to 4
            SimpleMealFactory(
                school=school,
                day=day,
                season=season,
                week=week,
                type=Meal.Types.STANDARD,
            )


@time_machine.travel("2025-08-18")  # A Monday
@patch("notifications.tasks.send_test_notification")
def test_send_menu_notifications_sends_to_correct_time(
    mock_send_test_notification, school_in_session
):
    """
    Test that notifications are sent only to users subscribed to a specific time.
    """
    subscription_9am = AnonymousMenuNotificationFactory(
        school=school_in_session,
        daily_notification=True,
        notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
    )
    AnonymousMenuNotificationFactory(
        school=school_in_session,
        daily_notification=True,
        notification_time=AnonymousMenuNotification.SAME_DAY_12PM,
    )
    create_simple_meals_for_all_seasons_and_weeks(
        school_in_session, date.today().weekday() + 1
    )

    _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

    mock_send_test_notification.assert_called_once()
    args, _ = mock_send_test_notification.call_args
    assert args[0] == subscription_9am.subscription_info


@patch("notifications.tasks.async_task")
def test_specific_time_tasks_queue_the_fan_out(mock_async_task):
    """Each scheduled wrapper re-queues the fan-out as its own async_task with the
    longer notification timeout, not the cluster default (#266)."""
    for wrapper, slot in [
        (
            send_previous_day_6pm_menu_notification,
            AnonymousMenuNotification.PREVIOUS_DAY_6PM,
        ),
        (send_same_day_9am_menu_notification, AnonymousMenuNotification.SAME_DAY_9AM),
        (send_same_day_12pm_menu_notification, AnonymousMenuNotification.SAME_DAY_12PM),
        (send_same_day_6pm_menu_notification, AnonymousMenuNotification.SAME_DAY_6PM),
    ]:
        wrapper()
        mock_async_task.assert_called_with(
            "notifications.tasks._send_menu_notifications",
            slot,
            timeout=settings.NOTIFICATION_TASK_TIMEOUT,
        )


@time_machine.travel("2025-08-18")  # A Monday
@patch("notifications.tasks.webpush")
def test_expired_subscription_is_deleted(mock_webpush, school_in_session):
    """Test that an expired subscription is deleted after a WebPushException."""
    subscription = AnonymousMenuNotificationFactory(
        school=school_in_session,
        daily_notification=True,
        notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
    )
    create_simple_meals_for_all_seasons_and_weeks(
        school_in_session, date.today().weekday() + 1
    )

    mock_response = MagicMock()
    mock_response.status_code = 410
    mock_webpush.side_effect = WebPushException(
        "Subscription expired", response=mock_response
    )

    _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

    assert not AnonymousMenuNotification.objects.filter(id=subscription.id).exists()


@patch("notifications.tasks.logger")
@patch("notifications.tasks.webpush")
def test_send_test_notification_webpush_exception_logs_error(mock_webpush, mock_logger):
    """Test that WebPushException with other status codes logs an error."""
    mock_response = MagicMock()
    mock_response.status_code = 500
    mock_webpush.side_effect = WebPushException("Test error", response=mock_response)

    with pytest.raises(WebPushException):
        send_test_notification({}, {})

    mock_logger.error.assert_called_once()


@patch("notifications.tasks.logger")
@patch("notifications.tasks.webpush")
def test_send_test_notification_generic_exception_logs_error_and_raises(
    mock_webpush, mock_logger
):
    """Test that a generic Exception logs an error and is re-raised."""
    error_message = "Generic test error"
    mock_webpush.side_effect = Exception(error_message)

    with pytest.raises(Exception, match=error_message):
        send_test_notification({}, {})

    mock_logger.error.assert_called_once_with(
        f"Errore inatteso durante l'invio della notifica: {error_message}"
    )


@patch("notifications.tasks.logger")
@patch("notifications.tasks.webpush")
def test_send_test_notification_success(mock_webpush, mock_logger):
    """Test that a successful notification logs info messages."""
    send_test_notification({}, {})
    mock_webpush.assert_called_once()
    assert mock_logger.info.call_count == 2


class TestHasMenuForDate:
    def test_with_annual_meal(self, school_in_session):
        """Test that it returns True if an AnnualMeal exists."""
        target_date = date(2025, 8, 2)
        AnnualMealFactory(school=school_in_session, date=target_date, is_active=True)
        assert _has_menu_for_date(school_in_session, target_date) is True

    def test_weekend_without_annual_meal(self, school_in_session):
        """Test that it returns False on a weekend if no AnnualMeal exists."""
        target_date = date(2025, 8, 3)
        assert _has_menu_for_date(school_in_session, target_date) is False

    def test_weekday_with_simple_meal(self, school_in_session):
        """Test that it returns True on a weekday with a SimpleMeal."""
        target_date = date(2025, 8, 4)
        SimpleMealFactory(school=school_in_session, day=1)
        assert _has_menu_for_date(school_in_session, target_date) is True

    def test_weekday_with_detailed_meal(self, school_in_session):
        """Test that it returns True on a weekday with a DetailedMeal."""
        school_in_session.menu_type = "D"
        school_in_session.save()
        target_date = date(2025, 8, 5)
        DetailedMealFactory(school=school_in_session, day=2)
        assert _has_menu_for_date(school_in_session, target_date) is True

    def test_weekday_without_meal(self, school_in_session):
        """Test that it returns False on a weekday if no meal exists."""
        target_date = date(2025, 8, 6)
        assert _has_menu_for_date(school_in_session, target_date) is False


@time_machine.travel("2025-08-18")  # A Monday
@patch("notifications.tasks.send_test_notification")
def test_send_menu_notifications_skips_when_no_meals(
    mock_send_notification, school_in_session
):
    """
    Test that notification is skipped when a menu exists for the date but not for
    the subscribed meal type (payload is None).
    """
    from school_menu.models import Meal

    AnonymousMenuNotificationFactory(
        school=school_in_session,
        daily_notification=True,
        notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
        meal_type=Meal.Types.GLUTEN_FREE,
    )
    # A menu exists for the day (so _has_menu_for_date passes) but only for the
    # Standard type -> build_menu_notification_payload filters it out and returns None.
    create_simple_meals_for_all_seasons_and_weeks(
        school_in_session, date.today().weekday() + 1
    )

    _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

    mock_send_notification.assert_not_called()


@time_machine.travel("2025-08-23")  # A Saturday
@patch("notifications.tasks._has_menu_for_date")
@patch("notifications.tasks.send_test_notification")
def test_send_menu_notifications_skips_same_day_without_menu_for_date(
    mock_send_notification, mock_has_menu_for_date, school_in_session
):
    """Test that a same-day notification is not sent when no menu exists for the target date."""
    mock_has_menu_for_date.return_value = False
    AnonymousMenuNotificationFactory(
        school=school_in_session,
        daily_notification=True,
        notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
    )
    create_simple_meals_for_all_seasons_and_weeks(school_in_session, day=1)  # Monday

    _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

    mock_has_menu_for_date.assert_called_once_with(school_in_session, date(2025, 8, 23))
    mock_send_notification.assert_not_called()


@time_machine.travel("2025-08-22")  # A Friday
@patch("notifications.tasks._has_menu_for_date")
@patch("notifications.tasks.send_test_notification")
def test_send_menu_notifications_skips_previous_day_when_target_has_no_menu(
    mock_send_notification, mock_has_menu_for_date, school_in_session
):
    """
    Test that the previous-day (18:00) notification is not sent on Friday when
    the target date (Saturday) has no menu.
    """
    mock_has_menu_for_date.return_value = False
    AnonymousMenuNotificationFactory(
        school=school_in_session,
        daily_notification=True,
        notification_time=AnonymousMenuNotification.PREVIOUS_DAY_6PM,
    )
    create_simple_meals_for_all_seasons_and_weeks(school_in_session, day=1)  # Monday

    _send_menu_notifications(AnonymousMenuNotification.PREVIOUS_DAY_6PM)

    mock_has_menu_for_date.assert_called_once_with(school_in_session, date(2025, 8, 23))
    mock_send_notification.assert_not_called()


@time_machine.travel("2025-08-18")  # A Monday
@patch("notifications.tasks.send_test_notification")
def test_send_menu_notifications_sends_closure_payload_for_closed_school(
    mock_send_notification, school_in_session
):
    """An extraordinary closure sends a dedicated "school closed" message (#333)."""
    school_in_session.has_closures = True
    school_in_session.save()
    SchoolClosureFactory(school=school_in_session, date=date(2025, 8, 18))
    AnonymousMenuNotificationFactory(
        school=school_in_session,
        daily_notification=True,
        notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
    )
    create_simple_meals_for_all_seasons_and_weeks(school_in_session, day=1)

    _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

    mock_send_notification.assert_called_once()
    args, _ = mock_send_notification.call_args
    payload = args[1]
    assert "chiusa" in payload["body"]


@time_machine.travel("2025-08-18")  # A Monday
@patch("notifications.tasks._has_menu_for_date")
@patch("notifications.tasks.send_test_notification")
def test_send_menu_notifications_closure_overrides_missing_menu(
    mock_send_notification, mock_has_menu_for_date, school_in_session
):
    """A closure sends its dedicated payload even when no menu is defined for the
    date — it must not fall through to the "no menu" skip (#333)."""
    mock_has_menu_for_date.return_value = False
    school_in_session.has_closures = True
    school_in_session.save()
    SchoolClosureFactory(school=school_in_session, date=date(2025, 8, 18))
    AnonymousMenuNotificationFactory(
        school=school_in_session,
        daily_notification=True,
        notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
    )

    _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

    mock_has_menu_for_date.assert_not_called()
    mock_send_notification.assert_called_once()


@time_machine.travel("2026-12-23")  # First day of closure period
@patch("notifications.tasks.send_test_notification")
def test_send_menu_notifications_sends_period_end_date_on_first_day(
    mock_send_notification, school_in_session
):
    """On the first day of a closure period, notify users with the end date (#341)."""
    school_in_session.has_closures = True
    school_in_session.save()
    SchoolClosureFactory(
        school=school_in_session,
        date=date(2026, 12, 23),
        end_date=date(2027, 1, 6),
    )
    AnonymousMenuNotificationFactory(
        school=school_in_session,
        daily_notification=True,
        notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
    )

    _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

    mock_send_notification.assert_called_once()
    args, _ = mock_send_notification.call_args
    assert args[1]["body"] == "La scuola è chiusa fino al 06/01/2027."


@time_machine.travel("2026-12-24")  # Second day of closure period
@patch("notifications.tasks.send_test_notification")
def test_send_menu_notifications_skips_subsequent_days_of_closure_period(
    mock_send_notification, school_in_session
):
    """On subsequent days of a closure period, send no notification (#341)."""
    school_in_session.has_closures = True
    school_in_session.save()
    SchoolClosureFactory(
        school=school_in_session,
        date=date(2026, 12, 23),
        end_date=date(2027, 1, 6),
    )
    AnonymousMenuNotificationFactory(
        school=school_in_session,
        daily_notification=True,
        notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
    )

    _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

    mock_send_notification.assert_not_called()


@time_machine.travel("2025-08-18")  # A Monday
@patch("notifications.tasks.settings")
@patch("notifications.tasks.send_test_notification")
def test_send_menu_notifications_school_not_in_session(
    mock_send_notification, mock_settings, school_not_in_session
):
    """Test that notifications are not sent if the school is not in session."""
    mock_settings.ENABLE_SCHOOL_DATE_CHECK = True
    AnonymousMenuNotificationFactory(
        school=school_not_in_session,
        notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
    )

    _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

    mock_send_notification.assert_not_called()


@time_machine.travel("2025-08-18")  # A Monday
@patch("notifications.tasks.settings")
@patch("notifications.tasks.send_test_notification")
def test_send_menu_notifications_school_in_session(
    mock_send_notification, mock_settings, school_in_session
):
    """Test that notifications are sent if the school is in session."""
    mock_settings.ENABLE_SCHOOL_DATE_CHECK = True
    AnonymousMenuNotificationFactory(
        school=school_in_session,
        notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
    )
    create_simple_meals_for_all_seasons_and_weeks(
        school_in_session, date.today().weekday() + 1
    )

    _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

    mock_send_notification.assert_called_once()


class TestIsSchoolInSession:
    def test_school_year_within_same_calendar_year(self):
        """
        Test _is_school_in_session for a school year within the same calendar year.
        """
        school = SchoolFactory(start_month=2, start_day=1, end_month=6, end_day=30)
        assert not _is_school_in_session(school, date(2025, 1, 15))
        assert _is_school_in_session(school, date(2025, 4, 15))
        assert not _is_school_in_session(school, date(2025, 7, 15))

    def test_school_year_spanning_calendar_years(self):
        """
        Test _is_school_in_session for a school year spanning calendar years.
        """
        school = SchoolFactory(start_month=9, start_day=1, end_month=6, end_day=30)
        assert _is_school_in_session(school, date(2025, 10, 15))
        assert _is_school_in_session(school, date(2026, 3, 15))
        assert not _is_school_in_session(school, date(2025, 8, 15))


@time_machine.travel("2025-08-18")  # A Monday
@patch("notifications.tasks.settings")
@patch("notifications.tasks.send_test_notification")
def test_send_menu_notifications_check_disabled(
    mock_send_notification, mock_settings, school_not_in_session
):
    """Test that the school session check is skipped if disabled."""
    mock_settings.ENABLE_SCHOOL_DATE_CHECK = False
    AnonymousMenuNotificationFactory(
        school=school_not_in_session,
        notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
    )
    create_simple_meals_for_all_seasons_and_weeks(
        school_not_in_session, date.today().weekday() + 1
    )

    _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

    mock_send_notification.assert_called_once()


class TestSendBroadcastNotification:
    @patch("notifications.tasks.send_test_notification")
    def test_send_to_all_subscriptions(self, mock_send_test):
        """Test broadcast sends to all subscriptions with daily_notification=True."""
        school1 = SchoolFactory()
        school2 = SchoolFactory()
        AnonymousMenuNotificationFactory(school=school1, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school2, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school1, daily_notification=False)

        broadcast = BroadcastNotificationFactory(
            title="Test Broadcast", message="Test message", url="https://example.com"
        )

        send_broadcast_notification(broadcast.pk)

        assert mock_send_test.call_count == 2
        broadcast.refresh_from_db()
        assert broadcast.status == BroadcastNotification.Status.SENT
        assert broadcast.recipients_count == 2
        assert broadcast.success_count == 2
        assert broadcast.failure_count == 0
        assert broadcast.sent_at is not None

    @patch("notifications.tasks.send_test_notification")
    def test_filter_by_target_schools(self, mock_send_test):
        """Test broadcast filters by target schools."""
        school1 = SchoolFactory()
        school2 = SchoolFactory()
        school3 = SchoolFactory()
        AnonymousMenuNotificationFactory(school=school1, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school2, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school3, daily_notification=True)

        broadcast = BroadcastNotificationFactory()
        broadcast.target_schools.add(school1, school2)

        send_broadcast_notification(broadcast.pk)

        assert mock_send_test.call_count == 2
        broadcast.refresh_from_db()
        assert broadcast.recipients_count == 2
        assert broadcast.success_count == 2

    @patch("notifications.tasks.send_test_notification")
    def test_respects_daily_notification_flag(self, mock_send_test):
        """Test broadcast respects daily_notification=False."""
        school = SchoolFactory()
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school, daily_notification=False)
        AnonymousMenuNotificationFactory(school=school, daily_notification=False)

        broadcast = BroadcastNotificationFactory()

        send_broadcast_notification(broadcast.pk)

        assert mock_send_test.call_count == 1
        broadcast.refresh_from_db()
        assert broadcast.recipients_count == 1

    @patch("notifications.tasks.send_test_notification")
    def test_payload_with_url(self, mock_send_test):
        """Test broadcast payload includes URL when provided."""
        school = SchoolFactory()
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)

        broadcast = BroadcastNotificationFactory(
            title="Test", message="Message", url="https://example.com/test"
        )

        send_broadcast_notification(broadcast.pk)

        mock_send_test.assert_called_once()
        args, _ = mock_send_test.call_args
        payload = args[1]
        assert payload["head"] == "Test"
        assert payload["body"] == "Message"
        assert payload["url"] == "https://example.com/test"
        assert payload["icon"] == "/static/img/notification-bell.png"

    @patch("notifications.tasks.send_test_notification")
    def test_payload_without_url(self, mock_send_test):
        """Test broadcast payload defaults to / when URL is empty."""
        school = SchoolFactory()
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)

        broadcast = BroadcastNotificationFactory(
            title="Test", message="Message", url=""
        )

        send_broadcast_notification(broadcast.pk)

        mock_send_test.assert_called_once()
        args, _ = mock_send_test.call_args
        payload = args[1]
        assert payload["url"] == "/"

    @patch("notifications.tasks.logger")
    @patch("notifications.tasks.send_test_notification")
    def test_handles_send_failures(self, mock_send_test, mock_logger):
        """Test broadcast handles individual send failures."""
        school = SchoolFactory()
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)

        mock_send_test.side_effect = [None, Exception("Send failed"), None]

        broadcast = BroadcastNotificationFactory()

        send_broadcast_notification(broadcast.pk)

        assert mock_send_test.call_count == 3
        broadcast.refresh_from_db()
        assert broadcast.status == BroadcastNotification.Status.SENT
        assert broadcast.recipients_count == 3
        assert broadcast.success_count == 2
        assert broadcast.failure_count == 1
        mock_logger.error.assert_called_once()

    def test_no_subscriptions(self):
        """Test broadcast with no matching subscriptions."""
        broadcast = BroadcastNotificationFactory()

        send_broadcast_notification(broadcast.pk)

        broadcast.refresh_from_db()
        assert broadcast.status == BroadcastNotification.Status.SENT
        assert broadcast.recipients_count == 0
        assert broadcast.success_count == 0
        assert broadcast.failure_count == 0
        assert broadcast.sent_at is not None

    @patch("notifications.tasks.logger")
    @patch("notifications.tasks.send_test_notification")
    def test_logs_completion(self, mock_send_test, mock_logger):
        """Test broadcast logs completion message."""
        school = SchoolFactory()
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)

        broadcast = BroadcastNotificationFactory(title="Test Broadcast")

        send_broadcast_notification(broadcast.pk)

        mock_logger.info.assert_called_with(
            "Broadcast 'Test Broadcast' completed with status sent: 1 success, 0 failures"
        )

    @patch("notifications.tasks.webpush")
    def test_broadcast_status_failed_when_all_fail(self, mock_webpush):
        """Test broadcast status is FAILED when all sends fail."""
        school = SchoolFactory()
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)

        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_webpush.side_effect = WebPushException(
            "Send failed", response=mock_response
        )

        broadcast = BroadcastNotificationFactory()

        send_broadcast_notification(broadcast.pk)

        broadcast.refresh_from_db()
        assert broadcast.status == BroadcastNotification.Status.FAILED
        assert broadcast.recipients_count == 2
        assert broadcast.success_count == 0
        assert broadcast.failure_count == 2
        assert broadcast.sent_at is not None

    @patch("notifications.tasks.webpush")
    def test_broadcast_status_failed_when_majority_fail(self, mock_webpush):
        """Test broadcast status is FAILED when majority of sends fail."""
        school = SchoolFactory()
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)

        mock_response = MagicMock()
        mock_response.status_code = 500

        # 2 fail, 1 succeeds
        mock_webpush.side_effect = [
            WebPushException("Failed", response=mock_response),
            WebPushException("Failed", response=mock_response),
            None,
        ]

        broadcast = BroadcastNotificationFactory()

        send_broadcast_notification(broadcast.pk)

        broadcast.refresh_from_db()
        assert broadcast.status == BroadcastNotification.Status.FAILED
        assert broadcast.recipients_count == 3
        assert broadcast.success_count == 1
        assert broadcast.failure_count == 2

    @patch("notifications.tasks.webpush")
    def test_broadcast_status_sent_when_majority_succeed(self, mock_webpush):
        """Test broadcast status is SENT when majority succeed despite some failures."""
        school = SchoolFactory()
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)
        AnonymousMenuNotificationFactory(school=school, daily_notification=True)

        mock_response = MagicMock()
        mock_response.status_code = 500

        # 1 fails, 2 succeed
        mock_webpush.side_effect = [
            None,
            None,
            WebPushException("Failed", response=mock_response),
        ]

        broadcast = BroadcastNotificationFactory()

        send_broadcast_notification(broadcast.pk)

        broadcast.refresh_from_db()
        assert broadcast.status == BroadcastNotification.Status.SENT
        assert broadcast.recipients_count == 3
        assert broadcast.success_count == 2
        assert broadcast.failure_count == 1

    def test_broadcast_handles_task_crash(self):
        """Test broadcast status is FAILED when task crashes unexpectedly."""
        broadcast = BroadcastNotificationFactory(
            status=BroadcastNotification.Status.SENDING
        )

        # Pass invalid broadcast_pk to simulate crash scenario
        with pytest.raises(Exception, match="Database error"):
            with patch(
                "notifications.tasks.AnonymousMenuNotification.objects.filter"
            ) as mock_filter:
                mock_filter.side_effect = Exception("Database error")
                send_broadcast_notification(broadcast.pk)

        broadcast.refresh_from_db()
        assert broadcast.status == BroadcastNotification.Status.FAILED

    def test_broadcast_handles_nonexistent_broadcast(self):
        """Test task handles gracefully when broadcast doesn't exist."""
        send_broadcast_notification(99999)
        # Should not raise exception, just log error and return


class TestDeliveryResilience:
    """Regression cover for the Android inconsistency causes (#265)."""

    @time_machine.travel("2025-08-18")  # A Monday
    @patch("notifications.tasks.webpush")
    def test_transient_failure_on_one_subscription_does_not_abort_the_batch(
        self, mock_webpush, school_in_session
    ):
        """A 5xx / network blip on one subscription must not stop the remaining
        subscriptions in the same run from being notified."""
        create_simple_meals_for_all_seasons_and_weeks(
            school_in_session, date.today().weekday() + 1
        )
        for i in range(3):
            AnonymousMenuNotificationFactory(
                school=school_in_session,
                daily_notification=True,
                notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
                subscription_info={"endpoint": f"https://fcm.example/{i}"},
            )

        transient = MagicMock()
        transient.status_code = 503
        mock_webpush.side_effect = [
            WebPushException("temporarily unavailable", response=transient),
            None,
            None,
        ]

        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

        assert mock_webpush.call_count == 3

    @time_machine.travel("2025-08-18")  # A Monday
    @patch("notifications.tasks.webpush")
    def test_permanently_gone_subscription_is_pruned_and_batch_continues(
        self, mock_webpush, school_in_session
    ):
        """A 410 (dead endpoint) deletes just that subscription and the run keeps
        going for the others."""
        create_simple_meals_for_all_seasons_and_weeks(
            school_in_session, date.today().weekday() + 1
        )
        for i in range(2):
            AnonymousMenuNotificationFactory(
                school=school_in_session,
                daily_notification=True,
                notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
                subscription_info={"endpoint": f"https://fcm.example/{i}"},
            )

        gone = MagicMock()
        gone.status_code = 410
        gone.text = "Unregistered"
        mock_webpush.side_effect = [
            WebPushException("gone", response=gone),
            None,
        ]

        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

        assert mock_webpush.call_count == 2
        assert AnonymousMenuNotification.objects.count() == 1

    @time_machine.travel("2025-08-18")  # A Monday
    @patch("notifications.tasks.webpush")
    def test_auth_rejection_does_not_prune_subscriptions(
        self, mock_webpush, school_in_session
    ):
        """A 403 / 401 is a VAPID / clock problem on our side, not a dead endpoint
        (Apple returns 403 ExpiredProviderToken). The subscription must be kept so a
        transient auth issue cannot wipe the whole table (#269)."""
        create_simple_meals_for_all_seasons_and_weeks(
            school_in_session, date.today().weekday() + 1
        )
        for i in range(2):
            AnonymousMenuNotificationFactory(
                school=school_in_session,
                daily_notification=True,
                notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
                subscription_info={"endpoint": f"https://web.push.apple.com/{i}"},
            )

        rejected = MagicMock()
        rejected.status_code = 403
        rejected.text = "ExpiredProviderToken"
        mock_webpush.side_effect = [
            WebPushException("auth", response=rejected),
            None,
        ]

        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

        assert mock_webpush.call_count == 2
        assert AnonymousMenuNotification.objects.count() == 2

    @time_machine.travel("2025-08-18")  # A Monday
    @patch("notifications.tasks.webpush")
    def test_daily_push_carries_a_coalescing_tag(self, mock_webpush, school_in_session):
        """The payload gets a per-school, per-day tag so a redelivered batch
        replaces the notification instead of stacking a duplicate (#269)."""
        create_simple_meals_for_all_seasons_and_weeks(
            school_in_session, date.today().weekday() + 1
        )
        AnonymousMenuNotificationFactory(
            school=school_in_session,
            daily_notification=True,
            notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
            subscription_info={"endpoint": "https://web.push.apple.com/x"},
        )
        mock_webpush.return_value = None

        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

        sent_payload = json.loads(mock_webpush.call_args.kwargs["data"])
        assert sent_payload["tag"] == f"menu-{school_in_session.id}-2025-08-18"

    @time_machine.travel("2025-08-18")  # A Monday
    @patch("notifications.tasks.webpush")
    def test_run_writes_a_dailynotification_audit_row(
        self, mock_webpush, school_in_session
    ):
        """Each run leaves one DailyNotification row with its tallies, the only
        proof a slot fired when catch_up is off (#268)."""
        create_simple_meals_for_all_seasons_and_weeks(
            school_in_session, date.today().weekday() + 1
        )
        AnonymousMenuNotificationFactory(
            school=school_in_session,
            daily_notification=True,
            notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
            subscription_info={"endpoint": "https://web.push.apple.com/x"},
        )
        mock_webpush.return_value = None

        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

        row = DailyNotification.objects.get()
        assert row.notification_time == AnonymousMenuNotification.SAME_DAY_9AM
        assert (row.sent_count, row.failed_count, row.pruned_count) == (1, 0, 0)

    @patch("notifications.tasks.webpush")
    def test_send_passes_ttl_timeout_and_urgency(self, mock_webpush):
        """The push must carry a TTL, a request timeout and Urgency: high so FCM
        holds it for a dozing Android device instead of dropping it."""
        send_test_notification(
            {"endpoint": "https://fcm.example/x"}, {"head": "h", "body": "b"}
        )

        _, kwargs = mock_webpush.call_args
        assert kwargs["ttl"] == settings.WEBPUSH_TTL_SECONDS
        assert kwargs["timeout"] == settings.WEBPUSH_REQUEST_TIMEOUT
        assert kwargs["headers"]["Urgency"] == "high"

    @time_machine.travel("2025-08-18")  # A Monday
    @patch("notifications.tasks.logger")
    @patch("notifications.tasks.webpush")
    def test_run_logs_a_delivery_summary(
        self, mock_webpush, mock_logger, school_in_session
    ):
        """Each run logs one line with the sent / failed / pruned tally so a
        partial run is visible after the fact."""
        create_simple_meals_for_all_seasons_and_weeks(
            school_in_session, date.today().weekday() + 1
        )
        for i in range(2):
            AnonymousMenuNotificationFactory(
                school=school_in_session,
                daily_notification=True,
                notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
                subscription_info={"endpoint": f"https://fcm.example/{i}"},
            )
        mock_webpush.return_value = None

        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

        summary_lines = [
            call.args[0]
            for call in mock_logger.info.call_args_list
            if call.args
            and "2 sent" in str(call.args[0])
            and "0 failed" in str(call.args[0])
        ]
        assert summary_lines


class TestResumableDelivery:
    """A task killed for exceeding NOTIFICATION_TASK_TIMEOUT gets redelivered by the
    broker and reprocesses the slot from the top; these markers stop that redelivery
    from double-sending (#270)."""

    @time_machine.travel("2025-08-18")  # A Monday
    @patch("notifications.tasks.webpush")
    def test_redelivered_run_skips_already_delivered_subscribers(
        self, mock_webpush, school_in_session
    ):
        """Simulates a redelivery: the same slot runs twice, but each subscriber must
        only be pushed once in total."""
        create_simple_meals_for_all_seasons_and_weeks(
            school_in_session, date.today().weekday() + 1
        )
        for i in range(3):
            AnonymousMenuNotificationFactory(
                school=school_in_session,
                daily_notification=True,
                notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
                subscription_info={"endpoint": f"https://fcm.example/{i}"},
            )
        mock_webpush.return_value = None

        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)
        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

        assert mock_webpush.call_count == 3

    @time_machine.travel("2025-08-18")  # A Monday
    @patch("notifications.tasks.webpush")
    def test_transient_failure_is_not_marked_and_gets_retried(
        self, mock_webpush, school_in_session
    ):
        """A "failed" outcome must not write a marker, or a genuine retry would never
        reach that subscriber again."""
        create_simple_meals_for_all_seasons_and_weeks(
            school_in_session, date.today().weekday() + 1
        )
        AnonymousMenuNotificationFactory(
            school=school_in_session,
            daily_notification=True,
            notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
            subscription_info={"endpoint": "https://fcm.example/flaky"},
        )
        transient = MagicMock()
        transient.status_code = 503
        mock_webpush.side_effect = [
            WebPushException("temporarily unavailable", response=transient),
            None,
        ]

        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)
        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

        assert mock_webpush.call_count == 2

    @time_machine.travel("2025-08-18")  # A Monday
    @patch("notifications.tasks.webpush")
    def test_pruned_subscription_is_marked_and_not_retried(
        self, mock_webpush, school_in_session
    ):
        """A "pruned" outcome (dead endpoint) counts as delivered too — nothing is
        left to retry once the subscription is gone."""
        create_simple_meals_for_all_seasons_and_weeks(
            school_in_session, date.today().weekday() + 1
        )
        AnonymousMenuNotificationFactory(
            school=school_in_session,
            daily_notification=True,
            notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
            subscription_info={"endpoint": "https://fcm.example/gone"},
        )
        gone = MagicMock()
        gone.status_code = 410
        gone.text = "Unregistered"
        mock_webpush.side_effect = WebPushException("gone", response=gone)

        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)
        _send_menu_notifications(AnonymousMenuNotification.SAME_DAY_9AM)

        assert mock_webpush.call_count == 1
        assert NotificationDeliveryMarker.objects.count() == 1

    @patch("notifications.tasks.cache")
    def test_already_delivered_short_circuits_on_a_cache_hit(self, mock_cache):
        """A warm cache entry answers without touching the database."""
        mock_cache.get.return_value = True

        assert _already_delivered("endpoint", date(2025, 8, 18), "same_day_9am") is True

    def test_marker_str(self):
        marker = NotificationDeliveryMarker.objects.create(
            subscription_endpoint="abc",
            target_date=date(2025, 8, 18),
            notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
        )
        assert str(marker) == "abc delivered same_day_9am on 2025-08-18"

    def test_purge_removes_only_markers_past_retention(self):
        cutoff_days = settings.NOTIFICATION_MARKER_RETENTION_DAYS
        stale_date = date.today() - timedelta(days=cutoff_days + 1)
        fresh_date = date.today() - timedelta(days=cutoff_days - 1)
        NotificationDeliveryMarker.objects.create(
            subscription_endpoint="stale",
            target_date=stale_date,
            notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
        )
        NotificationDeliveryMarker.objects.create(
            subscription_endpoint="fresh",
            target_date=fresh_date,
            notification_time=AnonymousMenuNotification.SAME_DAY_9AM,
        )

        purge_notification_markers()

        remaining = list(
            NotificationDeliveryMarker.objects.values_list(
                "subscription_endpoint", flat=True
            )
        )
        assert remaining == ["fresh"]


class TestSendNewsletter:
    def test_not_found_logs_and_returns(self):
        send_newsletter(999999)  # no exception, no mail sent

    def test_first_send_reaches_every_user_regardless_of_opt_in(self, mailoutbox):
        UserFactory(newsletter_opt_in=True)
        UserFactory(newsletter_opt_in=False)
        newsletter = NewsletterFactory(created_by=None)

        send_newsletter(newsletter.pk)

        assert len(mailoutbox) == 2
        newsletter.refresh_from_db()
        assert newsletter.status == Newsletter.Status.SENT
        assert newsletter.recipients_count == 2
        assert newsletter.success_count == 2
        assert newsletter.sent_at is not None

    def test_subsequent_send_reaches_only_opted_in_users(self, mailoutbox):
        # A prior SENT newsletter marks this as no longer the first send.
        NewsletterFactory(status=Newsletter.Status.SENT, created_by=None)
        UserFactory(newsletter_opt_in=True)
        UserFactory(newsletter_opt_in=False)
        newsletter = NewsletterFactory(created_by=None)

        send_newsletter(newsletter.pk)

        assert len(mailoutbox) == 1
        newsletter.refresh_from_db()
        assert newsletter.recipients_count == 1
        assert newsletter.success_count == 1

    def test_one_recipient_failure_does_not_abort_the_batch(self):
        UserFactory(newsletter_opt_in=True)
        UserFactory(newsletter_opt_in=True)
        newsletter = NewsletterFactory(created_by=None)

        with patch(
            "notifications.tasks.EmailMultiAlternatives.send",
            side_effect=[Exception("boom"), None],
        ):
            send_newsletter(newsletter.pk)

        newsletter.refresh_from_db()
        assert newsletter.recipients_count == 2
        assert newsletter.success_count == 1
        assert newsletter.failure_count == 1
        assert newsletter.status == Newsletter.Status.SENT

    def test_body_includes_unsubscribe_link(self, mailoutbox):
        user = UserFactory(newsletter_opt_in=True)
        newsletter = NewsletterFactory(body_html="<p>Ciao</p>", created_by=None)

        send_newsletter(newsletter.pk)

        message = mailoutbox[0]
        html_body = message.alternatives[0][0]
        assert "unsubscribe" in html_body
        assert user.email in message.to


class TestBuildNewsletterEmail:
    """Wrapper rendered from the DB-editable NewsletterTemplate singleton (#334),
    not the static template file."""

    def test_uses_default_wrapper_when_no_custom_template_saved(self):
        assert not NewsletterTemplate.objects.exists()

        email = _build_newsletter_email(
            "Oggetto", "<p>Contenuto</p>", "test@example.com", "https://x/unsub"
        )

        html_body = email.alternatives[0][0]
        assert "Oggetto" in html_body
        assert "<p>Contenuto</p>" in html_body
        assert "https://x/unsub" in html_body

    def test_uses_custom_wrapper_from_db(self):
        NewsletterTemplate.objects.create(
            wrapper_html=(
                "<html><body>"
                "<h1>{{ subject }}</h1>"
                "<div>{{ body_html|safe }}</div>"
                '<a href="{{ unsubscribe_url }}">Disiscriviti</a>'
                "</body></html>"
            )
        )

        email = _build_newsletter_email(
            "Oggetto custom",
            "<p>Corpo</p>",
            "test@example.com",
            "https://x/unsub",
        )

        html_body = email.alternatives[0][0]
        assert "<h1>Oggetto custom</h1>" in html_body
        assert "<div><p>Corpo</p></div>" in html_body
        assert 'href="https://x/unsub"' in html_body
