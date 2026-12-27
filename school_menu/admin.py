from django import forms
from django.contrib import admin, messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from import_export.admin import ImportExportModelAdmin
from tablib import Dataset

from .cache import (
    invalidate_closure_dates,
    invalidate_school_cache,
    invalidate_special_meal_date,
)
from .models import (
    AnnualMeal,
    AuditLog,
    DetailedMeal,
    MenuHealthCheck,
    MenuImportDraft,
    MenuImportQuota,
    School,
    SchoolClosure,
    SchoolTransfer,
    SimpleMeal,
    SiteSettings,
    SpecialDetailedMeal,
    SpecialSimpleMeal,
)
from .resources import DetailedMealResource, SimpleMealResource
from .tasks import send_handover_notice
from .utils import validate_dataset


class CsvImportForm(forms.Form):
    season = forms.ChoiceField(
        choices=[
            (SimpleMeal.Seasons.ESTIVO, "Estivo"),
            (SimpleMeal.Seasons.INVERNALE, "Invernale"),
        ],
        label="Stagione",
    )
    meal_type = forms.ChoiceField(choices=[], label="Tipo menu")
    csv_file = forms.FileField(label="File CSV")
    overwrite = forms.BooleanField(required=False, label="Sovrascrivi dati esistenti")

    def __init__(self, *args, school, **kwargs):
        super().__init__(*args, **kwargs)
        type_choices = [("S", "Standard")]
        if school.no_gluten:
            type_choices.append((DetailedMeal.Types.GLUTEN_FREE, "Senza glutine"))
        if school.no_lactose:
            type_choices.append((DetailedMeal.Types.LACTOSE_FREE, "Senza lattosio"))
        if school.vegetarian:
            type_choices.append((DetailedMeal.Types.VEGETARIAN, "Vegetariano"))
        if school.special:
            type_choices.append((DetailedMeal.Types.SPECIAL, "Speciale"))
        self.fields["meal_type"].choices = type_choices


@admin.register(DetailedMeal)
class DetailedMealAdmin(ImportExportModelAdmin):
    resource_classes = [DetailedMealResource]
    list_display = ["__str__", "school"]
    list_filter = ["school", "type"]


@admin.register(SimpleMeal)
class SimpleMealAdmin(ImportExportModelAdmin):
    resource_classes = [SimpleMealResource]
    list_display = ["__str__", "school"]
    list_filter = ["school", "type"]


@admin.register(AnnualMeal)
class AnnualMealAdmin(admin.ModelAdmin):
    list_display = ["__str__", "date", "type"]
    list_filter = ["type"]


@admin.register(SpecialSimpleMeal)
class SpecialSimpleMealAdmin(admin.ModelAdmin):
    list_display = ["__str__", "school", "date", "type"]
    list_filter = ["school", "type"]


@admin.register(SpecialDetailedMeal)
class SpecialDetailedMealAdmin(admin.ModelAdmin):
    list_display = ["__str__", "school", "date", "type"]
    list_filter = ["school", "type"]


@admin.register(School)
class SchoolAdmin(admin.ModelAdmin):
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "name",
                    "city",
                    "user",
                    "is_published",
                )
            },
        ),
        (
            "Configurazione Menu",
            {
                "fields": (
                    "menu_type",
                    "season_choice",
                    "week_bias",
                    "annual_menu",
                    "mirror_from",
                    "no_gluten",
                    "no_lactose",
                    "vegetarian",
                    "special",
                )
            },
        ),
        (
            "Periodo Scolastico (per le notifiche)",
            {
                "fields": (
                    "start_month",
                    "start_day",
                    "end_month",
                    "end_day",
                )
            },
        ),
    )
    actions = ["import_csv_menu", "clear_school_cache"]
    search_fields = ["name", "city"]
    autocomplete_fields = ["mirror_from"]
    list_filter = ["mirror_from"]

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<int:school_id>/import-csv/",
                self.admin_site.admin_view(self.import_csv_view),
                name="school_menu_school_import_csv",
            ),
        ]
        return custom + urls

    @admin.action(description="Svuota cache scuole selezionate")
    def clear_school_cache(self, request, queryset):
        count = 0
        for school in queryset:
            invalidate_school_cache(school.id, school.slug)
            for closure in SchoolClosure.objects.filter(school=school):
                invalidate_closure_dates(school.id, closure.date, closure.end_date)
            for special_date in SpecialSimpleMeal.objects.filter(
                school=school
            ).values_list("date", flat=True):
                invalidate_special_meal_date(school.id, special_date)
            for special_date in SpecialDetailedMeal.objects.filter(
                school=school
            ).values_list("date", flat=True):
                invalidate_special_meal_date(school.id, special_date)
            count += 1
        suffix = "a" if count == 1 else "e"
        self.message_user(
            request,
            f"Cache svuotata per {count} scuol{suffix}.",
            level=messages.SUCCESS,
        )

    @admin.action(description="Importa CSV menu")
    def import_csv_menu(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(
                request, "Seleziona esattamente una scuola.", level=messages.WARNING
            )
            return
        school = queryset.first()
        return redirect(f"{school.pk}/import-csv/")

    def import_csv_view(self, request, school_id):
        school = get_object_or_404(School, pk=school_id)
        errors = []

        if request.method == "POST":
            form = CsvImportForm(request.POST, request.FILES, school=school)
            if form.is_valid():
                season = int(form.cleaned_data["season"])
                meal_type = form.cleaned_data["meal_type"]
                overwrite = form.cleaned_data["overwrite"]
                csv_file = request.FILES["csv_file"]

                content = csv_file.read().decode("utf-8")
                dataset = Dataset()
                dataset.load(content, format="csv")

                validates, message, filtered_dataset = validate_dataset(
                    dataset, school.menu_type
                )
                if not validates:
                    errors.append(message)
                else:
                    if school.menu_type == School.Types.SIMPLE:
                        ModelClass = SimpleMeal
                        resource = SimpleMealResource()
                    else:
                        ModelClass = DetailedMeal
                        resource = DetailedMealResource()

                    result = resource.import_data(
                        filtered_dataset,
                        dry_run=True,
                        school=school,
                        season=season,
                        type=meal_type,
                    )
                    if result.has_errors():
                        errors.append("Errori nel file CSV. Importazione annullata.")
                    else:
                        if overwrite:
                            ModelClass.objects.filter(
                                school=school, season=season, type=meal_type
                            ).delete()
                        resource.import_data(
                            filtered_dataset,
                            dry_run=False,
                            school=school,
                            season=season,
                            type=meal_type,
                        )
                        season_name = "Estivo" if season == 1 else "Invernale"
                        meal_type_name = dict(ModelClass.Types.choices).get(
                            meal_type, meal_type
                        )
                        request.audit_log(
                            action="MENU_UPLOAD",
                            model_name=ModelClass.__name__,
                            object_id=school.id,
                            object_repr=f"{school.name} - {season_name} - {meal_type_name}",
                            changes={
                                "rows_imported": len(filtered_dataset),
                                "source": "admin_csv",
                            },
                        )
                        self.message_user(
                            request,
                            f"Importati {len(filtered_dataset)} record per {school.name}.",
                            level=messages.SUCCESS,
                        )
                        return redirect("..")
        else:
            form = CsvImportForm(school=school)

        context = {
            **self.admin_site.each_context(request),
            "school": school,
            "form": form,
            "errors": errors,
            "opts": self.model._meta,
            "title": f"Importa CSV — {school.name}",
        }
        return render(request, "admin/school_menu/import_csv_action.html", context)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = [
        "timestamp",
        "user",
        "action",
        "model_name",
        "object_repr",
        "ip_address",
    ]
    list_filter = ["action", "model_name", "timestamp"]
    search_fields = ["object_repr", "user__email", "ip_address"]
    readonly_fields = [
        "timestamp",
        "user",
        "action",
        "model_name",
        "object_id",
        "object_repr",
        "changes",
        "ip_address",
        "user_agent",
    ]
    date_hierarchy = "timestamp"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(MenuImportDraft)
class MenuImportDraftAdmin(admin.ModelAdmin):
    list_display = ["__str__", "user", "kind", "status", "created_at"]
    list_filter = ["status", "kind", "created_at"]
    search_fields = ["school__name", "user__email", "source_filename"]
    readonly_fields = ["created_at", "updated_at", "completed_at", "task_id", "usage"]
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        """Drafts are only ever created by the import flow."""
        return False


@admin.register(MenuImportQuota)
class MenuImportQuotaAdmin(admin.ModelAdmin):
    list_display = ["__str__", "user", "date", "count"]
    list_filter = ["date"]
    search_fields = ["user__email"]


@admin.register(MenuHealthCheck)
class MenuHealthCheckAdmin(admin.ModelAdmin):
    list_display = ["school", "consecutive_missing_weeks", "warning_sent_at"]
    list_filter = ["consecutive_missing_weeks"]
    search_fields = ["school__name"]

    def has_add_permission(self, request):
        """Rows are only ever created by the weekly health check task."""
        return False


@admin.register(SchoolTransfer)
class SchoolTransferAdmin(admin.ModelAdmin):
    """
    "Trasferimenti" — the only path that reassigns `School.user` (#291).

    `from_user`/`to_user` are always set by the request flow itself, never
    retyped here: the admin only reviews and confirms or rejects.
    """

    list_display = [
        "school",
        "from_user",
        "to_user",
        "status",
        "created_at",
        "resolved_at",
    ]
    list_filter = ["status"]
    search_fields = ["school__name", "from_user__email", "to_user__email"]
    readonly_fields = [
        "school",
        "from_user",
        "to_user",
        "message",
        "created_at",
        "status",
        "resolved_at",
    ]
    actions = ["confirm_transfer", "reject_transfer"]

    def has_add_permission(self, request):
        """Rows are only ever created by a logged-in user proposing themselves."""
        return False

    @admin.action(description="Confirma trasferimento")
    def confirm_transfer(self, request, queryset):
        for transfer in queryset.filter(status=SchoolTransfer.Status.REQUESTED):
            school = transfer.school
            if (
                hasattr(transfer.to_user, "school")
                and transfer.to_user.school.id != school.id
            ):
                self.message_user(
                    request,
                    f"{transfer.to_user} ha già una scuola: {school.name} non trasferita.",
                    level=messages.ERROR,
                )
                continue
            if school.user_id != transfer.from_user_id:
                self.message_user(
                    request,
                    f"{school.name}: proprietario cambiato, richiesta non più valida.",
                    level=messages.ERROR,
                )
                continue

            old_user = school.user
            school.user = transfer.to_user
            school.seeking_maintainer = False
            school.save(update_fields=["user", "seeking_maintainer"])

            transfer.status = SchoolTransfer.Status.COMPLETED
            transfer.resolved_at = timezone.now()
            transfer.save(update_fields=["status", "resolved_at"])

            SchoolTransfer.objects.filter(
                school=school, status=SchoolTransfer.Status.REQUESTED
            ).exclude(pk=transfer.pk).update(
                status=SchoolTransfer.Status.REJECTED, resolved_at=timezone.now()
            )

            send_handover_notice(school, old_user, transfer.to_user)

    @admin.action(description="Rifiuta trasferimento")
    def reject_transfer(self, request, queryset):
        queryset.filter(status=SchoolTransfer.Status.REQUESTED).update(
            status=SchoolTransfer.Status.REJECTED, resolved_at=timezone.now()
        )


@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    """Singleton model (#327): the changelist redirects straight to the one row's
    change form instead of showing a list, creating that row on first visit."""

    fields = ["enable_ads", "adsense_client_id", "enable_kofi", "kofi_url"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        obj, _ = SiteSettings.objects.get_or_create(pk=1)
        url = reverse("admin:school_menu_sitesettings_change", args=[obj.pk])
        return redirect(url)


# Django's admin app index sorts models alphabetically by verbose_name, which has
# nothing to do with how often each one is actually used. Reorder just this app's
# models instead, falling back to alphabetical (Django's own ordering) for anything
# not listed, so a future model doesn't silently disappear from the index (#327).
SCHOOL_MENU_MODEL_ORDER = [
    "School",
    "DetailedMeal",
    "SimpleMeal",
    "AnnualMeal",
    "SpecialDetailedMeal",
    "SpecialSimpleMeal",
    "MenuImportDraft",
    "MenuImportQuota",
    "MenuHealthCheck",
    "SchoolTransfer",
    "AuditLog",
    "SiteSettings",
]

_default_get_app_list = admin.site.get_app_list


def _ordered_get_app_list(self, request, app_label=None):
    app_list = _default_get_app_list(request, app_label=app_label)
    order = {name: index for index, name in enumerate(SCHOOL_MENU_MODEL_ORDER)}
    for app in app_list:
        if app["app_label"] == "school_menu":
            app["models"].sort(
                key=lambda model: order.get(model["object_name"], len(order))
            )
    return app_list


admin.site.get_app_list = _ordered_get_app_list.__get__(admin.site, admin.AdminSite)
