from datetime import date, datetime, timedelta
from unittest import mock

import time_machine
from django.conf import settings
from django.contrib.messages import get_messages
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from pytest_django.asserts import assertTemplateUsed

from contacts.models import MenuReport
from school_menu.models import (
    AnnualMeal,
    AuditLog,
    DetailedMeal,
    Meal,
    School,
    SchoolTransfer,
    SimpleMeal,
    SiteSettings,
)
from school_menu.test import TestCase
from school_menu.utils import calculate_week, get_current_date, get_season
from tests.school_menu.factories import (
    AnnualMealFactory,
    DetailedMealFactory,
    SchoolClosureFactory,
    SchoolFactory,
    SchoolTransferFactory,
    SimpleMealFactory,
    SpecialDetailedMealFactory,
    SpecialSimpleMealFactory,
)
from tests.school_menu.import_review import confirm_import
from tests.users.factories import UserFactory


def create_formset_post_data(response, new_form_data=None):
    """Create the formset payload for a post() using the response obtained from a get() request."""
    if new_form_data is None:
        new_form_data = []
    csrf_token = response.context["csrf_token"]
    formset = response.context["formset"]
    prefix_template = formset.empty_form.prefix  # default is 'form-__prefix__'

    # Extract initial formset data
    management_form_data = formset.management_form.initial
    form_data_list = (
        formset.initial if formset.initial is not None else []
    )  # Ensure form_data_list is a list

    # Add new form data and update management form data
    form_data_list.extend(new_form_data)
    management_form_data["TOTAL_FORMS"] = len(form_data_list)

    # Initialize the post data dict
    post_data = dict(csrf_token=csrf_token)

    # Add properly prefixed management form fields
    for key, value in management_form_data.items():
        prefix = prefix_template.replace("__prefix__", "")
        post_data[prefix + key] = value

    # Add properly prefixed data form fields
    for index, form_data in enumerate(form_data_list):
        for key, value in form_data.items():
            prefix = prefix_template.replace("__prefix__", f"{index}-")
            post_data[prefix + key] = value

    return post_data


def get_test_meal(school):
    current_week, adjusted_day = get_current_date()
    bias = school.week_bias
    adjusted_week = calculate_week(current_week, bias)
    season = get_season(school)
    if school.annual_menu:
        test_meal = AnnualMeal.objects.get(school=school, date=datetime.now().date())
    else:
        if school.menu_type == School.Types.SIMPLE:
            test_meal = SimpleMeal.objects.get(
                school=school,
                week=adjusted_week,
                day=adjusted_day,
                season=season,
            )
        else:
            test_meal = DetailedMeal.objects.get(
                school=school,
                week=adjusted_week,
                day=adjusted_day,
                season=season,
            )

    return test_meal


class IndexView(TestCase):
    def test_get(self):
        response = self.get("school_menu:index")

        self.response_200(response)
        assertTemplateUsed(response, "index.html")

    def test_get_with_authenticated_user_and_no_school(self):
        user = self.make_user()
        redirect_url = self.reverse("school_menu:settings")

        with self.login(user):
            response = self.get("school_menu:index")

        assert response.status_code == 302
        assert response.url == redirect_url

    def test_get_with_authenticated_user(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:index")

        self.response_200(response)
        assert response.context["school"] == school

    def test_get_with_detailed_meal_setting(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.DETAILED)

        with self.login(user):
            response = self.get("school_menu:index")

        self.response_200(response)
        assert response.context["school"] == school

    def test_get_with_simple_meal_setting(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)

        with self.login(user):
            response = self.get("school_menu:index")

        self.response_200(response)
        assert response.context["school"] == school

    @time_machine.travel("2025-04-14")  # Monday
    def test_get_with_annual_meal_setting(self):
        user = self.make_user()
        school = SchoolFactory(user=user, annual_menu=True)
        meal = AnnualMealFactory(school=school, date=date.today())

        with self.login(user):
            response = self.get("school_menu:index")

        self.response_200(response)
        assert response.context["school"] == school
        assert response.context["meal"] == meal

    @time_machine.travel("2025-08-20")
    def test_get_when_school_not_in_session(self):
        user = self.make_user()
        SchoolFactory(user=user, start_month=9, start_day=15, end_month=6, end_day=10)

        with self.login(user):
            response = self.get("school_menu:index")

        self.response_200(response)
        assert response.context["not_in_session"] is True

    @time_machine.travel("2025-04-14")  # Monday
    def test_get_with_no_meal_for_today(self):
        user = self.make_user()
        school = SchoolFactory(user=user)
        # Don't create a meal for today

        with self.login(user):
            response = self.get("school_menu:index")

        self.response_200(response)
        assert response.context["school"] == school
        assert response.context["meal"] is None


class SchoolMenuView(TestCase):
    def test_get_with_simple_menu(self):
        school = SchoolFactory(menu_type=School.Types.SIMPLE)
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assertTemplateUsed(response, "school-menu.html")
        assert response.context["school"] == school

    def test_get_with_detailed_menu(self):
        school = SchoolFactory(menu_type=School.Types.DETAILED)
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assertTemplateUsed(response, "school-menu.html")
        assert response.context["school"] == school

    @time_machine.travel("2025-04-14")  # Monday
    @time_machine.travel("2026-12-28")
    def test_get_with_annual_menu(self):
        school = SchoolFactory(annual_menu=True)
        AnnualMealFactory(school=school, date=date.today())
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assertTemplateUsed(response, "school-menu.html")
        assert response.context["school"] == school

    def test_canonical_url_is_self_when_not_mirroring(self):
        school = SchoolFactory(menu_type=School.Types.SIMPLE)

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.assertContains(
            response,
            f'href="http://testserver{school.get_absolute_url()}"',
        )

    def test_canonical_url_points_to_source_school_when_mirroring(self):
        source = SchoolFactory(menu_type=School.Types.SIMPLE)
        SimpleMealFactory(
            school=source,
            day=1,
            week=1,
            season=School.Seasons.PRIMAVERILE,
            type=SimpleMeal.Types.STANDARD,
        )
        mirroring = SchoolFactory(mirror_from=source)

        response = self.get("school_menu:school_menu", slug=mirroring.slug)

        self.assertContains(
            response,
            f'href="http://testserver{source.get_absolute_url()}"',
        )
        self.assertNotContains(
            response,
            f'href="http://testserver{mirroring.get_absolute_url()}"',
        )

    def test_get_with_is_published_false(self):
        school = SchoolFactory(is_published=False)
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["not_published"]
        assert "structured_data" not in response.context
        self.assertContains(
            response, '<meta name="robots" content="noindex, nofollow">'
        )

    def test_get_with_no_meals_has_noindex(self):
        school = SchoolFactory(menu_type=School.Types.DETAILED)
        # No meal created: empty page, should not be indexed (#331)
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["no_meals"] is True
        self.assertContains(
            response, '<meta name="robots" content="noindex, nofollow">'
        )

    def test_get_with_meals_has_no_noindex(self):
        school = SchoolFactory(menu_type=School.Types.DETAILED)
        DetailedMealFactory(school=school)
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["no_meals"] is False
        self.assertNotContains(response, 'name="robots"')

    def test_get_includes_json_ld_structured_data(self):
        school = SchoolFactory(name="Scuola Rossi", city="Bologna")
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        structured_data = response.context["structured_data"]
        assert '"@type": "EducationalOrganization"' in structured_data
        assert '"name": "Scuola Rossi"' in structured_data
        assert '"addressLocality": "Bologna"' in structured_data
        self.assertContains(response, 'type="application/ld+json"')

    @time_machine.travel("2025-08-20")
    def test_get_when_school_not_in_session(self):
        school = SchoolFactory(start_month=9, start_day=15, end_month=6, end_day=10)
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["not_in_session"] is True

    @time_machine.travel("2025-04-14")  # Monday
    def test_get_with_no_meal_for_today(self):
        school = SchoolFactory()
        # Don't create a meal for today
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["school"] == school
        assert response.context["meal"] is None

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_with_special_day_override_for_simple_menu(self):
        today = date(2026, 12, 7)
        cache.clear()
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE, annual_menu=False, has_special_days=True
        )
        week, day = get_current_date()
        season = get_season(school)
        adjusted_week = calculate_week(week, school.week_bias)
        SimpleMealFactory(
            school=school,
            week=adjusted_week,
            day=day,
            season=season,
            type=Meal.Types.STANDARD,
        )
        special_meal = SpecialSimpleMealFactory(
            school=school, date=today, type=Meal.Types.STANDARD
        )

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["meal"] == special_meal
        assert response.context["is_special_day"] is True
        self.assertContains(response, "Menu Speciale")
        self.assertNotContains(response, f"Settimana {adjusted_week}")

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_special_day_hides_alt_menu_types(self):
        """A special day only ever has a Standard meal, so alternate types
        (no_gluten, etc.) must not be shown or selectable (#317 follow-up)."""
        today = date(2026, 12, 7)
        cache.clear()
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE,
            annual_menu=False,
            has_special_days=True,
            no_gluten=True,
        )
        week, day = get_current_date()
        season = get_season(school)
        adjusted_week = calculate_week(week, school.week_bias)
        SimpleMealFactory(
            school=school,
            week=adjusted_week,
            day=day,
            season=season,
            type=Meal.Types.STANDARD,
        )
        SimpleMealFactory(
            school=school,
            week=adjusted_week,
            day=day,
            season=season,
            type=Meal.Types.GLUTEN_FREE,
        )
        SpecialSimpleMealFactory(school=school, date=today, type=Meal.Types.STANDARD)

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["is_special_day"] is True
        assert response.context["types_menu"] == {}
        self.assertNotContains(response, "Senza Glutine")

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_with_special_day_override_for_detailed_menu(self):
        today = date(2026, 12, 7)
        cache.clear()
        school = SchoolFactory(
            menu_type=School.Types.DETAILED, annual_menu=False, has_special_days=True
        )
        week, day = get_current_date()
        season = get_season(school)
        adjusted_week = calculate_week(week, school.week_bias)
        DetailedMealFactory(
            school=school,
            week=adjusted_week,
            day=day,
            season=season,
            type=Meal.Types.STANDARD,
        )
        special_meal = SpecialDetailedMealFactory(
            school=school, date=today, type=Meal.Types.STANDARD
        )

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["meal"] == special_meal
        assert response.context["is_special_day"] is True

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_falls_back_to_regular_menu_without_special_day_for_today(self):
        today = date(2026, 12, 7)
        cache.clear()
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE, annual_menu=False, has_special_days=True
        )
        week, day = get_current_date()
        season = get_season(school)
        adjusted_week = calculate_week(week, school.week_bias)
        regular_meal = SimpleMealFactory(
            school=school,
            week=adjusted_week,
            day=day,
            season=season,
            type=Meal.Types.STANDARD,
        )
        # Special day exists, but not for today
        SpecialSimpleMealFactory(
            school=school, date=today + timedelta(days=30), type=Meal.Types.STANDARD
        )

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["meal"] == regular_meal
        assert response.context["is_special_day"] is False

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_skips_special_day_lookup_when_school_has_no_special_days(self):
        """has_special_days=False gates the extra query entirely (decision 5)."""
        cache.clear()
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE, annual_menu=False, has_special_days=False
        )
        week, day = get_current_date()
        season = get_season(school)
        adjusted_week = calculate_week(week, school.week_bias)
        regular_meal = SimpleMealFactory(
            school=school,
            week=adjusted_week,
            day=day,
            season=season,
            type=Meal.Types.STANDARD,
        )

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["meal"] == regular_meal
        assert response.context["is_special_day"] is False

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_special_day_disabled_for_annual_menu_schools(self):
        """Special days never apply when annual_menu=True (decision 7)."""
        today = date(2026, 12, 7)
        cache.clear()
        school = SchoolFactory(annual_menu=True, has_special_days=True)
        annual_meal = AnnualMealFactory(
            school=school, date=today, type=Meal.Types.STANDARD, is_active=True
        )
        SpecialSimpleMealFactory(school=school, date=today, type=Meal.Types.STANDARD)

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["meal"] == annual_meal
        assert response.context["is_special_day"] is False

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_closure_overrides_meal_and_sets_is_closed(self):
        today = date(2026, 12, 7)
        cache.clear()
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE, annual_menu=False, has_closures=True
        )
        week, day = get_current_date()
        season = get_season(school)
        adjusted_week = calculate_week(week, school.week_bias)
        SimpleMealFactory(
            school=school,
            week=adjusted_week,
            day=day,
            season=season,
            type=Meal.Types.STANDARD,
        )
        SchoolClosureFactory(school=school, date=today)

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["meal"] is None
        assert response.context["is_closed"] is True

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_closure_applies_to_annual_menu_schools(self):
        """Unlike special days, closures also apply to annual_menu schools."""
        today = date(2026, 12, 7)
        cache.clear()
        school = SchoolFactory(annual_menu=True, has_closures=True)
        AnnualMealFactory(
            school=school, date=today, type=Meal.Types.STANDARD, is_active=True
        )
        SchoolClosureFactory(school=school, date=today)

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["meal"] is None
        assert response.context["is_closed"] is True

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_skips_closure_lookup_when_school_has_no_closures(self):
        cache.clear()
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE, annual_menu=False, has_closures=False
        )
        week, day = get_current_date()
        season = get_season(school)
        adjusted_week = calculate_week(week, school.week_bias)
        regular_meal = SimpleMealFactory(
            school=school,
            week=adjusted_week,
            day=day,
            season=season,
            type=Meal.Types.STANDARD,
        )

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        assert response.context["meal"] == regular_meal
        assert response.context["is_closed"] is False

    def test_seeking_maintainer_banner_shown_when_published(self):
        school = SchoolFactory(is_published=True, seeking_maintainer=True)
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.assertContains(response, "alla ricerca di un nuovo responsabile")

    def test_seeking_maintainer_banner_hidden_when_flag_is_off(self):
        school = SchoolFactory(is_published=True, seeking_maintainer=False)
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.assertNotContains(response, "alla ricerca di un nuovo responsabile")

    def test_seeking_maintainer_banner_shows_login_link_for_anonymous(self):
        school = SchoolFactory(is_published=True, seeking_maintainer=True)
        response = self.get("school_menu:school_menu", slug=school.slug)

        self.assertContains(response, "Accedi per proporti")

    def test_seeking_maintainer_banner_shows_propose_link_for_other_users(self):
        school = SchoolFactory(is_published=True, seeking_maintainer=True)
        other_user = self.make_user()

        with self.login(other_user):
            response = self.get("school_menu:school_menu", slug=school.slug)

        self.assertContains(response, "Proponiti come responsabile")

    def test_seeking_maintainer_banner_hides_propose_link_for_owner(self):
        user = self.make_user()
        school = SchoolFactory(user=user, is_published=True, seeking_maintainer=True)

        with self.login(user):
            response = self.get("school_menu:school_menu", slug=school.slug)

        self.assertContains(response, "alla ricerca di un nuovo responsabile")
        self.assertNotContains(response, "Proponiti come responsabile")

    @time_machine.travel("2024-01-01")  # Monday, ISO week 1
    def test_mirroring_school_shows_source_menu(self):
        cache.clear()
        source = SchoolFactory(
            is_published=True,
            menu_type=School.Types.SIMPLE,
            season_choice=School.Seasons.PRIMAVERILE,
            week_bias=0,
        )
        SimpleMealFactory(
            school=source,
            day=1,
            week=1,
            menu="Pasta al Pomodoro",
            season=School.Seasons.PRIMAVERILE,
            type=SimpleMeal.Types.STANDARD,
        )
        mirroring = SchoolFactory(mirror_from=source)

        response = self.get("school_menu:school_menu", slug=mirroring.slug)

        self.response_200(response)
        assert response.context["school"] == mirroring
        assert response.context["display_school"] == source
        self.assertContains(response, "Pasta al Pomodoro")

    @time_machine.travel("2024-01-01")  # Monday, ISO week 1
    def test_mirroring_school_falls_back_when_source_unpublished(self):
        cache.clear()
        source = SchoolFactory(
            is_published=False,
            menu_type=School.Types.SIMPLE,
            season_choice=School.Seasons.PRIMAVERILE,
        )
        SimpleMealFactory(
            school=source,
            day=1,
            week=1,
            menu="Pasta al Pomodoro",
            season=School.Seasons.PRIMAVERILE,
            type=SimpleMeal.Types.STANDARD,
        )
        mirroring = SchoolFactory(
            mirror_from=source,
            menu_type=School.Types.SIMPLE,
            season_choice=School.Seasons.PRIMAVERILE,
            week_bias=0,
        )
        SimpleMealFactory(
            school=mirroring,
            day=1,
            week=1,
            menu="Riso al Sugo",
            season=School.Seasons.PRIMAVERILE,
            type=SimpleMeal.Types.STANDARD,
        )

        response = self.get("school_menu:school_menu", slug=mirroring.slug)

        self.response_200(response)
        assert response.context["display_school"] == mirroring
        self.assertContains(response, "Riso al Sugo")
        self.assertNotContains(response, "Pasta al Pomodoro")


class AdSlot(TestCase):
    """AdSense Auto ads (Anchor) on real menu views, gated on SiteSettings.enable_ads
    + consent (#320, admin-editable instead of env vars since #327)."""

    def setUp(self):
        SiteSettings.objects.create(enable_ads=True, adsense_client_id="ca-pub-test")

    def _consent_to_ads(self):
        self.client.cookies["cookiebanner"] = "essential,advertising"

    def test_hidden_by_default_without_consent(self):
        school = SchoolFactory(is_published=True)

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        self.assertNotContains(response, "<!-- ad-slot -->")

    def test_hidden_when_ads_disabled_even_with_consent(self):
        SiteSettings.objects.update(enable_ads=False)
        school = SchoolFactory(is_published=True)
        self._consent_to_ads()

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        self.assertNotContains(response, "<!-- ad-slot -->")

    def test_shown_on_public_menu_when_enabled_and_consented(self):
        school = SchoolFactory(is_published=True)
        self._consent_to_ads()

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        self.assertContains(response, "<!-- ad-slot -->")

    def test_hidden_when_school_not_published(self):
        school = SchoolFactory(is_published=False)
        self._consent_to_ads()

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        self.assertNotContains(response, "<!-- ad-slot -->")

    @time_machine.travel("2025-08-20")
    def test_shown_on_public_menu_when_school_not_in_session(self):
        school = SchoolFactory(start_month=9, start_day=15, end_month=6, end_day=10)
        self._consent_to_ads()

        response = self.get("school_menu:school_menu", slug=school.slug)

        self.response_200(response)
        self.assertContains(response, "<!-- ad-slot -->")

    def test_shown_on_index_for_authenticated_user(self):
        user = self.make_user()
        SchoolFactory(user=user)
        self._consent_to_ads()

        with self.login(user):
            response = self.get("school_menu:index")

        self.response_200(response)
        self.assertContains(response, "<!-- ad-slot -->")

    def test_hidden_on_index_for_anonymous_visitor_without_a_school(self):
        self._consent_to_ads()

        response = self.get("school_menu:index")

        self.response_200(response)
        self.assertNotContains(response, "<!-- ad-slot -->")

    def test_hidden_on_settings_dashboard(self):
        user = self.make_user()
        SchoolFactory(user=user)
        self._consent_to_ads()

        with self.login(user):
            response = self.get("school_menu:settings")

        self.response_200(response)
        self.assertNotContains(response, "<!-- ad-slot -->")


class KofiSupportLink(TestCase):
    """Footer badge + settings/notifications note, admin-gated (#327)."""

    def test_footer_hidden_when_kofi_disabled(self):
        response = self.get("school_menu:index")

        self.response_200(response)
        self.assertNotContains(response, "Sostieni il progetto")

    def test_footer_shown_when_kofi_enabled(self):
        SiteSettings.objects.create(enable_kofi=True, kofi_url="https://ko-fi.com/test")

        response = self.get("school_menu:index")

        self.response_200(response)
        self.assertContains(response, "Sostieni il progetto")
        self.assertContains(response, "https://ko-fi.com/test")

    def test_footer_hidden_when_url_set_but_not_enabled(self):
        SiteSettings.objects.create(
            enable_kofi=False, kofi_url="https://ko-fi.com/test"
        )

        response = self.get("school_menu:index")

        self.response_200(response)
        self.assertNotContains(response, "Sostieni il progetto")

    def test_settings_note_shown_when_kofi_enabled(self):
        user = self.make_user()
        SchoolFactory(user=user)
        SiteSettings.objects.create(enable_kofi=True, kofi_url="https://ko-fi.com/test")

        with self.login(user):
            response = self.get("school_menu:settings")

        self.response_200(response)
        self.assertContains(response, "costi di hosting e manutenzione")


class GetMenuView(TestCase):
    @time_machine.travel("2026-12-07")  # Monday
    def test_get_menu_applies_special_day_override_for_todays_standard_slot(self):
        """Re-requesting today's own (week, day, Standard) slot — e.g. after
        switching to an alt menu and back — must restore the override and badge."""
        cache.clear()
        today = date(2026, 12, 7)
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE,
            season_choice=School.Seasons.PRIMAVERILE,
            has_special_days=True,
            week_bias=0,
        )
        week, day = get_current_date()
        adjusted_week = calculate_week(week, school.week_bias)
        SimpleMealFactory(
            school=school,
            day=day,
            week=adjusted_week,
            menu="Regular Menu",
            season=School.Seasons.PRIMAVERILE,
            type=Meal.Types.STANDARD,
        )
        special_meal = SpecialSimpleMealFactory(
            school=school, date=today, type=Meal.Types.STANDARD
        )

        response = self.get("school_menu:get_menu", school.pk, adjusted_week, day, "S")

        self.response_200(response)
        assert response.context["meal"] == special_meal
        assert response.context["is_special_day"] is True
        self.assertContains(response, "Menu Speciale")

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_menu_day_switch_to_another_weekday_ignores_special_day_override(self):
        """Decision 6: navigating to a *different* day-of-week never applies
        today's special-day override, even though has_special_days is True."""
        cache.clear()
        today = date(2026, 12, 7)
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE,
            season_choice=School.Seasons.PRIMAVERILE,
            has_special_days=True,
            week_bias=0,
        )
        week, day = get_current_date()
        adjusted_week = calculate_week(week, school.week_bias)
        other_day = day + 1
        other_day_meal = SimpleMealFactory(
            school=school,
            day=other_day,
            week=adjusted_week,
            menu="Regular Menu Tuesday",
            season=School.Seasons.PRIMAVERILE,
            type=Meal.Types.STANDARD,
        )
        SpecialSimpleMealFactory(school=school, date=today, type=Meal.Types.STANDARD)

        response = self.get(
            "school_menu:get_menu", school.pk, adjusted_week, other_day, "S"
        )

        self.response_200(response)
        assert response.context["meal"] == other_day_meal
        assert response.context["is_special_day"] is False

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_menu_alt_type_request_on_special_day_stays_on_special_meal(self):
        """Alternate types are not selectable on a special day: even a direct
        request for an alt type (e.g. after a stale button click) must be
        ignored and the special Standard meal kept, with no alt buttons shown."""
        cache.clear()
        today = date(2026, 12, 7)
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE,
            season_choice=School.Seasons.PRIMAVERILE,
            has_special_days=True,
            week_bias=0,
            no_gluten=True,
        )
        week, day = get_current_date()
        adjusted_week = calculate_week(week, school.week_bias)
        SimpleMealFactory(
            school=school,
            day=day,
            week=adjusted_week,
            menu="Regular Gluten Free Menu",
            season=School.Seasons.PRIMAVERILE,
            type=Meal.Types.GLUTEN_FREE,
        )
        special_meal = SpecialSimpleMealFactory(
            school=school, date=today, type=Meal.Types.STANDARD
        )

        response = self.get("school_menu:get_menu", school.pk, adjusted_week, day, "G")

        self.response_200(response)
        assert response.context["meal"] == special_meal
        assert response.context["is_special_day"] is True
        assert response.context["types_menu"] == {}

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_menu_applies_closure_override_for_todays_slot(self):
        cache.clear()
        today = date(2026, 12, 7)
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE,
            season_choice=School.Seasons.PRIMAVERILE,
            has_closures=True,
            week_bias=0,
        )
        week, day = get_current_date()
        adjusted_week = calculate_week(week, school.week_bias)
        SimpleMealFactory(
            school=school,
            day=day,
            week=adjusted_week,
            menu="Regular Menu",
            season=School.Seasons.PRIMAVERILE,
            type=Meal.Types.STANDARD,
        )
        SchoolClosureFactory(school=school, date=today)

        response = self.get("school_menu:get_menu", school.pk, adjusted_week, day, "S")

        self.response_200(response)
        assert response.context["meal"] is None
        assert response.context["is_closed"] is True

    @time_machine.travel("2026-12-07")  # Monday
    def test_get_menu_day_switch_to_another_weekday_ignores_closure_override(self):
        cache.clear()
        today = date(2026, 12, 7)
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE,
            season_choice=School.Seasons.PRIMAVERILE,
            has_closures=True,
            week_bias=0,
        )
        week, day = get_current_date()
        adjusted_week = calculate_week(week, school.week_bias)
        other_day = day + 1
        other_day_meal = SimpleMealFactory(
            school=school,
            day=other_day,
            week=adjusted_week,
            menu="Regular Menu Tuesday",
            season=School.Seasons.PRIMAVERILE,
            type=Meal.Types.STANDARD,
        )
        SchoolClosureFactory(school=school, date=today)

        response = self.get(
            "school_menu:get_menu", school.pk, adjusted_week, other_day, "S"
        )

        self.response_200(response)
        assert response.context["meal"] == other_day_meal
        assert response.context["is_closed"] is False

    @time_machine.travel("2026-12-28")  # Monday
    def test_get_menu_day_switch_applies_closure_period_to_other_weekdays(self):
        cache.clear()
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE,
            season_choice=School.Seasons.INVERNALE,
            has_closures=True,
            week_bias=0,
        )
        week, day = get_current_date()
        adjusted_week = calculate_week(week, school.week_bias)
        other_day = day + 1  # Tuesday 2026-12-29
        SimpleMealFactory(
            school=school,
            day=other_day,
            week=adjusted_week,
            menu="Regular Menu Tuesday",
            season=School.Seasons.INVERNALE,
            type=Meal.Types.STANDARD,
        )
        SchoolClosureFactory(
            school=school,
            date=date(2026, 12, 23),
            end_date=date(2027, 1, 6),
        )

        response = self.get(
            "school_menu:get_menu", school.pk, adjusted_week, other_day, "S"
        )

        self.response_200(response)
        assert response.context["meal"] is None
        assert response.context["is_closed"] is True

    def test_get_with_simple_menu(self):
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE, season_choice=School.Seasons.PRIMAVERILE
        )
        meal = SimpleMealFactory(
            school=school,
            day=1,
            week=1,
            menu="Pasta al Pomodoro",
            morning_snack="Crackers",
            afternoon_snack="Yogurt",
            season=School.Seasons.PRIMAVERILE,
            type=SimpleMeal.Types.STANDARD,
        )

        response = self.get("school_menu:get_menu", school.pk, 1, 1, "S")

        self.response_200(response)
        assert response.context["meal"] == meal
        assert "Spuntino" in response.content.decode()
        assert "Merenda" in response.content.decode()

    def test_get_with_simple_menu_hides_snack_titles_when_empty(self):
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE, season_choice=School.Seasons.PRIMAVERILE
        )
        SimpleMeal.objects.create(
            school=school,
            day=1,
            week=1,
            menu="Pasta al Pomodoro",
            morning_snack="",
            afternoon_snack="",
            season=School.Seasons.PRIMAVERILE,
            type=SimpleMeal.Types.STANDARD,
        )

        response = self.get("school_menu:get_menu", school.pk, 1, 1, "S")

        self.response_200(response)
        assert "Spuntino" not in response.content.decode()
        assert "Merenda" not in response.content.decode()

    import time_machine

    # ... (omitting unchanged parts of the file for brevity)

    @time_machine.travel("2026-12-28")
    def test_get_with_annual_menu(self):
        """Test get_menu view with an annual menu on a weekend"""
        from datetime import datetime
        from unittest import mock

        with mock.patch("school_menu.utils.calendar.timezone") as mock_timezone:
            mock_timezone.now.return_value = datetime(2025, 4, 12, 12, 0)  # Saturday

            # Create a school and meals
            school = SchoolFactory(annual_menu=True)
            next_monday = date(2025, 4, 14)  # Next Monday
            monday_meal = AnnualMealFactory(
                school=school, date=next_monday, type="S", is_active=True
            )

            # Call the view
            response = self.get("school_menu:get_menu", school.pk, 15, 1, "S")

            # Assertions
            self.response_200(response)
            assert response.context["meal"] == monday_meal

    def test_get_with_detailed_menu(self):
        school = SchoolFactory(
            menu_type=School.Types.DETAILED, season_choice=School.Seasons.PRIMAVERILE
        )
        meal = DetailedMealFactory(
            school=school,
            day=1,
            week=1,
            first_course="Pasta al Pomodoro",
            snack="Crackers",
            season=School.Seasons.PRIMAVERILE,
            type=DetailedMeal.Types.STANDARD,
        )

        response = self.get("school_menu:get_menu", school.pk, 1, 1, "S")

        self.response_200(response)
        assert response.context["meal"] == meal

    def test_get_with_meal_not_present(self):
        school = SchoolFactory(
            menu_type=School.Types.SIMPLE, season_choice=School.Seasons.PRIMAVERILE
        )

        response = self.get("school_menu:get_menu", school.pk, 1, 1, "S")

        self.response_200(response)
        assert response.context["meal"] is None

    def test_get_resolves_mirrored_source(self):
        cache.clear()
        source = SchoolFactory(
            menu_type=School.Types.SIMPLE, season_choice=School.Seasons.PRIMAVERILE
        )
        meal = SimpleMealFactory(
            school=source,
            day=1,
            week=1,
            menu="Pasta al Pomodoro",
            season=School.Seasons.PRIMAVERILE,
            type=SimpleMeal.Types.STANDARD,
        )
        mirroring = SchoolFactory(mirror_from=source)

        response = self.get("school_menu:get_menu", mirroring.pk, 1, 1, "S")

        self.response_200(response)
        assert response.context["school"] == mirroring
        assert response.context["meal"] == meal


class SearchMirrorCandidatesView(TestCase):
    def test_excludes_unpublished_schools(self):
        user = self.make_user()
        SchoolFactory(name="Scuola Chiusa", is_published=False)

        with self.login(user):
            response = self.get(
                "school_menu:search_mirror_candidates", data={"q": "Chiusa"}
            )

        self.response_200(response)
        assert "Scuola Chiusa" not in response.content.decode()

    def test_excludes_schools_that_already_mirror(self):
        user = self.make_user()
        root = SchoolFactory(name="Scuola Root", is_published=True)
        SchoolFactory(name="Scuola Mirror", is_published=True, mirror_from=root)

        with self.login(user):
            response = self.get(
                "school_menu:search_mirror_candidates", data={"q": "Scuola"}
            )

        self.response_200(response)
        assert "Scuola Root" in response.content.decode()
        assert "Scuola Mirror" not in response.content.decode()

    def test_excludes_own_school(self):
        user = self.make_user()
        SchoolFactory(user=user, name="Scuola Mia", is_published=True)

        with self.login(user):
            response = self.get(
                "school_menu:search_mirror_candidates", data={"q": "Mia"}
            )

        self.response_200(response)
        assert "Scuola Mia" not in response.content.decode()

    def test_empty_query_returns_no_schools(self):
        user = self.make_user()
        SchoolFactory(name="Scuola Qualsiasi", is_published=True)

        with self.login(user):
            response = self.get("school_menu:search_mirror_candidates", data={"q": ""})

        self.response_200(response)
        assert "Scuola Qualsiasi" not in response.content.decode()

    def test_school_name_with_apostrophe_is_js_escaped(self):
        """School names are interpolated into an Alpine JS string literal (#323)."""
        user = self.make_user()
        SchoolFactory(name="Cornate D'Adda", is_published=True)

        with self.login(user):
            response = self.get(
                "school_menu:search_mirror_candidates", data={"q": "Cornate"}
            )

        content = response.content.decode()
        self.response_200(response)
        assert "mirrorLabel = 'Cornate D\\u0027Adda'" in content
        assert "mirrorLabel = 'Cornate D'Adda'" not in content


class SettingView(TestCase):
    def test_get(self):
        user = self.make_user()
        SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:settings")

        self.response_200(response)
        assertTemplateUsed(response, "settings.html")
        assert response.context["user"] == user

    def test_get_has_noindex(self):
        user = self.make_user()
        SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:settings")

        self.assertContains(
            response, '<meta name="robots" content="noindex, nofollow">'
        )

    def test_the_page_always_belongs_to_the_caller(self):
        """
        It used to take the account from the URL and trust @login_required, which only
        proves someone is logged in — so any user could read any other user's school
        configuration, publication flag included (#245).
        """
        owner = self.make_user("owner@test.com")
        SchoolFactory(user=owner, name="Scuola Riservata")
        intruder = self.make_user("intruder@test.com")
        SchoolFactory(user=intruder)

        with self.login(intruder):
            response = self.get("school_menu:settings")

        self.response_200(response)
        assert response.context["user"] == intruder
        self.assertNotContains(response, "Scuola Riservata")

    def test_get_includes_special_days(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)
        SpecialSimpleMealFactory(school=school, date=date(2026, 12, 8))

        with self.login(user):
            response = self.get("school_menu:settings")

        self.response_200(response)
        assert list(response.context["special_days"]) == list(
            school.specialsimplemeal_set.all()
        )
        assert response.context["can_add_special_day"] is True

    def test_get_without_school_skips_special_days(self):
        user = self.make_user()

        with self.login(user):
            response = self.get("school_menu:settings")

        self.response_200(response)
        assert "special_days" not in response.context

    def test_get_includes_closures(self):
        user = self.make_user()
        school = SchoolFactory(user=user)
        SchoolClosureFactory(school=school, date=date(2026, 12, 8))

        with self.login(user):
            response = self.get("school_menu:settings")

        self.response_200(response)
        assert list(response.context["closures"]) == list(
            school.schoolclosure_set.all()
        )
        assert response.context["can_add_closure"] is True

    def test_get_without_school_skips_closures(self):
        user = self.make_user()

        with self.login(user):
            response = self.get("school_menu:settings")

        self.response_200(response)
        assert "closures" not in response.context

    def test_partial_reload(self):
        user = self.make_user()
        SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:menu_settings")

        self.response_200(response)
        assert response.context["user"] == user

    def test_the_menu_partial_always_belongs_to_the_caller(self):
        owner = self.make_user("owner@test.com")
        SchoolFactory(user=owner, name="Scuola Riservata")
        intruder = self.make_user("intruder@test.com")
        SchoolFactory(user=intruder)

        with self.login(intruder):
            response = self.get("school_menu:menu_settings")

        self.response_200(response)
        assert response.context["user"] == intruder

    def test_partial_reload_without_school_skips_special_days(self):
        user = self.make_user()

        with self.login(user):
            response = self.get("school_menu:menu_settings")

        self.response_200(response)
        assert "special_days" not in response.context

    def test_partial_reload_without_school_skips_closures(self):
        user = self.make_user()

        with self.login(user):
            response = self.get("school_menu:menu_settings")

        self.response_200(response)
        assert "closures" not in response.context

    def test_partial_reload_with_alt_menu(self):
        user = self.make_user()
        SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:menu_settings", data={"active_menu": "G"})

        self.response_200(response)
        assert response.context["user"] == user
        assert response.context["menu_label"] == "No Glutine"

    def test_partial_reload_includes_special_days(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)
        SpecialSimpleMealFactory(school=school, date=date(2026, 12, 8))

        with self.login(user):
            response = self.get("school_menu:menu_settings")

        self.response_200(response)
        assert list(response.context["special_days"]) == list(
            school.specialsimplemeal_set.all()
        )
        assert response.context["can_add_special_day"] is True

    def test_school_partial_view(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:school_view")

        self.response_200(response)
        assert response.context["school"] == school

    def test_school_create_with_success(self):
        user = self.make_user()
        data = {
            "name": "Test School",
            "city": "Milano",
            "season_choice": School.Seasons.INVERNALE,
            "week_bias": 1,
            "menu_type": School.Types.DETAILED,
            "start_date": date(2024, 9, 1),
            "end_date": date(2025, 6, 30),
        }

        with self.login(user):
            response = self.post("school_menu:school_create", data=data)
            school = School.objects.get(user=user)

        self.response_200(response)
        assert response.headers["HX-Trigger"] == "menuModified"
        assert b'id="school"' in response.content
        assert b'hx-swap-oob="true"' in response.content
        message = list(get_messages(response.wsgi_request))[0].message
        assert message == f"<strong>{school.name}</strong> creata con successo"
        assert School.objects.filter(user=user).count() == 1
        assert school.name == "Test School"

    def test_school_create_with_invalid_data(self):
        user = self.make_user()
        data = {
            "name": "",
        }

        with self.login(user):
            response = self.post("school_menu:school_create", data=data)

        self.response_200(response)
        assert School.objects.filter(user=user).count() == 0

    def test_school_create_get(self):
        user = self.make_user()

        with self.login(user):
            response = self.get("school_menu:school_create")

        self.response_200(response)
        assertTemplateUsed(response, "partials/school.html")
        assert "form" in response.context
        assert response.context["create"] is True

    def test_school_update_with_success(self):
        user = self.make_user()
        school = SchoolFactory(user=user)
        data = {
            "name": "Test School",
            "city": "Milano",
            "season_choice": School.Seasons.INVERNALE,
            "week_bias": 1,
            "menu_type": School.Types.DETAILED,
            "start_date": date(2024, 9, 1),
            "end_date": date(2025, 6, 30),
        }

        with self.login(user):
            response = self.post("school_menu:school_update", data=data)

        self.response_200(response)
        school = School.objects.get(user=user)
        message = list(get_messages(response.wsgi_request))[0].message
        assert message == f"<strong>{school.name}</strong> aggiornata con successo"
        assert school.city == "Milano"
        assert b'id="school"' in response.content
        assert school.city.encode() in response.content
        assert b'hx-swap-oob="true"' in response.content

    def test_school_update_get_after_school_year_ends(self):
        user = self.make_user()
        # School year ends on June 10th
        SchoolFactory(user=user, end_month=6, end_day=10)

        with self.login(user):
            # Travel to a date after the school year has ended
            with time_machine.travel("2025-08-20"):
                response = self.get("school_menu:school_update")

        self.response_200(response)
        assertTemplateUsed(response, "partials/school.html")
        assert "form" in response.context
        # Check that the end_date in the form is for the next year
        assert response.context["form"].initial["end_date"].year == 2026

    def test_school_update_get_mirror_label_with_apostrophe_is_js_escaped(self):
        """mirrorLabel seed in the form's x-data is JS-escaped, not just HTML-escaped (#323)."""
        source = SchoolFactory(
            name="Cornate D'Adda", city="Cornate D'Adda", is_published=True
        )
        user = self.make_user()
        SchoolFactory(user=user, mirror_from=source)

        with self.login(user):
            response = self.get("school_menu:school_update")

        content = response.content.decode()
        self.response_200(response)
        assert "mirrorLabel: 'Cornate D\\u0027Adda'" in content
        assert "mirrorLabel: 'Cornate D'Adda'" not in content

    def test_school_update_with_invalid_data(self):
        user = self.make_user()
        SchoolFactory(user=user)
        data = {
            "name": "",
        }

        with self.login(user):
            response = self.post("school_menu:school_update", data=data)

        self.response_200(response)
        assert "form" in response.context

    def test_school_update_get_during_school_year(self):
        user = self.make_user()
        # School year ends on June 10th
        SchoolFactory(user=user, end_month=6, end_day=10)

        with self.login(user):
            # Travel to a date during the school year
            with time_machine.travel("2025-04-20"):
                response = self.get("school_menu:school_update")

        self.response_200(response)
        assertTemplateUsed(response, "partials/school.html")
        assert "form" in response.context
        # Check that the end_date in the form is for the current year
        assert response.context["form"].initial["end_date"].year == 2025

    def test_school_settings_partial(self):
        user = self.make_user()
        SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:school_settings")

        self.response_200(response)
        assert "user" in response.context

    def test_school_settings_shows_mirrored_school(self):
        source = SchoolFactory(
            name="Scuola Sorgente", city="Bologna", is_published=True
        )
        user = self.make_user()
        SchoolFactory(user=user, mirror_from=source)

        with self.login(user):
            response = self.get("school_menu:school_settings")

        self.assertContains(response, "Scuola Sorgente")
        self.assertContains(response, "Bologna")

    def test_school_settings_shows_mirrored_school_even_when_unpublished(self):
        source = SchoolFactory(
            name="Scuola Sorgente", city="Bologna", is_published=False
        )
        user = self.make_user()
        SchoolFactory(user=user, mirror_from=source)

        with self.login(user):
            response = self.get("school_menu:school_settings")

        self.response_200(response)
        self.assertContains(response, "Scuola Sorgente")

    def test_school_settings_hides_mirror_row_when_unset(self):
        user = self.make_user()
        SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:school_settings")

        self.assertNotContains(response, "Mostra il menu di")

    def test_school_delete_get(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:school_delete")

        self.response_200(response)
        assertTemplateUsed(response, "school_menu/school_delete.html")
        assert "school" in response.context
        assert response.context["school"] == school

    def test_school_delete_post_success(self):
        user = self.make_user()
        school = SchoolFactory(user=user)
        school_name = school.name
        school_id = school.id

        with self.login(user):
            response = self.post("school_menu:school_delete")

        self.response_200(response)
        assert response.headers["HX-Trigger"] == "menuModified, hide-modal"
        assert b'id="school"' in response.content
        assert b'hx-swap-oob="true"' in response.content
        message = list(get_messages(response.wsgi_request))[0].message
        assert message == f"<strong>{school_name}</strong> eliminata con successo"
        assert School.objects.filter(id=school_id).count() == 0
        assert School.objects.filter(user=user).count() == 0

    def test_school_delete_with_meals(self):
        """Test that deleting a school also deletes associated meals"""
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.DETAILED)
        DetailedMealFactory(school=school, week=1, day=1)
        DetailedMealFactory(school=school, week=1, day=2)

        with self.login(user):
            response = self.post("school_menu:school_delete")

        self.response_200(response)
        assert School.objects.filter(user=user).count() == 0
        # Meals should be deleted via cascade
        assert DetailedMeal.objects.filter(school=school).count() == 0

    def test_school_delete_without_school(self):
        """Test delete view when user has no school"""
        user = self.make_user()

        with self.login(user):
            response = self.get("school_menu:school_delete")

        assert response.status_code == 404

    def test_school_delete_requires_login(self):
        """Test that delete view requires authentication"""
        response = self.get("school_menu:school_delete")

        assert response.status_code == 302
        assert "/accounts/login/" in response.url

    def test_school_delete_invalidates_cache(self):
        """Test that deleting a school invalidates all related caches"""
        from unittest.mock import patch

        user = self.make_user()
        school = SchoolFactory(user=user)
        school_id = school.id
        school_slug = school.slug

        with self.login(user):
            with patch("school_menu.views.invalidate_school_cache") as mock_invalidate:
                response = self.post("school_menu:school_delete")

                # Verify cache invalidation was called with correct parameters
                mock_invalidate.assert_called_once_with(school_id, school_slug)

        self.response_200(response)


class SchoolListView(TestCase):
    def test_get(self):
        SchoolFactory.create_batch(3)
        school = School.objects.first()

        response = self.get("school_menu:school_list")

        self.response_200(response)
        assertTemplateUsed(response, "school-list.html")
        assert school in response.context["schools"]

    def test_get_excluding_not_published(self):
        SchoolFactory()
        school_not_published = SchoolFactory(is_published=False)

        response = self.get("school_menu:school_list")

        self.response_200(response)
        assertTemplateUsed(response, "school-list.html")
        assert school_not_published not in response.context["schools"]

    def test_shows_heart_next_to_favorite_school(self):
        from school_menu.views import FAVORITE_SCHOOL_COOKIE

        favorite = SchoolFactory(name="Scuola Preferita")
        SchoolFactory(name="Altra Scuola")
        self.client.cookies[FAVORITE_SCHOOL_COOKIE] = favorite.slug

        response = self.get("school_menu:school_list")

        self.response_200(response)
        assert response.context["favorite_slug"] == favorite.slug
        content = response.content.decode()
        # exactly one filled heart (the favorite), and a toggle URL for each school
        assert content.count('aria-pressed="true"') == 1
        assert (
            self.reverse("school_menu:toggle_favorite_school", slug=favorite.slug)
            in content
        )

    def test_authenticated_own_school_has_no_heart(self):
        user = self.make_user()
        own_school = SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:school_list")

        self.response_200(response)
        assert response.context["own_school_id"] == own_school.id


class TestUploadMenuView(TestCase):
    def test_upload_menu_get(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            response = self.get(
                reverse(
                    "school_menu:upload_menu",
                    kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
                )
            )

        assert response.status_code == 200
        assert "form" in response.context
        assert "school" in response.context

    def test_upload_menu_post_simple_success(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)

        with self.login(user):
            url = reverse(
                "school_menu:upload_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            csv_content = "giorno,settimana,pranzo,spuntino,merenda\nLunedì,1,Pasta al Pomodoro,Mela,Yogurt"
            data = {
                "file": SimpleUploadedFile(
                    "simple_menu.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
                "season": School.Seasons.INVERNALE,
            }
            response = self.post(url, data=data)
            # The rows only reach the database once the review page is confirmed (#254).
            confirm_import(self.client, school)

        assert response.status_code == 204
        assert "HX-Redirect" in response.headers
        assert SimpleMeal.objects.filter(school=school).count() == 1

    def test_upload_menu_post_over_long_cell_is_rejected(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)
        long_menu = "a" * (SimpleMeal._meta.get_field("menu").max_length + 1)

        with self.login(user):
            url = reverse(
                "school_menu:upload_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            csv_content = f"giorno,settimana,pranzo,spuntino,merenda\nLunedì,1,{long_menu},Mela,Yogurt"
            data = {
                "file": SimpleUploadedFile(
                    "simple_menu.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
                "season": School.Seasons.INVERNALE,
            }
            response = self.post(url, data=data)

        assert response.status_code == 200
        assert "Formato non valido" in response.content.decode()
        assert SimpleMeal.objects.filter(school=school).count() == 0

    def test_upload_menu_post_invalid_data(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            url = reverse(
                "school_menu:upload_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            data = {"season": School.Seasons.INVERNALE}  # Missing file
            response = self.post(url, data=data)

        assert response.status_code == 200
        assert "form" in response.context

    def test_upload_menu_post_invalid_csv(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            url = reverse(
                "school_menu:upload_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            csv_content = b"invalid,csv,content"
            data = {
                "file": SimpleUploadedFile(
                    "simple_menu.csv", csv_content, content_type="text/csv"
                ),
                "season": School.Seasons.INVERNALE,
            }
            response = self.post(url, data=data)

        assert response.status_code == 200
        response_text = response.content.decode()
        # The error message should mention format validation issues
        # (Could be about missing columns or invalid format)
        assert "Formato non valido" in response_text or "error_message" in str(
            response.context
        )
        assert SimpleMeal.objects.filter(school=school).count() == 0

    def test_upload_menu_post_invalid_csv_content(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)

        with self.login(user):
            url = reverse(
                "school_menu:upload_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            csv_content = "giorno,settimana,pranzo,spuntino\nLunedì,1,Pasta,Mela"  # Missing 'merenda' column
            data = {
                "file": SimpleUploadedFile(
                    "simple_menu.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
                "season": School.Seasons.INVERNALE,
            }
            response = self.post(url, data=data)

        assert response.status_code == 200
        response_text = response.content.decode()
        # The error message should mention missing required columns
        assert (
            "Il file non contiene tutte le colonne richieste" in response_text
            or "Colonne mancanti" in response_text
        )
        assert SimpleMeal.objects.filter(school=school).count() == 0

    def test_upload_menu_post_generic_exception(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            url = reverse(
                "school_menu:upload_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            # Undefined in both UTF-8 and cp1252, so no fallback encoding can read it.
            csv_content = b"\x81"
            data = {
                "file": SimpleUploadedFile(
                    "simple_menu.csv",
                    csv_content,
                    content_type="text/csv",
                ),
                "season": School.Seasons.INVERNALE,
            }
            response = self.post(url, data=data)

        # The error is now rendered in the modal, alongside the AI import offer
        assert response.status_code == 200
        self.assertContains(response, "caratteri del file")

    def test_upload_menu_post_detailed_success(self):
        user = self.make_user()
        school = School.objects.create(user=user, menu_type=School.Types.DETAILED)

        with self.login(user):
            url = reverse(
                "school_menu:upload_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            csv_content = "settimana,giorno,primo,secondo,contorno,frutta,spuntino\n1,Lunedì,Pasta,Pollo,Insalata,Mela,Crostatina"
            data = {
                "file": SimpleUploadedFile(
                    "detailed_menu.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
                "season": School.Seasons.INVERNALE,
            }
            response = self.post(url, data=data)
            # The rows only reach the database once the review page is confirmed (#254).
            confirm_import(self.client, school)

        assert response.status_code == 204
        assert "HX-Redirect" in response.headers
        assert DetailedMeal.objects.filter(school=school).count() == 1

    def test_upload_menu_post_with_extra_unnamed_columns(self):
        """Test uploading CSV with extra unnamed columns (trailing commas)"""
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)

        with self.login(user):
            url = reverse(
                "school_menu:upload_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            # CSV with trailing commas creating unnamed columns
            csv_content = "giorno,settimana,pranzo,spuntino,merenda,,,\nLunedì,1,Pasta al Pomodoro,Mela,Yogurt,,,\n"
            data = {
                "file": SimpleUploadedFile(
                    "simple_menu_extra_unnamed.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
                "season": School.Seasons.INVERNALE,
            }
            response = self.post(url, data=data)
            # The rows only reach the database once the review page is confirmed (#254).
            confirm_import(self.client, school)

        assert response.status_code == 204
        assert "HX-Redirect" in response.headers
        assert SimpleMeal.objects.filter(school=school).count() == 1

    def test_upload_menu_post_with_extra_named_columns(self):
        """Test uploading CSV with extra named columns not in schema"""
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)

        with self.login(user):
            url = reverse(
                "school_menu:upload_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            # CSV with extra columns not in schema
            csv_content = "giorno,settimana,pranzo,spuntino,merenda,extra1,extra2\nLunedì,1,Pasta,Mela,Yogurt,X,Y"
            data = {
                "file": SimpleUploadedFile(
                    "simple_menu_extra_named.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
                "season": School.Seasons.INVERNALE,
            }
            response = self.post(url, data=data)
            # The rows only reach the database once the review page is confirmed (#254).
            confirm_import(self.client, school)

        assert response.status_code == 204
        assert "HX-Redirect" in response.headers
        assert SimpleMeal.objects.filter(school=school).count() == 1

    def test_upload_menu_post_with_quoted_fields(self):
        """Test uploading CSV with quoted fields containing commas"""
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)

        with self.login(user):
            url = reverse(
                "school_menu:upload_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            # CSV with quoted fields containing commas
            csv_content = '"giorno","settimana","pranzo","spuntino","merenda"\n"Lunedì","1","Pasta al Pomodoro, Ragù","Mela, Pera","Yogurt"\n'
            data = {
                "file": SimpleUploadedFile(
                    "simple_menu_quoted.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
                "season": School.Seasons.INVERNALE,
            }
            response = self.post(url, data=data)
            # The rows only reach the database once the review page is confirmed (#254).
            confirm_import(self.client, school)

        assert response.status_code == 204
        assert "HX-Redirect" in response.headers
        assert SimpleMeal.objects.filter(school=school).count() == 1
        # Verify the quoted content was preserved
        meal = SimpleMeal.objects.get(school=school)
        assert "Pasta al Pomodoro, Ragù" in meal.menu


class TestUploadAnnualMenuView(TestCase):
    def test_upload_annual_menu_get(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            response = self.get(
                reverse(
                    "school_menu:upload_annual_menu",
                    kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
                )
            )

        assert response.status_code == 200
        assert "form" in response.context
        assert "school" in response.context

    def test_upload_annual_menu_post_success(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            url = reverse(
                "school_menu:upload_annual_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            csv_content = "data,primo,secondo,contorno,frutta,altro\n01/01/2024,Pasta,Pollo,Insalata,Mela,Pane"
            data = {
                "file": SimpleUploadedFile(
                    "annual_menu.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
            }
            response = self.post(url, data=data)
            # The rows only reach the database once the review page is confirmed (#254).
            confirm_import(self.client, school)

        assert response.status_code == 204
        assert "HX-Redirect" in response.headers
        assert AnnualMeal.objects.filter(school=school).count() == 1

    def test_upload_annual_menu_is_audit_logged(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            url = reverse(
                "school_menu:upload_annual_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            csv_content = "data,primo,secondo,contorno,frutta,altro\n01/01/2024,Pasta,Pollo,Insalata,Mela,Pane"
            data = {
                "file": SimpleUploadedFile(
                    "annual_menu.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
            }
            self.post(url, data=data)
            # The rows only reach the database once the review page is confirmed (#254).
            confirm_import(self.client, school)

        audit = AuditLog.objects.get(action=AuditLog.Actions.MENU_UPLOAD)
        assert audit.user == user
        assert audit.model_name == "AnnualMeal"
        assert audit.changes["source"] == "csv"

    def test_upload_annual_menu_post_invalid_data(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            url = reverse(
                "school_menu:upload_annual_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            data = {}  # Missing file
            response = self.post(url, data=data)

        assert response.status_code == 200
        assert "form" in response.context

    def test_upload_annual_menu_post_invalid_csv_format(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            url = reverse(
                "school_menu:upload_annual_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            csv_content = "data,wrong,headers\n01/01/2024,Pasta,Pollo"
            data = {
                "file": SimpleUploadedFile(
                    "annual_menu.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
            }
            response = self.post(url, data=data)

        assert response.status_code == 200
        response_text = response.content.decode()
        # The error message should mention missing required columns
        assert (
            "Il file non contiene tutte le colonne richieste" in response_text
            or "Colonne mancanti" in response_text
        )
        assert AnnualMeal.objects.filter(school=school).count() == 0

    def test_upload_annual_menu_post_invalid_csv(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            url = reverse(
                "school_menu:upload_annual_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            # Undefined in both UTF-8 and cp1252, so no fallback encoding can read it.
            csv_content = b"\x81"
            data = {
                "file": SimpleUploadedFile(
                    "annual_menu.csv", csv_content, content_type="text/csv"
                ),
            }
            response = self.post(url, data=data)

        # The error is now rendered in the modal, alongside the AI import offer
        assert response.status_code == 200
        self.assertContains(response, "caratteri del file")
        assert AnnualMeal.objects.filter(school=school).count() == 0

    def test_upload_annual_menu_post_semicolon_delimiter(self):
        """Test uploading annual menu CSV with semicolon delimiter"""
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            url = reverse(
                "school_menu:upload_annual_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            csv_content = "data;primo;secondo;contorno;frutta;altro\n01/01/2024;Pasta;Pollo;Insalata;Mela;Pane"
            data = {
                "file": SimpleUploadedFile(
                    "annual_menu_semicolon.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
            }
            response = self.post(url, data=data)
            # The rows only reach the database once the review page is confirmed (#254).
            confirm_import(self.client, school)

        assert response.status_code == 204
        assert "HX-Redirect" in response.headers
        assert AnnualMeal.objects.filter(school=school).count() == 1

    def test_upload_annual_menu_post_with_extra_columns(self):
        """Test uploading annual menu CSV with extra columns"""
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            url = reverse(
                "school_menu:upload_annual_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            # CSV with extra columns that should be ignored
            csv_content = "data,primo,secondo,contorno,frutta,altro,extra1,extra2\n01/01/2024,Pasta,Pollo,Insalata,Mela,Pane,X,Y"
            data = {
                "file": SimpleUploadedFile(
                    "annual_menu_extra.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
            }
            response = self.post(url, data=data)
            # The rows only reach the database once the review page is confirmed (#254).
            confirm_import(self.client, school)

        assert response.status_code == 204
        assert "HX-Redirect" in response.headers
        assert AnnualMeal.objects.filter(school=school).count() == 1

    def test_upload_annual_menu_post_with_quoted_fields(self):
        """Test uploading annual menu CSV with quoted fields"""
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            url = reverse(
                "school_menu:upload_annual_menu",
                kwargs={"school_id": school.id, "meal_type": Meal.Types.STANDARD},
            )
            # CSV with quoted fields containing special characters
            csv_content = '"data","primo","secondo","contorno","frutta","altro"\n"01/01/2024","Pasta al Pomodoro, Ragù","Pollo arrosto","Insalata mista","Mela, Pera","Pane"\n'
            data = {
                "file": SimpleUploadedFile(
                    "annual_menu_quoted.csv",
                    csv_content.encode("utf-8"),
                    content_type="text/csv",
                ),
            }
            response = self.post(url, data=data)
            # The rows only reach the database once the review page is confirmed (#254).
            confirm_import(self.client, school)

        assert response.status_code == 204
        assert "HX-Redirect" in response.headers
        assert AnnualMeal.objects.filter(school=school).count() == 1
        # Verify quoted content was preserved
        meal = AnnualMeal.objects.get(school=school)
        assert "Pasta al Pomodoro, Ragù" in meal.menu


class CreateWeeklyMenuView(TestCase):
    def test_get(self):
        user_factory = UserFactory  # noqa
        menu_types = [School.Types.SIMPLE, School.Types.DETAILED]
        for index, menu_type in enumerate(menu_types):
            user = self.make_user(index)
            school = SchoolFactory(menu_type=menu_type, user=user)

            with self.login(user):
                response = self.get(
                    "school_menu:create_weekly_menu", school.pk, 1, 1, "S"
                )

            self.response_200(response)
            assert "formset" in response.context
            assertTemplateUsed(response, "create-weekly-menu.html")
            assert response.context["school"] == school
            assert response.context["week"] == 1
            assert response.context["season"] == 1
            if menu_type == School.Types.SIMPLE:
                assert SimpleMeal.objects.filter(school=school).count() == 5
            else:
                assert DetailedMeal.objects.filter(school=school).count() == 5

    def test_get_has_noindex(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:create_weekly_menu", school.pk, 1, 1, "S")

        self.assertContains(
            response, '<meta name="robots" content="noindex, nofollow">'
        )

    def test_get_with_meals_already_present(self):
        user = self.make_user()
        school = SchoolFactory(
            user=user,
            menu_type=School.Types.SIMPLE,
            no_gluten=False,
            no_lactose=False,
            vegetarian=False,
            special=False,
        )
        SimpleMealFactory.create_batch(
            5, school=school, week=1, season=1, type=Meal.Types.STANDARD
        )

        with self.login(user):
            response = self.get("school_menu:create_weekly_menu", school.pk, 1, 1, "S")

        self.response_200(response)
        assert "formset" in response.context
        assertTemplateUsed(response, "create-weekly-menu.html")
        assert response.context["school"] == school
        assert response.context["week"] == 1
        assert response.context["season"] == 1
        assert SimpleMeal.objects.filter(school=school).count() == 5

    def test_formset_lists_days_monday_to_friday_regardless_of_creation_order(self):
        """The formset must show Lunedì..Venerdì even when the rows were created in a
        different order — nothing here should rely on insertion order (fix #275)."""
        user = self.make_user()
        school = SchoolFactory(
            user=user,
            menu_type=School.Types.SIMPLE,
            no_gluten=False,
            no_lactose=False,
            vegetarian=False,
            special=False,
        )
        for day in [5, 3, 1, 4, 2]:
            SimpleMealFactory(
                school=school, week=1, season=1, day=day, type=Meal.Types.STANDARD
            )

        with self.login(user):
            response = self.get("school_menu:create_weekly_menu", school.pk, 1, 1, "S")

        self.response_200(response)
        days = [form.instance.day for form in response.context["formset"].forms]
        assert days == [1, 2, 3, 4, 5]

    def test_post_with_valid_data(self):
        user = self.make_user()
        school = SchoolFactory(menu_type=School.Types.SIMPLE, user=user)
        test_data = [
            {"id": 1, "day": 1, "menu": "Pasta al Pomodoro", "snack": "Crackers"},
            {"id": 2, "day": 2, "menu": "Riso al Sugo", "snack": "Yogurt"},
            {"id": 3, "day": 3, "menu": "Pasta al Pesto", "snack": "Frutta"},
            {"id": 4, "day": 4, "menu": "Riso al Tonno", "snack": "Crackers"},
            {"id": 5, "day": 5, "menu": "Pasta al Ragù", "snack": "Yogurt"},
        ]

        with self.login(user):
            response = self.get("school_menu:create_weekly_menu", school.pk, 1, 1, "S")
            self.response_200(response)
            post_data = create_formset_post_data(response, new_form_data=test_data)
            response = self.post(
                "school_menu:create_weekly_menu", school.pk, 1, 1, "S", data=post_data
            )

        self.response_302(response)
        assert response.url == self.reverse("school_menu:settings")

    def test_post_with_invalid_data(self):
        user = self.make_user()
        school = SchoolFactory(menu_type=School.Types.SIMPLE, user=user)
        test_data = [
            {"id": 1, "day": 1, "menu": "Pasta al Pomodoro", "snack": "Crackers"},
            {"id": 2, "day": 2, "menu": "Riso al Sugo", "snack": "Yogurt"},
            {"id": 3, "day": 3, "menu": "Pasta al Pesto", "snack": "Frutta"},
            {"id": 4, "day": 4, "menu": "Riso al Tonno", "snack": "Crackers"},
            {"id": 5, "day": 5, "menu": "Pasta al Ragù", "snack": "Yogurt"},
        ]

        with self.login(user):
            response = self.get("school_menu:create_weekly_menu", school.pk, 1, 1, "S")
            self.response_200(response)
            post_data = create_formset_post_data(response, new_form_data=test_data)
            post_data["form-0-menu"] = ""
            response = self.post(
                "school_menu:create_weekly_menu", school.pk, 1, 1, "S", data=post_data
            )

        self.response_200(response)
        assert "formset" in response.context
        assert response.context["formset"].errors


class SchoolSearchView(TestCase):
    def setUp(self):
        self.test_school = SchoolFactory(name="Test School", city="Milano")
        SchoolFactory.create_batch(10)

    def test_get_with_school_name(self):
        response = self.get("school_menu:search_schools", data={"q": "test"})

        self.response_200(response)
        assert "Test School" in response.content.decode()

    def test_get_with_school_city(self):
        response = self.get("school_menu:search_schools", data={"q": "milano"})

        self.response_200(response)
        assert "Milano" in response.content.decode()

    def test_with_empty_input(self):
        response = self.get("school_menu:search_schools", data={"q": ""})

        self.response_200(response)

    def test_with_no_school_matching_search(self):
        response = self.get(
            "school_menu:search_schools", data={"q": "kjsdkjhsdkjhkslk"}
        )

        self.response_200(response)
        assert (
            "Nessuna scuola soddisfa i criteri di ricerca..."
            in response.content.decode()
        )

    def test_with_index_page_referer(self):
        response = self.get(
            "school_menu:search_schools",
            data={"q": "test"},
            extra={"HTTP_REFERER": "http://testserver/"},
        )
        self.response_200(response)
        self.assertContains(response, '<div id="school-list"')


class TestExportModalView(TestCase):
    def test_get_simple_menu(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)
        SimpleMealFactory.create_batch(
            5, school=school, season=SimpleMeal.Seasons.ESTIVO, type=Meal.Types.STANDARD
        )

        with self.login(user):
            response = self.get(
                "school_menu:export_modal", school.pk, Meal.Types.STANDARD
            )

        self.response_200(response)
        assertTemplateUsed(response, "export-menu.html")
        assert response.context["school"] == school
        assert response.context["summer_meals"] is True

    def test_get_detailed_menu(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.DETAILED)
        DetailedMealFactory.create_batch(
            5,
            school=school,
            season=DetailedMeal.Seasons.INVERNALE,
            type=Meal.Types.STANDARD,
        )

        with self.login(user):
            response = self.get(
                "school_menu:export_modal", school.pk, Meal.Types.STANDARD
            )

        self.response_200(response)
        assertTemplateUsed(response, "export-menu.html")
        assert response.context["school"] == school
        assert response.context["winter_meals"] is True

    def test_get_annual_menu(self):
        user = self.make_user()
        school = SchoolFactory(user=user, annual_menu=True)
        AnnualMealFactory.create_batch(
            5,
            school=school,
            type=Meal.Types.STANDARD,
        )

        with self.login(user):
            response = self.get(
                "school_menu:export_modal", school.pk, Meal.Types.STANDARD
            )

        self.response_200(response)
        assertTemplateUsed(response, "export-menu.html")
        assert response.context["school"] == school
        assert response.context["annual_meals"] is True


class TestExportMenuView(TestCase):
    def test_get_simple_menu(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)
        SimpleMeal.objects.create(
            school=school,
            week=1,
            day=1,
            menu="Pasta",
            morning_snack="Apple",
            afternoon_snack="Orange",
            season=SimpleMeal.Seasons.ESTIVO,
        )

        with self.login(user):
            response = self.get(
                "school_menu:export_menu",
                school_id=school.pk,
                season=SimpleMeal.Seasons.ESTIVO,
                meal_type=Meal.Types.STANDARD,
            )

        self.response_200(response)
        assert response["Content-Type"] == "text/csv"
        assert b"Pasta" in response.content
        assert b"Apple" in response.content

    def test_get_detailed_menu(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.DETAILED)
        DetailedMeal.objects.create(
            school=school,
            week=1,
            day=1,
            first_course="Soup",
            second_course="Fish",
            side_dish="Salad",
            snack="Fruit",
            season=DetailedMeal.Seasons.ESTIVO,
        )
        with self.login(user):
            response = self.get(
                "school_menu:export_menu",
                school_id=school.pk,
                season=SimpleMeal.Seasons.ESTIVO,
                meal_type=Meal.Types.STANDARD,
            )

        self.response_200(response)
        assert response["Content-Type"] == "text/csv"
        assert b"Soup" in response.content
        assert b"Fish" in response.content
        assert b"Salad" in response.content
        assert b"Fruit" in response.content

    def test_get_annual_menu(self):
        user = self.make_user()
        school = SchoolFactory(user=user, annual_menu=True)
        AnnualMealFactory.create_batch(5, school=school, type=Meal.Types.STANDARD)
        meal = AnnualMeal.objects.first()
        first_course = meal.menu.split("\n")[0]

        with self.login(user):
            response = self.get(
                "school_menu:export_menu",
                school_id=school.pk,
                season=meal.season,
                meal_type=Meal.Types.STANDARD,
            )

        self.response_200(response)
        assert response["Content-Type"] == "text/csv"
        assert first_course in response.content.decode("utf-8")


class JsonSchoolsListView(TestCase):
    def test_get(self):
        SchoolFactory.create_batch(3)
        school = School.objects.first()

        response = self.get("school_menu:get_schools_json_list")
        data = response.json()

        self.response_200(response)
        assert school.name in [s["name"] for s in data]


class JsonSchoolMenuView(TestCase):
    def test_get_with_simple_menu(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)
        for season in SimpleMeal.Seasons.choices:
            for week in SimpleMeal.Weeks.choices:
                for day in SimpleMeal.Days.choices:
                    SimpleMealFactory.create(
                        school=school,
                        day=day[0],
                        week=week[0],
                        season=season[0],
                    )
        test_meal = get_test_meal(school)
        test_meal.menu = test_meal.menu.replace("\n", ", ").strip()

        response = self.get("school_menu:get_school_json_menu", school.slug)
        data = response.json()

        self.response_200(response)
        assert test_meal.morning_snack in [
            meal["morning_snack"] for meal in data["meals"]
        ]
        assert test_meal.menu in [meal["menu"] for meal in data["meals"]]

    def test_get_with_detailed_menu(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.DETAILED)
        for season in DetailedMeal.Seasons.choices:
            for week in DetailedMeal.Weeks.choices:
                for day in DetailedMeal.Days.choices:
                    DetailedMealFactory.create(
                        school=school,
                        day=day[0],
                        week=week[0],
                        season=season[0],
                    )
        test_meal = get_test_meal(school)

        response = self.get("school_menu:get_school_json_menu", school.slug)
        data = response.json()

        self.response_200(response)
        assert test_meal.snack in [meal["snack"] for meal in data["meals"]]
        expected_menu = f"{test_meal.first_course}, {test_meal.second_course}, {test_meal.fruit}, {test_meal.side_dish}"
        assert expected_menu in [s["menu"] for s in data["meals"]]

    @time_machine.travel("2026-12-28")
    def test_get_with_annual_menu(self):
        user = self.make_user()
        school = SchoolFactory(user=user, annual_menu=True)

        # Create AnnualMeal objects for testing, using date instead of week/day/season
        from datetime import date, timedelta

        today = date.today()
        for i in range(7):  # Create meals for a week
            AnnualMealFactory.create(
                school=school,
                date=today + timedelta(days=i),
            )

        test_meal = get_test_meal(
            school
        )  # Make sure get_test_meal handles the date field

        response = self.get("school_menu:get_school_json_menu", school.slug)
        data = response.json()

        self.response_200(response)
        # Assertions for annual menu data
        assert test_meal.menu.replace("\n", ", ").replace("\r", " ").strip() in [
            meal["menu"] for meal in data["meals"]
        ]
        assert test_meal.snack in [meal["snack"] for meal in data["meals"]]


class TestMenuReportCountView(TestCase):
    def test_get(self):
        user = self.make_user()
        MenuReport.objects.create(
            receiver=user, name="Test name", message="Test message"
        )

        with self.login(user):
            response = self.get("school_menu:menu_report_count")

        self.response_200(response)


class TestSchoolScopedViewsAuthorization(TestCase):
    """School-scoped views must only be reachable by the school owner."""

    def setUp(self):
        self.owner = self.make_user("owner@test.com")
        self.school = SchoolFactory(user=self.owner, menu_type=School.Types.SIMPLE)
        self.intruder = self.make_user("intruder@test.com")

    def test_upload_menu_denied_to_other_user(self):
        with self.login(self.intruder):
            response = self.get(
                "school_menu:upload_menu", self.school.pk, Meal.Types.STANDARD
            )

        self.response_404(response)

    def test_upload_menu_post_denied_to_other_user(self):
        csv_content = (
            b"giorno,settimana,pranzo,spuntino,merenda\nLunedi,1,Pasta,Mela,Pane\n"
        )
        file = SimpleUploadedFile("menu.csv", csv_content, content_type="text/csv")

        with self.login(self.intruder):
            response = self.post(
                "school_menu:upload_menu",
                self.school.pk,
                Meal.Types.STANDARD,
                data={"file": file, "season": School.Seasons.PRIMAVERILE},
            )

        self.response_404(response)
        assert not SimpleMeal.objects.filter(school=self.school).exists()

    def test_upload_annual_menu_denied_to_other_user(self):
        with self.login(self.intruder):
            response = self.get(
                "school_menu:upload_annual_menu", self.school.pk, Meal.Types.STANDARD
            )

        self.response_404(response)

    def test_create_weekly_menu_denied_to_other_user(self):
        with self.login(self.intruder):
            response = self.get(
                "school_menu:create_weekly_menu", self.school.pk, 1, 1, "S"
            )

        self.response_404(response)
        assert not SimpleMeal.objects.filter(school=self.school).exists()

    def test_export_modal_denied_to_other_user(self):
        with self.login(self.intruder):
            response = self.get(
                "school_menu:export_modal", self.school.pk, Meal.Types.STANDARD
            )

        self.response_404(response)

    def test_export_modal_denied_to_anonymous(self):
        response = self.get(
            "school_menu:export_modal", self.school.pk, Meal.Types.STANDARD
        )

        self.response_302(response)

    def test_export_menu_denied_to_other_user(self):
        with self.login(self.intruder):
            response = self.get(
                "school_menu:export_menu",
                school_id=self.school.pk,
                season=SimpleMeal.Seasons.ESTIVO,
                meal_type=Meal.Types.STANDARD,
            )

        self.response_404(response)


class TestProposeSchoolMaintainerView(TestCase):
    def setUp(self):
        self.owner = self.make_user("owner@test.com")
        self.school = SchoolFactory(user=self.owner, seeking_maintainer=True)
        self.candidate = self.make_user("candidate@test.com")

    def test_anonymous_is_redirected_to_login(self):
        response = self.get("school_menu:propose_maintainer", slug=self.school.slug)

        self.response_302(response)
        assert "login" in response.url

    def test_get_renders_form(self):
        with self.login(self.candidate):
            response = self.get("school_menu:propose_maintainer", slug=self.school.slug)

        self.response_200(response)
        assertTemplateUsed(response, "school_menu/propose-maintainer.html")

    def test_get_has_noindex(self):
        with self.login(self.candidate):
            response = self.get("school_menu:propose_maintainer", slug=self.school.slug)

        self.assertContains(
            response, '<meta name="robots" content="noindex, nofollow">'
        )

    def test_post_creates_transfer_and_notifies_admin(self):
        with self.login(self.candidate):
            response = self.post(
                "school_menu:propose_maintainer",
                slug=self.school.slug,
                data={"message": "Mi piacerebbe aiutare"},
            )

        transfer = SchoolTransfer.objects.get(school=self.school)
        assert transfer.from_user == self.owner
        assert transfer.to_user == self.candidate
        assert transfer.status == SchoolTransfer.Status.REQUESTED
        self.assertRedirects(
            response, reverse("school_menu:school_menu", args=[self.school.slug])
        )
        messages = list(get_messages(response.wsgi_request))
        assert "Candidatura inviata con successo" in str(messages[0])

        assert len(mail.outbox) == 1
        notice = mail.outbox[0]
        assert notice.to == [settings.ADMIN_EMAIL]
        assert self.school.name in notice.subject
        assert notice.alternatives[0][1] == "text/html"
        assert self.candidate.email in notice.alternatives[0][0]
        assert "Mi piacerebbe aiutare" in notice.alternatives[0][0]

    @mock.patch("school_menu.views._send_html_email", side_effect=Exception("boom"))
    def test_post_mail_failure_does_not_prevent_request(self, mock_send_mail):
        with self.login(self.candidate):
            response = self.post(
                "school_menu:propose_maintainer",
                slug=self.school.slug,
                data={"message": ""},
            )

        assert SchoolTransfer.objects.filter(school=self.school).exists()
        self.response_302(response)

    def test_owner_cannot_propose_for_own_school(self):
        with self.login(self.owner):
            response = self.post(
                "school_menu:propose_maintainer",
                slug=self.school.slug,
                data={"message": ""},
            )

        assert not SchoolTransfer.objects.filter(school=self.school).exists()
        self.response_302(response)

    def test_duplicate_pending_request_is_rejected(self):
        SchoolTransferFactory(
            school=self.school, from_user=self.owner, to_user=self.candidate
        )

        with self.login(self.candidate):
            response = self.post(
                "school_menu:propose_maintainer",
                slug=self.school.slug,
                data={"message": ""},
            )

        assert SchoolTransfer.objects.filter(school=self.school).count() == 1
        self.response_302(response)


class TestSpecialDaysPartialView(TestCase):
    def test_lists_special_days_for_simple_school(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)
        meal = SpecialSimpleMealFactory(school=school, date=date(2026, 12, 8))

        with self.login(user):
            response = self.get("school_menu:special_days")

        self.response_200(response)
        assertTemplateUsed(response, "partials/_special_days.html")
        assert list(response.context["special_days"]) == [meal]
        assert response.context["can_add_special_day"] is True

    def test_disabled_message_for_annual_school(self):
        user = self.make_user()
        SchoolFactory(user=user, annual_menu=True)

        with self.login(user):
            response = self.get("school_menu:special_days")

        self.response_200(response)
        self.assertContains(response, "Menu Annuale")

    def test_hides_add_button_at_limit(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.DETAILED)
        for day in range(5):
            SpecialDetailedMealFactory(school=school, date=date(2026, 12, 1 + day))

        with self.login(user):
            response = self.get("school_menu:special_days")

        self.response_200(response)
        assert response.context["can_add_special_day"] is False
        self.assertContains(response, "Limite massimo")

    def test_requires_login(self):
        response = self.get("school_menu:special_days")

        self.response_302(response)


class TestSpecialDayCreateView(TestCase):
    def test_get_returns_form_for_simple_school(self):
        user = self.make_user()
        SchoolFactory(user=user, menu_type=School.Types.SIMPLE)

        with self.login(user):
            response = self.get("school_menu:special_day_create")

        self.response_200(response)
        assertTemplateUsed(response, "partials/_special_day_form.html")

    def test_post_creates_special_day_for_simple_school(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)

        with self.login(user):
            response = self.post(
                "school_menu:special_day_create",
                data={
                    "date": "2026-12-08",
                    "menu": "Pranzo di Natale",
                    "morning_snack": "Frutta",
                    "afternoon_snack": "Yogurt",
                },
            )

        self.response_200(response)
        assertTemplateUsed(response, "partials/_special_days.html")
        meal = school.specialsimplemeal_set.get()
        assert meal.menu == "Pranzo di Natale"
        school.refresh_from_db()
        assert school.has_special_days is True

    def test_post_creates_special_day_for_detailed_school(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.DETAILED)

        with self.login(user):
            response = self.post(
                "school_menu:special_day_create",
                data={
                    "date": "2026-12-08",
                    "first_course": "Pasta al forno",
                    "second_course": "Arrosto",
                    "side_dish": "Insalata",
                    "fruit": "Frutta",
                    "snack": "Yogurt",
                },
            )

        self.response_200(response)
        meal = school.specialdetailedmeal_set.get()
        assert meal.first_course == "Pasta al forno"

    def test_post_rejects_invalid_data(self):
        user = self.make_user()
        SchoolFactory(user=user, menu_type=School.Types.SIMPLE)

        with self.login(user):
            response = self.post("school_menu:special_day_create", data={})

        self.response_200(response)
        assertTemplateUsed(response, "partials/_special_day_form.html")
        assert response.context["form"].is_valid() is False

    def test_post_rejects_beyond_limit_even_without_bypassing_ui(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)
        for day in range(5):
            SpecialSimpleMealFactory(school=school, date=date(2026, 12, 1 + day))

        with self.login(user):
            response = self.post(
                "school_menu:special_day_create",
                data={
                    "date": "2026-12-20",
                    "menu": "Pranzo",
                    "morning_snack": "Frutta",
                    "afternoon_snack": "Yogurt",
                },
            )

        self.response_403(response)
        assert school.specialsimplemeal_set.count() == 5

    def test_post_rejects_for_annual_school(self):
        user = self.make_user()
        SchoolFactory(user=user, annual_menu=True)

        with self.login(user):
            response = self.post(
                "school_menu:special_day_create",
                data={
                    "date": "2026-12-20",
                    "menu": "Pranzo",
                    "morning_snack": "Frutta",
                    "afternoon_snack": "Yogurt",
                },
            )

        self.response_403(response)

    def test_requires_login(self):
        response = self.get("school_menu:special_day_create")

        self.response_302(response)


class TestSpecialDayDeleteView(TestCase):
    def test_delete_removes_special_day(self):
        user = self.make_user()
        school = SchoolFactory(user=user, menu_type=School.Types.SIMPLE)
        meal = SpecialSimpleMealFactory(school=school, date=date(2026, 12, 8))

        with self.login(user):
            response = self.delete("school_menu:special_day_delete", meal.pk)

        self.response_200(response)
        assertTemplateUsed(response, "partials/_special_days.html")
        assert not school.specialsimplemeal_set.filter(pk=meal.pk).exists()
        school.refresh_from_db()
        assert school.has_special_days is False

    def test_delete_denied_for_other_user(self):
        owner = self.make_user("owner@test.com")
        school = SchoolFactory(user=owner, menu_type=School.Types.SIMPLE)
        meal = SpecialSimpleMealFactory(school=school, date=date(2026, 12, 8))
        intruder = self.make_user("intruder@test.com")
        SchoolFactory(user=intruder, menu_type=School.Types.SIMPLE)

        with self.login(intruder):
            response = self.delete("school_menu:special_day_delete", meal.pk)

        self.response_404(response)
        assert school.specialsimplemeal_set.filter(pk=meal.pk).exists()

    def test_requires_login(self):
        response = self.delete("school_menu:special_day_delete", 1)

        self.response_302(response)


class TestClosuresPartialView(TestCase):
    def test_lists_closures(self):
        user = self.make_user()
        school = SchoolFactory(user=user)
        closure = SchoolClosureFactory(school=school, date=date(2026, 12, 8))

        with self.login(user):
            response = self.get("school_menu:closures")

        self.response_200(response)
        assertTemplateUsed(response, "partials/_closures.html")
        assert list(response.context["closures"]) == [closure]
        assert response.context["can_add_closure"] is True

    def test_hides_add_button_at_limit(self):
        user = self.make_user()
        school = SchoolFactory(user=user)
        for day in range(5):
            SchoolClosureFactory(school=school, date=date(2026, 12, 1 + day))
        for idx in range(2):
            SchoolClosureFactory(
                school=school,
                date=date(2026, 10 + idx, 1),
                end_date=date(2026, 10 + idx, 5),
            )

        with self.login(user):
            response = self.get("school_menu:closures")

        self.response_200(response)
        assert response.context["can_add_closure"] is False
        self.assertContains(response, "Limite massimo")

    def test_keeps_add_button_when_only_single_limit_reached(self):
        user = self.make_user()
        school = SchoolFactory(user=user)
        for day in range(5):
            SchoolClosureFactory(school=school, date=date(2026, 12, 1 + day))

        with self.login(user):
            response = self.get("school_menu:closures")

        self.response_200(response)
        assert response.context["can_add_single_closure"] is False
        assert response.context["can_add_period_closure"] is True
        assert response.context["can_add_closure"] is True

    def test_requires_login(self):
        response = self.get("school_menu:closures")

        self.response_302(response)


class TestClosureCreateView(TestCase):
    def test_get_returns_form(self):
        user = self.make_user()
        SchoolFactory(user=user)

        with self.login(user):
            response = self.get("school_menu:closure_create")

        self.response_200(response)
        assertTemplateUsed(response, "partials/_closure_form.html")

    def test_post_creates_closure(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            response = self.post(
                "school_menu:closure_create", data={"date": "2026-12-08"}
            )

        self.response_200(response)
        assertTemplateUsed(response, "partials/_closures.html")
        assertTemplateUsed(response, "partials/_toggle_messages_oob.html")
        self.assertContains(response, "aggiornata con successo")
        closure = school.schoolclosure_set.get()
        assert closure.date == date(2026, 12, 8)
        school.refresh_from_db()
        assert school.has_closures is True

    def test_post_rejects_invalid_data(self):
        user = self.make_user()
        SchoolFactory(user=user)

        with self.login(user):
            response = self.post("school_menu:closure_create", data={})

        self.response_200(response)
        assertTemplateUsed(response, "partials/_closure_form.html")
        assert response.context["form"].is_valid() is False

    def test_post_rejects_beyond_limit_even_without_bypassing_ui(self):
        user = self.make_user()
        school = SchoolFactory(user=user)
        for day in range(5):
            SchoolClosureFactory(school=school, date=date(2026, 12, 1 + day))

        with self.login(user):
            response = self.post(
                "school_menu:closure_create", data={"date": "2026-12-20"}
            )

        self.response_403(response)
        assert school.schoolclosure_set.count() == 5

    def test_post_creates_extended_closure_period(self):
        user = self.make_user()
        school = SchoolFactory(user=user)

        with self.login(user):
            response = self.post(
                "school_menu:closure_create",
                data={"date": "2026-12-23", "end_date": "2027-01-06"},
            )

        self.response_200(response)
        assertTemplateUsed(response, "partials/_closures.html")
        closure = school.schoolclosure_set.get()
        assert closure.date == date(2026, 12, 23)
        assert closure.end_date == date(2027, 1, 6)
        assert closure.is_period is True

    def test_post_rejects_beyond_period_limit(self):
        user = self.make_user()
        school = SchoolFactory(user=user)
        for idx in range(2):
            SchoolClosureFactory(
                school=school,
                date=date(2026, 10 + idx, 1),
                end_date=date(2026, 10 + idx, 5),
            )

        with self.login(user):
            response = self.post(
                "school_menu:closure_create",
                data={"date": "2026-12-23", "end_date": "2027-01-06"},
            )

        self.response_403(response)
        assert school.schoolclosure_set.filter(end_date__isnull=False).count() == 2

    def test_requires_login(self):
        response = self.get("school_menu:closure_create")

        self.response_302(response)


class TestClosureDeleteView(TestCase):
    def test_delete_removes_closure(self):
        user = self.make_user()
        school = SchoolFactory(user=user)
        closure = SchoolClosureFactory(school=school, date=date(2026, 12, 8))

        with self.login(user):
            response = self.delete("school_menu:closure_delete", closure.pk)

        self.response_200(response)
        assertTemplateUsed(response, "partials/_closures.html")
        assert not school.schoolclosure_set.filter(pk=closure.pk).exists()
        school.refresh_from_db()
        assert school.has_closures is False

    def test_delete_denied_for_other_user(self):
        owner = self.make_user("owner@test.com")
        school = SchoolFactory(user=owner)
        closure = SchoolClosureFactory(school=school, date=date(2026, 12, 8))
        intruder = self.make_user("intruder@test.com")
        SchoolFactory(user=intruder)

        with self.login(intruder):
            response = self.delete("school_menu:closure_delete", closure.pk)

        self.response_404(response)
        assert school.schoolclosure_set.filter(pk=closure.pk).exists()

    def test_requires_login(self):
        response = self.delete("school_menu:closure_delete", 1)

        self.response_302(response)
