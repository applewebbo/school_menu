import json
import logging
from datetime import date, datetime, timedelta
from functools import partial
from typing import Any, cast

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.files.uploadedfile import UploadedFile
from django.db import connection
from django.db.models import Q
from django.forms import modelformset_factory
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseNotFound,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.views.decorators.cache import cache_page
from django.views.decorators.http import require_http_methods
from tablib import Dataset
from tablib.exceptions import InvalidDimensions

from contacts.models import MenuReport
from notifications.tasks import _is_school_in_session
from school_menu.cache import (
    get_cached_or_query,
    invalidate_school_cache,
)
from school_menu.forms import (
    DetailedMealForm,
    SchoolClosureForm,
    SchoolForm,
    SimpleMealForm,
    SpecialDetailedMealForm,
    SpecialSimpleMealForm,
    UploadAnnualMenuForm,
    UploadMenuForm,
)
from school_menu.menu_import_views import stage_csv_rows
from school_menu.models import (
    MAX_SCHOOL_CLOSURE_PERIODS,
    MAX_SCHOOL_CLOSURES,
    MAX_SPECIAL_DAYS,
    AnnualMeal,
    DetailedMeal,
    Meal,
    MenuImportDraft,
    School,
    SchoolClosure,
    SchoolTransfer,
    SimpleMeal,
    SpecialDetailedMeal,
    SpecialSimpleMeal,
)
from school_menu.releases import RELEASES
from school_menu.resources import (
    AnnualMenuExportResource,
    DetailedMealExportResource,
    SimpleMealExportResource,
)
from school_menu.serializers import (
    AnnualMealSerializer,
    DetailedMealSerializer,
    SchoolSerializer,
    SimpleMealSerializer,
)
from school_menu.services import ai_quota
from school_menu.tasks import _send_html_email
from school_menu.utils import (
    build_types_menu,
    calculate_week,
    decode_csv_bytes,
    detect_csv_format,
    get_adjusted_year,
    get_alt_menu,
    get_closure,
    get_current_date,
    get_meals,
    get_meals_for_annual_menu,
    get_notifications_status,
    get_season,
    get_special_meal,
    get_target_date,
    get_user,
    validate_annual_dataset,
    validate_dataset,
)
from school_menu.utils.support import log_unexpected, support_hint

logger = logging.getLogger(__name__)

FAVORITE_SCHOOL_COOKIE = "favorite_school"
FAVORITE_SCHOOL_COOKIE_MAX_AGE = 60 * 60 * 24 * 365  # 1 year (#287)


def load_csv_dataset(file: UploadedFile) -> tuple[Dataset | None, str | None]:
    """
    Load and parse CSV file with error handling.

    The error is returned as text rather than as a response: the caller decides how to
    present it, because a file that cannot be parsed is also the moment the AI import is
    offered as a way out.

    Args:
        file: Uploaded file object

    Returns:
        tuple: (dataset, error_message) where:
            - dataset is the loaded Dataset object (or None if error)
            - error_message is the reason it could not be read (or None on success)
    """
    dataset = Dataset()
    try:
        content = decode_csv_bytes(file.read())
        # Detect CSV format (supports both comma and semicolon delimiters), so files
        # exported from Numbers, Excel and other tools all load.
        delimiter, quotechar = detect_csv_format(content)
        dataset.load(content, format="csv", delimiter=delimiter, quotechar=quotechar)
        return dataset, None
    except UnicodeDecodeError:
        # Nothing technical to say here: the user just needs to re-save the file.
        return None, (
            "Non è stato possibile leggere i caratteri del file. Salvalo di nuovo dal "
            "tuo foglio di calcolo scegliendo il formato CSV UTF-8."
        )
    except InvalidDimensions:
        return None, (
            "Il file CSV non è valido. Impossibile riconoscere il formato "
            "(virgola o punto e virgola). Verifica che tutte le righe abbiano lo "
            "stesso numero di colonne."
        )
    except ValueError as e:
        # ValueError often indicates quote-related parsing errors
        error_str = str(e).lower()
        if "quote" in error_str or "delimiter" in error_str:
            return None, (
                "Il file CSV contiene virgolette o delimitatori non validi. Verifica "
                "che tutte le virgolette siano chiuse correttamente."
            )
        code = log_unexpected(logger, "CSV upload could not be parsed")
        return None, f"Il file CSV non è valido. {support_hint(code)}"
    except Exception:
        code = log_unexpected(logger, "CSV upload failed unexpectedly")
        return None, (
            "Errore durante la lettura del file CSV. Verifica il formato del file. "
            f"{support_hint(code)}"
        )


def offer_ai_import(
    request: HttpRequest,
    school: School,
    file: UploadedFile,
    *,
    form: Any,
    active_menu: str,
    season: Any = None,
    error_message: str = "",
) -> HttpResponse:
    """
    Keep the file the user already uploaded and propose the AI as a way forward.

    Re-uploading is the friction this feature exists to remove, so the file is stored on
    a draft and the user only has to click. With the AI unavailable the same template
    simply reports the error, exactly as before.
    """
    context = {
        "form": form,
        "school": school,
        "active_menu": active_menu,
        "error_message": error_message,
    }
    if settings.AI_MENU_IMPORT_ENABLED:
        # One offer at a time per school, otherwise every failed attempt leaves another
        # uploaded file behind.
        MenuImportDraft.objects.filter(
            school=school, status=MenuImportDraft.Status.OFFERED
        ).delete()
        draft = MenuImportDraft.objects.create(
            school=school,
            user=request.user,
            source=MenuImportDraft.Sources.AI,
            kind=MenuImportDraft.kind_from_school(school),
            meal_type=active_menu,
            season=season or None,
            source_filename=file.name,
            source_size=file.size,
        )
        file.seek(0)
        draft.source_file.save(file.name, file, save=True)
        context["ai_draft"] = draft
        context["ai_remaining"] = ai_quota.remaining(request.user)
    return TemplateResponse(request, "upload-menu.html", context)


def get_school_menu_context(school: School, meal_type: str = "S") -> dict[str, Any]:
    """
    Build common context for school menu display.

    Args:
        school: School object
        meal_type: Meal type code (default "S" for Standard)

    Returns:
        dict: Context dictionary with school menu data
    """
    display_school = school.get_display_school()
    current_week, adjusted_day = get_current_date()
    bias = display_school.week_bias
    adjusted_week = calculate_week(current_week, bias)
    season = get_season(display_school)
    alt_menu = get_alt_menu(display_school.user)

    if display_school.annual_menu:
        weekly_meals, meals_for_today = get_meals_for_annual_menu(display_school)
        types_menu = build_types_menu(weekly_meals, display_school)
    else:
        weekly_meals, meals_for_today = get_meals(
            display_school, season, adjusted_week, adjusted_day
        )
        types_menu = build_types_menu(
            weekly_meals, display_school, adjusted_week, season
        )

    # Filter meals by type using list comprehension (weekly_meals is a list, not QuerySet)
    weekly_meals = [m for m in weekly_meals if m.type == meal_type]

    # A closure overrides everything (menu and alt types alike): the school is
    # simply closed, regardless of menu_type/annual_menu (#333).
    is_closed = False
    if display_school.has_closures:
        is_closed = get_closure(display_school, get_target_date())

    # A special day only ever has a Standard meal, so it overrides the
    # requested meal_type outright: alternate types are not selectable on a
    # special day (#317 follow-up).
    special_meal = None
    if (
        not is_closed
        and not display_school.annual_menu
        and display_school.has_special_days
    ):
        special_meal = get_special_meal(display_school, get_target_date())

    if is_closed:
        meal_for_today = None
        types_menu = {}
    elif special_meal is not None:
        meal_for_today = special_meal
        types_menu = {}
    else:
        # Get today's meal for the selected type
        try:
            meal_for_today = next(m for m in meals_for_today if m.type == meal_type)
        except StopIteration:
            meal_for_today = None

    year = get_adjusted_year()

    return {
        "school": school,
        "display_school": display_school,
        "meal": meal_for_today,
        "weekly_meals": weekly_meals,
        "week": adjusted_week,
        "day": adjusted_day,
        "year": year,
        "alt_menu": alt_menu,
        "types_menu": types_menu,
        "is_special_day": special_meal is not None,
        "is_closed": is_closed,
    }


def get_visitor_favorite_slug(request: HttpRequest) -> str | None:
    """The current visitor's favorite school slug, DB-backed when authenticated, cookie otherwise."""
    if request.user.is_authenticated:
        favorite = request.user.favorite_school
        return favorite.slug if favorite else None
    return request.COOKIES.get(FAVORITE_SCHOOL_COOKIE)


def get_own_school_id(request: HttpRequest) -> int | None:
    """The authenticated visitor's own school id, or None (anonymous, or no school yet)."""
    if request.user.is_authenticated and hasattr(request.user, "school"):
        return request.user.school.id
    return None


def get_favorite_context(request: HttpRequest, school: School) -> dict[str, Any]:
    """
    Whether `school` can be favorited by the current visitor, and whether it already is.

    Authenticated users favorite in the DB (`user.favorite_school`) and can never favorite
    their own school; anonymous visitors favorite via the `favorite_school` cookie (#287).
    """
    if request.user.is_authenticated:
        if school.user_id == request.user.id:
            return {"can_favorite": False}
        return {
            "can_favorite": True,
            "is_favorite": request.user.favorite_school_id == school.id,
        }
    return {
        "can_favorite": True,
        "is_favorite": request.COOKIES.get(FAVORITE_SCHOOL_COOKIE) == school.slug,
    }


def apply_home_context(
    request: HttpRequest, school: School, context: dict[str, Any]
) -> None:
    """
    Attach the home "own ⇄ favorite" switch and heart flags to a menu context, in place.

    Shared by the home page and the day/week swap endpoint (when reached from home), so the
    header stays consistent while browsing (#287).
    """
    context.update(get_favorite_context(request, school))
    context["home"] = True
    context["show_switch"] = bool(
        request.user.is_authenticated and request.user.favorite_school_id
    )
    context["home_switch_target"] = (
        "favorite" if school.user_id == request.user.pk else "own"
    )
    context["show_school_header"] = (
        request.user.is_authenticated
        or context.get("can_favorite", False)
        or context["show_switch"]
    )


def index(request: HttpRequest) -> HttpResponse:
    """
    Display homepage with the visitor's school menu.

    Authenticated users see their own school (redirected to settings if none is configured
    yet), with a switch to their favorite school if one is set. Anonymous visitors see the
    usual welcome/search block, unless a `favorite_school` cookie points to a published
    school, in which case its menu is shown instead (#287).
    """
    context = {}
    if request.user.is_authenticated:
        try:
            school = School.objects.get(user=request.user)
        except School.DoesNotExist:
            return redirect(reverse("school_menu:settings"))
        if not _is_school_in_session(school, datetime.now()):
            context = {
                "not_in_session": True,
                "start_day": school.start_day,
                "start_month": school.start_month,
                "school": school,
            }
        else:
            context = get_school_menu_context(school, meal_type="S")
        apply_home_context(request, school, context)
        return render(request, "index.html", context)

    favorite_slug = request.COOKIES.get(FAVORITE_SCHOOL_COOKIE)
    if favorite_slug:
        school = School.objects.filter(slug=favorite_slug, is_published=True).first()
        if school is None:
            response = render(request, "index.html", context)
            response.delete_cookie(FAVORITE_SCHOOL_COOKIE)
            return response
        if not _is_school_in_session(school, datetime.now()):
            context = {
                "not_in_session": True,
                "start_day": school.start_day,
                "start_month": school.start_month,
                "school": school,
            }
        else:
            context = get_school_menu_context(school, meal_type="S")
        apply_home_context(request, school, context)

    return render(request, "index.html", context)


def releases(request: HttpRequest) -> HttpResponse:
    """Plain-language changelog for non-technical users, newest release first."""
    return render(request, "pages/releases.html", {"releases": RELEASES})


def build_school_structured_data(request: HttpRequest, school: School) -> str:
    """
    Build a JSON-LD EducationalOrganization block for the school menu page (#271).
    Escaped like Django's json_script so it's safe to inline in a <script> tag.
    """
    data = {
        "@context": "https://schema.org",
        "@type": "EducationalOrganization",
        "name": school.name,
        "url": request.build_absolute_uri(school.get_absolute_url()),
        "address": {
            "@type": "PostalAddress",
            "addressLocality": school.city,
            "addressCountry": "IT",
        },
    }
    escaped = json.dumps(data, ensure_ascii=False).translate(
        {ord(">"): "\\u003e", ord("<"): "\\u003c", ord("&"): "\\u0026"}
    )
    return mark_safe(escaped)  # nosec B308 B703


def school_menu(request: HttpRequest, slug: str, meal_type: str = "S") -> HttpResponse:
    """Return school menu for the given school"""
    school = get_object_or_404(
        School.objects.select_related("user", "mirror_from", "mirror_from__user"),
        slug=slug,
    )
    pk = request.session.get("anon_notification_pk")
    notifications_status = get_notifications_status(pk, school)
    if not school.is_published:
        return render(request, "school-menu.html", {"not_published": True})
    # Empty/test schools with no menu content ever uploaded are kept out of
    # search results, even when reachable outside the sitemap (#331).
    display_school = school.get_display_school()
    no_meals = not display_school.has_meals()
    # A mirroring school renders the same content as its source school, so
    # canonicalize to the source URL to avoid duplicate-content pages (#332).
    canonical_url = request.build_absolute_uri(display_school.get_absolute_url())
    if not _is_school_in_session(school, datetime.now()):
        context = {
            "not_in_session": True,
            "no_meals": no_meals,
            "canonical_url": canonical_url,
            "start_day": school.start_day,
            "start_month": school.start_month,
            "school": school,
            "structured_data": build_school_structured_data(request, school),
        }
        return render(request, "school-menu.html", context)
    context = get_school_menu_context(school, meal_type)
    context["no_meals"] = no_meals
    context["canonical_url"] = canonical_url
    context["notifications_status"] = notifications_status
    context["structured_data"] = build_school_structured_data(request, school)
    context.update(get_favorite_context(request, school))
    context["show_school_header"] = context.get("can_favorite", False)
    return render(request, "school-menu.html", context)


@login_required
def propose_school_maintainer(request: HttpRequest, slug: str) -> HttpResponse:
    """
    Let a logged-in user propose themselves as the new maintainer of a school that
    flagged itself as `seeking_maintainer` (#291). This never touches `School.user`
    directly: it only records a `SchoolTransfer` request for an admin to review and
    confirm from the dedicated "Trasferimenti" admin section.
    """
    school = get_object_or_404(School.objects.select_related("user"), slug=slug)

    if request.user == school.user:
        messages.error(request, "Non puoi proporti per la tua stessa scuola.")
        return redirect("school_menu:school_menu", school.slug)

    if SchoolTransfer.objects.filter(
        school=school, to_user=request.user, status=SchoolTransfer.Status.REQUESTED
    ).exists():
        messages.error(request, "Hai già una richiesta in corso per questa scuola.")
        return redirect("school_menu:school_menu", school.slug)

    if request.method == "POST":
        message = request.POST.get("message", "")
        SchoolTransfer.objects.create(
            school=school,
            from_user=school.user,
            to_user=request.user,
            message=message,
        )
        try:
            _send_html_email(
                settings.ADMIN_EMAIL,
                subject=f"Candidatura responsabile per {school.name} su menuscolastico.it",
                template="school_menu/emails/maintainer_candidacy.html",
                context={
                    "school": school,
                    "candidate": request.user,
                    "message": message,
                },
            )
        except Exception as e:
            logger.error(
                f"Failed to send maintainer interest notification for {school.name}: {e}"
            )
        messages.add_message(
            request, messages.SUCCESS, "Candidatura inviata con successo"
        )
        return redirect("school_menu:school_menu", school.slug)

    context = {"school": school}
    return render(request, "school_menu/propose-maintainer.html", context)


@require_http_methods(["POST"])
def toggle_favorite_school(request: HttpRequest, slug: str) -> HttpResponse:
    """
    Toggle `slug` as the visitor's favorite school (DB for authenticated users, cookie for
    anonymous ones). Selecting a new favorite replaces any previous one (#287).
    """
    school = get_object_or_404(School, slug=slug)

    if request.user.is_authenticated:
        if school.user_id == request.user.id:
            return HttpResponseForbidden()
        user = request.user
        if user.favorite_school_id == school.pk:
            user.favorite_school = None
        else:
            user.favorite_school = school
        user.save(update_fields=["favorite_school"])
        is_favorite = user.favorite_school_id == school.pk
        return render(
            request,
            "partials/_favorite_heart.html",
            {"school": school, "is_favorite": is_favorite},
        )

    is_favorite = request.COOKIES.get(FAVORITE_SCHOOL_COOKIE) != school.slug
    response = render(
        request,
        "partials/_favorite_heart.html",
        {"school": school, "is_favorite": is_favorite},
    )
    if is_favorite:
        response.set_cookie(
            FAVORITE_SCHOOL_COOKIE,
            school.slug,
            max_age=FAVORITE_SCHOOL_COOKIE_MAX_AGE,
            samesite="Lax",
            secure=settings.SESSION_COOKIE_SECURE,
        )
    else:
        response.delete_cookie(FAVORITE_SCHOOL_COOKIE)
    return response


@login_required
@require_http_methods(["GET"])
def switch_home_school(request: HttpRequest, target: str) -> HttpResponse:
    """
    Swap the home page between the authenticated user's own school and their favorite.

    404s if there is no own school, or if switching to a favorite that isn't set (deleting
    a favorited school clears it via `on_delete=SET_NULL`, so this also guards against a
    stale reference) (#287).
    """
    try:
        own_school = School.objects.get(user=request.user)
    except School.DoesNotExist:
        return HttpResponseNotFound()

    if target == "favorite":
        school = request.user.favorite_school
        if school is None:
            return HttpResponseNotFound()
    else:
        school = own_school

    context = get_school_menu_context(school, meal_type="S")
    apply_home_context(request, school, context)
    return render(request, "partials/_menu.html", context)


def get_menu(
    request: HttpRequest, school_id: int, week: int, day: int, meal_type: str
) -> HttpResponse:
    """get menu for the given school, day, week and type"""
    school = get_object_or_404(
        School.objects.select_related("user", "mirror_from", "mirror_from__user"),
        pk=school_id,
    )
    display_school = school.get_display_school()
    pk = request.session.get("anon_notification_pk")
    notifications_status = get_notifications_status(pk, school)
    season = get_season(display_school)
    year = get_adjusted_year()
    alt_menu = get_alt_menu(display_school.user)
    if display_school.annual_menu:
        weekly_meals, meals_for_today = get_meals_for_annual_menu(display_school)
        types_menu = build_types_menu(weekly_meals, display_school)
    else:
        weekly_meals, meals_for_today = get_meals(display_school, season, week, day)
        types_menu = build_types_menu(weekly_meals, display_school, week, season)

    # Filter meals by type using list comprehension (weekly_meals is a list, not QuerySet)
    weekly_meals = [m for m in weekly_meals if m.type == meal_type]

    # The special-day override only applies when the requested (week, day) is
    # today's real slot — a day-switch to another weekday falls back to the
    # regular rotation. Once it applies, it overrides the requested meal_type
    # outright: a special day only ever has a Standard meal, so alternate
    # types are not selectable on a special day (#317 follow-up).
    current_iso_week, current_day = get_current_date()
    current_week = calculate_week(current_iso_week, display_school.week_bias)
    is_today = week == current_week and day == current_day

    # Check closure for the calendar date corresponding to the requested day
    # in the current week so multi-day closure periods apply when switching
    # weekdays (#338).
    is_closed = False
    if week == current_week and display_school.has_closures:
        slot_date = get_target_date() + timedelta(days=day - current_day)
        is_closed = get_closure(display_school, slot_date)

    special_meal = None
    if (
        is_today
        and not is_closed
        and not display_school.annual_menu
        and display_school.has_special_days
    ):
        special_meal = get_special_meal(display_school, get_target_date())

    if is_closed:
        meal_for_today = None
        types_menu = {}
    elif special_meal is not None:
        meal_for_today = special_meal
        types_menu = {}
    else:
        # Get meal for the specified day and type
        try:
            meal_for_today = next(m for m in weekly_meals if m.day == day)
        except StopIteration:
            meal_for_today = None

    context = {
        "school": school,
        "display_school": display_school,
        "meal": meal_for_today,
        "weekly_meals": weekly_meals,
        "week": week,
        "day": day,
        "type": meal_type,
        "year": year,
        "alt_menu": alt_menu,
        "types_menu": types_menu,
        "notifications_status": notifications_status,
        "is_special_day": special_meal is not None,
        "is_closed": is_closed,
    }
    if request.GET.get("home") == "1":
        apply_home_context(request, school, context)
    else:
        context.update(get_favorite_context(request, school))
        context["show_school_header"] = context.get("can_favorite", False)
    return render(request, "partials/_menu.html", context)


@require_http_methods(["GET"])
@cache_page(86400, key_prefix="schools_json")
def get_schools_json_list(request: HttpRequest) -> JsonResponse:
    """Return JSON list of all published schools."""
    schools = School.objects.filter(is_published=True)
    serializer = SchoolSerializer(schools, many=True)
    response = JsonResponse(serializer.data, safe=False)

    # Deprecation headers
    response["X-API-Deprecated"] = "true"
    response["Deprecation"] = 'version="v1"'
    response["Warning"] = '299 - "Endpoint deprecato. Usare /api/v1/schools/"'

    return response


@require_http_methods(["GET"])
@cache_page(86400, key_prefix="json_api")
def get_school_json_menu(request: HttpRequest, slug: str) -> JsonResponse:
    """Return JSON menu data for a specific school."""
    school = get_object_or_404(School, slug=slug)
    current_week, adjusted_day = get_current_date()
    bias = school.week_bias
    adjusted_week = calculate_week(current_week, bias)
    season = get_season(school)
    if school.annual_menu:
        weekly_meals, meals_for_today = get_meals_for_annual_menu(school)
        serializer = AnnualMealSerializer(weekly_meals, many=True)
    else:
        if school.menu_type == School.Types.SIMPLE:
            weekly_meals = list(
                SimpleMeal.objects.filter(
                    school=school, week=adjusted_week, season=season
                ).order_by("day")
            )
            serializer = SimpleMealSerializer(weekly_meals, many=True)
        else:
            weekly_meals = list(
                DetailedMeal.objects.filter(
                    school=school, week=adjusted_week, season=season
                ).order_by("day")
            )
            serializer = DetailedMealSerializer(weekly_meals, many=True)
    meals = list(serializer.data)
    data = {"current_day": adjusted_day, "meals": meals}
    response = JsonResponse(data, safe=False)

    # Deprecation headers
    response["X-API-Deprecated"] = "true"
    response["Deprecation"] = 'version="v1"'
    response["Warning"] = f'299 - "Endpoint deprecato. Usare /api/v1/menu/{slug}/"'

    return response


@login_required
def settings_view(request: HttpRequest) -> HttpResponse:
    """
    Get the settings page of the caller.

    The account is never taken from the URL: an identifier that must always equal the
    session user is an invitation to read someone else's page, which is exactly what
    happened here (#245).
    """
    user, alt_menu = get_user(request.user.pk)
    active_menu = request.session.get("active_menu", "S")
    menu_label_dict = dict(Meal.Types.choices)
    menu_label = menu_label_dict.get(active_menu)
    report_count = MenuReport.objects.filter(receiver=user).count()
    context = {
        "user": user,
        "alt_menu": alt_menu,
        "menu_label": menu_label,
        "active_menu": active_menu,
        "report_count": report_count,
    }
    if hasattr(user, "school"):
        context.update(_special_days_context(user.school))
        context.update(_closures_context(user.school))
    return render(request, "settings.html", context)


@login_required
def menu_report_count(request: HttpRequest) -> HttpResponse:
    """Return partial with menu report count for authenticated user."""
    User = get_user_model()
    user = request.user
    assert isinstance(user, User)  # login_required guarantees this
    report_count = MenuReport.objects.filter(receiver=user).count()
    return render(
        request,
        "partials/_settings_account.html#menu_report",
        {"report_count": report_count},
    )


@login_required
def menu_settings_partial(request: HttpRequest) -> HttpResponse:
    """Get the menu partial of the settings page when reloaded after a change via htmx"""
    user, alt_menu = get_user(request.user.pk)
    active_menu = request.GET.get("active_menu", "S")
    request.session["active_menu"] = active_menu
    menu_label_dict = dict(Meal.Types.choices)
    menu_label = menu_label_dict.get(active_menu)
    context = {
        "user": user,
        "alt_menu": alt_menu,
        "menu_label": menu_label,
        "active_menu": active_menu,
    }
    if hasattr(user, "school"):
        context.update(_special_days_context(user.school))
        context.update(_closures_context(user.school))
    return render(request, "settings.html#menu", context)


def _special_meal_model_and_form(school: School) -> tuple[type, type]:
    """The special-day model/form pair matching the school's menu type (#317)."""
    if school.menu_type == School.Types.SIMPLE:
        return SpecialSimpleMeal, SpecialSimpleMealForm
    return SpecialDetailedMeal, SpecialDetailedMealForm


def _render_with_school_updated_toast(
    request: HttpRequest,
    school: School,
    template_name: str,
    context: dict[str, Any],
) -> HttpResponse:
    """Flush all caches for `school`, queue the standard 'aggiornata con successo'
    toast, and append the OOB #messages swap to the rendered partial (#338)."""
    invalidate_school_cache(school.id, school.slug)
    messages.add_message(
        request,
        messages.SUCCESS,
        format_html("<strong>{}</strong> aggiornata con successo", school.name),
    )
    partial_html = render_to_string(template_name, context, request=request)
    messages_html = render_to_string(
        "partials/_toggle_messages_oob.html", request=request
    )
    return HttpResponse(partial_html + messages_html)


def _special_days_context(school: School) -> dict[str, Any]:
    model, _ = _special_meal_model_and_form(school)
    special_days = model.objects.filter(school=school)
    return {
        "school": school,
        "special_days": special_days,
        "can_add_special_day": special_days.count() < MAX_SPECIAL_DAYS,
    }


@login_required
def special_days_partial(request: HttpRequest) -> HttpResponse:
    """Render the "Giorni Speciali" settings section (#317)."""
    school = get_object_or_404(School, user=request.user)
    return render(request, "partials/_special_days.html", _special_days_context(school))


@login_required
def special_day_create(request: HttpRequest) -> HttpResponse:
    """Add a special day to the authenticated user's school, via a modal form (#317)."""
    school = get_object_or_404(School, user=request.user)
    model, form_class = _special_meal_model_and_form(school)
    if request.method == "POST":
        # Blocks a direct POST past the "+" button, which the template already
        # hides once the limit is reached.
        if (
            school.annual_menu
            or model.objects.filter(school=school).count() >= MAX_SPECIAL_DAYS
        ):
            return HttpResponseForbidden()
        form = form_class(request.POST, school=school)
        if form.is_valid():
            form.save()
            # The form targets #dialog (it's rendered inside the modal), so the
            # refreshed list is sent back as an out-of-band swap for the
            # #special_days section outside it, and the modal itself is closed
            # via the HX-Trigger (#317).
            context = {**_special_days_context(school), "oob": True}
            response = _render_with_school_updated_toast(
                request, school, "partials/_special_days.html", context
            )
            response["HX-Trigger"] = "hide-modal"
            return response
    else:
        form = form_class(school=school)
    return render(
        request, "partials/_special_day_form.html", {"form": form, "school": school}
    )


@login_required
@require_http_methods(["DELETE"])
def special_day_delete(request: HttpRequest, pk: int) -> HttpResponse:
    """Delete a special day of the authenticated user's school (#317)."""
    school = get_object_or_404(School, user=request.user)
    model, _ = _special_meal_model_and_form(school)
    special_day = get_object_or_404(model, pk=pk, school=school)
    special_day.delete()
    return _render_with_school_updated_toast(
        request, school, "partials/_special_days.html", _special_days_context(school)
    )


def _closures_context(school: School) -> dict[str, Any]:
    closures = list(SchoolClosure.objects.filter(school=school))
    period_count = sum(1 for c in closures if c.is_period)
    single_count = len(closures) - period_count
    can_add_single = single_count < MAX_SCHOOL_CLOSURES
    can_add_period = period_count < MAX_SCHOOL_CLOSURE_PERIODS
    return {
        "school": school,
        "closures": closures,
        "single_closures_count": single_count,
        "period_closures_count": period_count,
        "max_single_closures": MAX_SCHOOL_CLOSURES,
        "max_period_closures": MAX_SCHOOL_CLOSURE_PERIODS,
        "can_add_single_closure": can_add_single,
        "can_add_period_closure": can_add_period,
        "can_add_closure": can_add_single or can_add_period,
    }


@login_required
def closures_partial(request: HttpRequest) -> HttpResponse:
    """Render the "Chiusure Straordinarie" settings section (#333)."""
    school = get_object_or_404(School, user=request.user)
    return render(request, "partials/_closures.html", _closures_context(school))


@login_required
def closure_create(request: HttpRequest) -> HttpResponse:
    """Add a closure day or period to the authenticated user's school (#333, #336)."""
    school = get_object_or_404(School, user=request.user)
    if request.method == "POST":
        # Blocks a direct POST past the "+" button when the corresponding limit is reached.
        end_date_raw = request.POST.get("end_date", "").strip()
        date_raw = request.POST.get("date", "").strip()
        is_period = bool(end_date_raw) and end_date_raw != date_raw
        if is_period:
            if (
                SchoolClosure.objects.filter(
                    school=school, end_date__isnull=False
                ).count()
                >= MAX_SCHOOL_CLOSURE_PERIODS
            ):
                return HttpResponseForbidden()
        elif (
            SchoolClosure.objects.filter(school=school, end_date__isnull=True).count()
            >= MAX_SCHOOL_CLOSURES
        ):
            return HttpResponseForbidden()
        form = SchoolClosureForm(request.POST, school=school)
        if form.is_valid():
            form.save()
            context = {**_closures_context(school), "oob": True}
            response = _render_with_school_updated_toast(
                request, school, "partials/_closures.html", context
            )
            response["HX-Trigger"] = "hide-modal"
            return response
    else:
        form = SchoolClosureForm(school=school)
    return render(
        request, "partials/_closure_form.html", {"form": form, "school": school}
    )


@login_required
@require_http_methods(["DELETE"])
def closure_delete(request: HttpRequest, pk: int) -> HttpResponse:
    """Delete a closure of the authenticated user's school (#333)."""
    school = get_object_or_404(School, user=request.user)
    closure = get_object_or_404(SchoolClosure, pk=pk, school=school)
    closure.delete()
    return _render_with_school_updated_toast(
        request, school, "partials/_closures.html", _closures_context(school)
    )


@login_required
def school_settings_partial(request: HttpRequest) -> HttpResponse:
    """Return school settings partial for htmx reload."""
    user = request.user
    return render(request, "settings.html#school", {"user": user})


@login_required
def school_view(request: HttpRequest) -> HttpResponse:
    """Display school detail view for authenticated user's school."""
    user = request.user
    school = get_object_or_404(School, user=user)
    context = {"school": school}
    return render(request, "settings.html#school", context)


@login_required
def school_create(request: HttpRequest) -> HttpResponse:
    """Create new school for authenticated user via htmx form."""
    if request.method == "POST":
        form = SchoolForm(request.POST)
        if form.is_valid():
            school = form.save(commit=False)
            school.user = request.user
            school.start_day = form.cleaned_data["start_date"].day
            school.start_month = form.cleaned_data["start_date"].month
            school.end_day = form.cleaned_data["end_date"].day
            school.end_month = form.cleaned_data["end_date"].month
            school.save()

            # Audit log school creation  # pragma: no cover
            request.audit_log(
                action="SCHOOL_CREATE",
                model_name="School",
                object_id=school.id,
                object_repr=str(school),
                changes={"created": True},
            )

            messages.add_message(
                request,
                messages.SUCCESS,
                f"<strong>{school.name}</strong> creata con successo",
            )
            school_html = render_to_string(
                "settings.html#school", {"user": request.user}, request=request
            )
            messages_html = render_to_string(
                "partials/_toggle_messages_oob.html", request=request
            )
            response = HttpResponse(school_html + messages_html)
            response["HX-Trigger"] = "menuModified"
            return response
    else:
        current_year = date.today().year
        initial_data = {
            "start_date": date(current_year, 9, 10),
            "end_date": date(current_year + 1, 6, 10),
        }
        form = SchoolForm(initial=initial_data)

    context = {"form": form, "create": True}
    return render(request, "partials/school.html", context)


@login_required
def school_update(request: HttpRequest) -> HttpResponse:
    """Update authenticated user's school via htmx form."""
    user = request.user
    school = get_object_or_404(School, user=user)
    if request.method == "POST":
        form = SchoolForm(request.POST, instance=school)
        if form.is_valid():
            # Track changes before saving  # pragma: no cover
            if form.has_changed():  # pragma: no cover
                changes = {
                    field: {
                        "old": str(form.initial.get(field)),
                        "new": str(form.cleaned_data[field]),
                    }
                    for field in form.changed_data
                }
            else:  # pragma: no cover
                changes = None

            school = form.save(commit=False)
            school.start_day = form.cleaned_data["start_date"].day
            school.start_month = form.cleaned_data["start_date"].month
            school.end_day = form.cleaned_data["end_date"].day
            school.end_month = form.cleaned_data["end_date"].month
            school.save()

            # Audit log school update if there were changes  # pragma: no cover
            if changes:  # pragma: no cover
                request.audit_log(
                    action="SCHOOL_UPDATE",
                    model_name="School",
                    object_id=school.id,
                    object_repr=str(school),
                    changes=changes,
                )

            messages.add_message(
                request,
                messages.SUCCESS,
                f"<strong>{school.name}</strong> aggiornata con successo",
            )
            request.session["active_menu"] = "S"
            school_html = render_to_string(
                "settings.html#school", {"user": user}, request=request
            )
            messages_html = render_to_string(
                "partials/_toggle_messages_oob.html", request=request
            )
            return HttpResponse(school_html + messages_html)
    else:
        today = date.today()
        if today.month < school.end_month or (
            today.month == school.end_month and today.day <= school.end_day
        ):
            start_year = today.year - 1
            end_year = today.year
        else:
            start_year = today.year
            end_year = today.year + 1

        initial_data = {
            "start_date": date(start_year, school.start_month, school.start_day),
            "end_date": date(end_year, school.end_month, school.end_day),
        }
        form = SchoolForm(instance=school, initial=initial_data)

    context = {"form": form}
    return render(request, "partials/school.html", context)


def school_list(request: HttpRequest) -> HttpResponse:
    """Return list of all published schools with cached queryset."""
    cache_key = "school_list_queryset"

    def get_schools():
        return list(School.objects.exclude(is_published=False).order_by("name"))

    schools = get_cached_or_query(cache_key, get_schools, timeout=86400)
    context = {
        "schools": schools,
        "show_favorites": True,
        "favorite_slug": get_visitor_favorite_slug(request),
        "own_school_id": get_own_school_id(request),
    }
    return TemplateResponse(request, "school-list.html", context)


@login_required
def upload_menu(request: HttpRequest, school_id: int, meal_type: str) -> HttpResponse:
    """Upload weekly menu CSV file for school."""
    school = get_object_or_404(School, pk=school_id, user=request.user)
    menu_type = school.menu_type
    active_menu = meal_type
    if request.method == "POST":
        form = UploadMenuForm(request.POST, request.FILES)
        if form.is_valid():
            file = cast(UploadedFile, request.FILES["file"])
            season = form.cleaned_data["season"]

            offer = partial(
                offer_ai_import,
                request,
                school,
                file,
                form=form,
                active_menu=active_menu,
                season=season,
            )
            if not file.name.lower().endswith(".csv"):
                # Nothing to validate: this format exists only because the AI can read it.
                return offer()
            # Load CSV dataset with error handling
            dataset, error_message = load_csv_dataset(file)
            if error_message:
                return offer(error_message=error_message)
            # Validate and filter dataset (removes unnamed and extra columns)
            # This allows CSVs with trailing commas or additional columns to work correctly
            validates, message, filtered_dataset = validate_dataset(dataset, menu_type)
            if not validates:
                return offer(error_message=message)
            # Nothing is written yet: the user checks and corrects the rows first (#254).
            return stage_csv_rows(
                request,
                school,
                file,
                filtered_dataset,
                kind=MenuImportDraft.weekly_kind(menu_type),
                meal_type=meal_type,
                season=season,
            )
        context = {"form": form, "school": school, "active_menu": active_menu}
        return TemplateResponse(request, "upload-menu.html", context)
    else:
        form = UploadMenuForm()
    context = {"form": form, "school": school, "active_menu": active_menu}
    return TemplateResponse(request, "upload-menu.html", context)


@login_required
def upload_annual_menu(
    request: HttpRequest, school_id: int, meal_type: str
) -> HttpResponse:
    """Upload annual menu CSV file for school."""
    school = get_object_or_404(School, pk=school_id, user=request.user)
    active_menu = meal_type
    if request.method == "POST":
        form = UploadAnnualMenuForm(request.POST, request.FILES)
        if form.is_valid():
            file = cast(UploadedFile, request.FILES["file"])

            offer = partial(
                offer_ai_import,
                request,
                school,
                file,
                form=form,
                active_menu=active_menu,
            )
            if not file.name.lower().endswith(".csv"):
                # Nothing to validate: this format exists only because the AI can read it.
                return offer()
            # Load CSV dataset with error handling
            dataset, error_message = load_csv_dataset(file)
            if error_message:
                return offer(error_message=error_message)
            # Validate and filter dataset (removes unnamed and extra columns)
            # This allows CSVs with trailing commas or additional columns to work correctly
            validates, message, filtered_dataset = validate_annual_dataset(dataset)
            if not validates:
                return offer(error_message=message)
            # Nothing is written yet: the user checks and corrects the rows first (#254).
            return stage_csv_rows(
                request,
                school,
                file,
                filtered_dataset,
                kind=MenuImportDraft.Kinds.ANNUAL,
                meal_type=meal_type,
            )
        context = {"form": form, "school": school, "active_menu": active_menu}
        return TemplateResponse(request, "upload-menu.html", context)
    else:
        form = UploadAnnualMenuForm()
    context = {"form": form, "school": school, "active_menu": active_menu}
    return TemplateResponse(request, "upload-menu.html", context)


@login_required
def create_weekly_menu(
    request: HttpRequest, school_id: int, week: int, season: str, meal_type: str
) -> HttpResponse:
    """Create or display weekly menu form for specific week and season."""
    qs = School.objects.all().select_related("user")
    school = get_object_or_404(qs, pk=school_id, user=request.user)
    menu_type = school.menu_type
    # check if the meal for the given week and season already exists
    if menu_type == School.Types.SIMPLE:
        weekly_meals = SimpleMeal.objects.filter(
            week=week, season=season, school=school, type=meal_type
        )
    else:
        weekly_meals = DetailedMeal.objects.filter(  # type: ignore[assignment]
            week=week, season=season, school=school, type=meal_type
        )
    # if the meals don't exist, create them with blank values
    if not weekly_meals.exists():
        if menu_type == School.Types.SIMPLE:
            for day in range(1, 6):
                SimpleMeal.objects.create(
                    week=week, day=day, season=season, school=school, type=meal_type
                )
        else:
            for day in range(1, 6):
                DetailedMeal.objects.create(
                    week=week, day=day, season=season, school=school, type=meal_type
                )
    # create a formset for editing the meals for the week
    if menu_type == School.Types.SIMPLE:
        MealFormSet = modelformset_factory(
            SimpleMeal,
            form=SimpleMealForm,
            extra=0,
            fields=("menu", "morning_snack", "afternoon_snack"),
        )
        meals = SimpleMeal.objects.filter(
            week=week, season=season, school=school, type=meal_type
        ).order_by("day")
    else:
        MealFormSet = modelformset_factory(
            DetailedMeal,  # type: ignore[arg-type]
            form=DetailedMealForm,  # type: ignore[arg-type]
            extra=0,
            fields=("first_course", "second_course", "side_dish", "fruit", "snack"),
        )
        meals = DetailedMeal.objects.filter(  # type: ignore[assignment]
            week=week, season=season, school=school, type=meal_type
        ).order_by("day")
    formset = MealFormSet(request.POST or None, queryset=meals)
    if request.method == "POST":
        if formset.is_valid():
            formset.save()
            messages.add_message(
                request, messages.SUCCESS, "Menu settimanale salvato con successo"
            )
            return redirect("school_menu:settings")
        context = {"formset": formset, "school": school, "week": week, "season": season}
        return render(request, "create-weekly-menu.html", context)
    else:
        formset = MealFormSet(queryset=meals)
    context = {"formset": formset, "school": school, "week": week, "season": season}
    return render(request, "create-weekly-menu.html", context)


@cache_page(3600, key_prefix="search")
def search_schools(request: HttpRequest) -> HttpResponse:
    """get the schools based on the search input via htmx"""
    context = {}
    query = request.GET.get("q")
    schools = (
        School.objects.exclude(is_published=False)
        .filter(Q(name__icontains=query) | Q(city__icontains=query))
        .order_by("name")
    )
    referrer = request.headers.get("referer", None)
    # get a different partial if the search comes from the index page
    if referrer == request.build_absolute_uri(
        reverse("school_menu:index")
    ):  # pragma: no cover
        template = "index.html#search-result"
    else:
        template = "school-list.html#search-result"
    # hidden results if the input is empty in the index page
    if not query:
        context["hidden"] = True
    # get a message if no schools match the search query
    if not schools:
        context["no_schools"] = True
    else:
        context["schools"] = schools  # type: ignore[assignment]
    return TemplateResponse(request, template, context)


@login_required
def search_mirror_candidates(request: HttpRequest) -> HttpResponse:
    """Htmx typeahead for picking a `mirror_from` source (#318)."""
    query = request.GET.get("q")
    schools = School.objects.filter(is_published=True, mirror_from__isnull=True)
    if hasattr(request.user, "school"):
        schools = schools.exclude(pk=request.user.school.pk)
    if query:
        schools = schools.filter(
            Q(name__icontains=query) | Q(city__icontains=query)
        ).order_by("name")
    else:
        schools = schools.none()
    return TemplateResponse(
        request, "partials/_mirror_school_search.html", {"schools": schools}
    )


@login_required
def export_modal_view(
    request: HttpRequest, school_id: int, meal_type: str
) -> HttpResponse:
    """Display export modal with available seasons for school menu."""
    school = get_object_or_404(School, pk=school_id, user=request.user)
    if school.annual_menu:
        model = AnnualMeal
        summer_meals = None
        winter_meals = None
        annual_meals = model.objects.filter(school=school, type=meal_type).exists()
    else:
        annual_meals = None
        if school.menu_type == School.Types.SIMPLE:
            model = SimpleMeal  # type: ignore[assignment]
        else:
            model = DetailedMeal  # type: ignore[assignment]
        summer_meals = model.objects.filter(
            school=school, season=School.Seasons.PRIMAVERILE, type=meal_type
        ).exists()
        winter_meals = model.objects.filter(
            school=school, season=School.Seasons.INVERNALE, type=meal_type
        ).exists()
    context = {
        "school": school,
        "summer_meals": summer_meals,
        "winter_meals": winter_meals,
        "annual_meals": annual_meals,
        "active_menu": meal_type,
    }
    return render(request, "export-menu.html", context)


@login_required
def export_menu(
    request: HttpRequest, school_id: int, season: str, meal_type: str
) -> HttpResponse:
    """Export school menu as CSV file for specified season and meal type."""
    school = get_object_or_404(School, pk=school_id, user=request.user)
    if school.annual_menu:
        model = AnnualMeal
        resource = AnnualMenuExportResource()
    elif school.menu_type == School.Types.SIMPLE:
        model = SimpleMeal  # type: ignore[assignment]
        resource = SimpleMealExportResource()
    else:
        model = DetailedMeal  # type: ignore[assignment]
        resource = DetailedMealExportResource()

    meals = model.objects.filter(school=school, season=season, type=meal_type)
    data = resource.export(meals)

    response = HttpResponse(data.csv, content_type="text/csv")
    return response


@require_http_methods(["GET"])
def health_check(request: HttpRequest) -> JsonResponse:
    """
    Health check endpoint for monitoring service status.

    Tests connectivity to:
    - Redis cache backend
    - PostgreSQL/SQLite database

    Returns:
        JSON response with service status and details

    Example responses:
        Healthy: {"status": "healthy", "services": {"cache": "ok", "database": "ok"}}
        Degraded: {"status": "degraded", "services": {"cache": "error", "database": "ok"}}
        Unhealthy: {"status": "unhealthy", "services": {"cache": "error", "database": "error"}}
    """
    services = {}
    overall_status = "healthy"

    # Test Redis cache connectivity
    try:
        test_key = "_health_check_test"
        test_value = "ok"
        cache.set(test_key, test_value, timeout=10)
        cached_value = cache.get(test_key)

        if cached_value == test_value:
            services["cache"] = "ok"
            cache.delete(test_key)
        else:
            services["cache"] = "error"
            overall_status = "degraded"
    except Exception as e:
        services["cache"] = f"error: {str(e)}"
        overall_status = "degraded"

    # Test database connectivity
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        services["database"] = "ok"
    except Exception as e:
        services["database"] = f"error: {str(e)}"
        overall_status = "unhealthy"

    # Overall status logic:
    # - healthy: all services ok
    # - degraded: cache down but database ok
    # - unhealthy: database down (critical)
    response_data = {
        "status": overall_status,
        "services": services,
    }

    # Return 200 for healthy/degraded, 503 for unhealthy
    status_code = 200 if overall_status != "unhealthy" else 503

    return JsonResponse(response_data, status=status_code)


@login_required
def school_delete(request: HttpRequest) -> HttpResponse:
    """Delete the school associated with the current user"""
    user = request.user
    school = get_object_or_404(School, user=user)
    if request.method == "POST":
        school_id = school.id
        school_slug = school.slug
        school_name = school.name

        # Audit log school deletion before delete  # pragma: no cover
        request.audit_log(
            action="SCHOOL_DELETE",
            model_name="School",
            object_id=school_id,
            object_repr=str(school),
            changes={"deleted": True},
        )

        school.delete()
        # Invalidate all school-related caches
        invalidate_school_cache(school_id, school_slug)
        messages.add_message(
            request,
            messages.SUCCESS,
            f"<strong>{school_name}</strong> eliminata con successo",
        )
        school_html = render_to_string(
            "settings.html#school", {"user": user}, request=request
        )
        messages_html = render_to_string(
            "partials/_toggle_messages_oob.html", request=request
        )
        response = HttpResponse(school_html + messages_html)
        response["HX-Trigger"] = "menuModified, hide-modal"
        return response
    return render(request, "school_menu/school_delete.html", context={"school": school})
