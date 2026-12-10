from django.contrib import admin
from django.utils import timezone

from .models import (
    AccessReport,
    Conversation,
    EvacuationShelter,
    Incident,
    IncidentClassification,
    Message,
    OperationsAssignment,
    Resource,
    Shelter,
    TaxonomyCategory,
    TaxonomyRun,
)


@admin.register(OperationsAssignment)
class OperationsAssignmentAdmin(admin.ModelAdmin):
    list_display = ("user", "level", "province", "amphoe", "tambon")
    list_filter = ("level", "province")
    search_fields = ("user__username", "amphoe", "tambon")


@admin.register(Incident)
class IncidentAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "external_incident_id",
        "priority",
        "tambon",
        "amphoe",
        "province",
        "location",
        "status",
        "reported_at",
        "updated_at",
    )
    list_filter = (
        "status",
        "priority",
        "province",
        "amphoe",
        "tambon",
        "is_same_as_login_location",
    )
    search_fields = (
        "external_incident_id",
        "tambon",
        "amphoe",
        "province",
        "location",
        "problem",
        "problem_desc",
        "vulnerable_people",
    )
    readonly_fields = ("updated_at", "status_updated_at")

    def save_model(self, request, obj, form, change):
        if {"status", "public_status_note"}.intersection(form.changed_data):
            obj.status_updated_at = timezone.now()
        super().save_model(request, obj, form, change)


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ("id", "channel", "created_at", "updated_at")
    list_filter = ("channel",)
    readonly_fields = (
        "channel",
        "line_user_id",
        "voice_draft",
        "created_at",
        "updated_at",
    )


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = ("id", "conversation", "role", "created_at")
    list_filter = ("role",)
    search_fields = ("content",)


@admin.register(Resource)
class ResourceAdmin(admin.ModelAdmin):
    list_display = (
        "resource_id",
        "resource_name",
        "quantity",
        "unit",
        "status",
        "transport_mode",
        "payload_kg_per_unit",
        "weight_kg_per_unit",
        "tambon",
        "amphoe",
        "province",
    )
    list_filter = (
        "province",
        "provincial_stock",
        "amphoe",
        "tambon",
        "resource_name",
        "category",
        "transport_mode",
        "mock_coordinates",
    )
    search_fields = (
        "resource_id",
        "resource_name",
        "tambon",
        "amphoe",
        "province",
        "status",
    )


@admin.register(Shelter)
class ShelterAdmin(admin.ModelAdmin):
    list_display = (
        "resource_id",
        "resource_name",
        "amphoe",
        "province",
        "quantity",
        "status",
    )
    list_filter = ("status", "province", "amphoe", "tambon", "mock_coordinates")
    search_fields = (
        "resource_id",
        "resource_name",
        "area_location",
        "tambon",
        "amphoe",
        "owner_agency",
        "contact",
    )
    ordering = ("resource_id",)


@admin.register(TaxonomyRun)
class TaxonomyRunAdmin(admin.ModelAdmin):
    list_display = (
        "version",
        "status",
        "source_incident_count",
        "model_name",
        "created_at",
        "published_at",
    )
    list_filter = ("status", "model_name")
    readonly_fields = ("created_at", "published_at")


@admin.register(TaxonomyCategory)
class TaxonomyCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "external_cluster_id", "run", "color")
    list_filter = ("run",)


@admin.register(IncidentClassification)
class IncidentClassificationAdmin(admin.ModelAdmin):
    list_display = ("incident", "category", "run", "confidence", "manually_overridden")
    list_filter = ("run", "category", "manually_overridden")


@admin.register(EvacuationShelter)
class EvacuationShelterAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "status",
        "available_spaces",
        "status_verified_at",
        "access_verified_at",
        "source",
    )
    list_filter = ("status",)
    search_fields = ("name", "address", "source")


@admin.register(AccessReport)
class AccessReportAdmin(admin.ModelAdmin):
    list_display = ("incident_id", "kind", "status", "updated_at")
    list_filter = ("status", "kind")
    raw_id_fields = ("incident",)
    readonly_fields = ("updated_at",)
