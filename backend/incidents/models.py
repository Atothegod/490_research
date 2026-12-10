import uuid
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from .resource_catalog import FIXED_RESOURCE_TYPES

class Conversation(models.Model):
    class Channel(models.TextChoices):
        WEB = "WEB", "Web"
        LINE = "LINE", "LINE"
        UNKNOWN = "UNKNOWN", "Unknown"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    channel = models.CharField(max_length=7, choices=Channel.choices, default=Channel.UNKNOWN)
    citizen_session_id = models.UUIDField(null=True, blank=True, editable=False)
    line_user_id = models.CharField(max_length=200, blank=True)
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="handled_conversations",
    )
    voice_draft = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

class Message(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="messages")
    role = models.CharField(max_length=16, choices=[("user", "User"), ("assistant", "Assistant"), ("staff", "Staff")])
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="inbox_messages",
    )
    voice_message_id = models.UUIDField(null=True, blank=True, unique=True, editable=False)
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

class Incident(models.Model):
    class Status(models.TextChoices):
        REPORTED = "REPORTED", "รับแจ้งแล้ว"
        REVIEWING = "REVIEWING", "กำลังตรวจสอบ"
        DISPATCHED = "DISPATCHED", "ส่งทีมแล้ว"
        RESOLVED = "RESOLVED", "ปิดเคสแล้ว"

    PRIORITIES = [(x, x) for x in ("CRITICAL", "HIGH", "MEDIUM", "LOW")]
    conversation = models.OneToOneField(Conversation, on_delete=models.CASCADE, related_name="incident")
    external_incident_id = models.CharField(max_length=80, unique=True, null=True, blank=True)
    reported_at = models.DateTimeField(default=timezone.now, null=True, blank=True)
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    tambon = models.CharField(max_length=120, blank=True)
    amphoe = models.CharField(max_length=120, blank=True)
    province = models.CharField(max_length=120, blank=True)
    location = models.TextField(blank=True)
    problem = models.TextField()
    problem_desc = models.TextField(blank=True)
    baseline_tax_id = models.CharField(max_length=80, blank=True)
    vulnerable_people = models.JSONField(default=list)
    vulnerable_groups = models.JSONField(default=dict, blank=True)
    affected_people = models.PositiveIntegerField(null=True, blank=True)
    explicit_request = models.CharField(max_length=120, blank=True)
    inferred_resource = models.CharField(max_length=120, blank=True)
    qty_needed = models.PositiveIntegerField(null=True, blank=True)
    access_constraints = models.JSONField(default=list, blank=True)
    priority = models.CharField(max_length=10, choices=PRIORITIES, default="LOW")
    is_same_as_login_location = models.BooleanField(default=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.REPORTED)
    public_status_note = models.CharField(max_length=500, blank=True, help_text="ข้อความที่แชร์กับผู้แจ้งได้")
    status_updated_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class Resource(models.Model):
    class TransportMode(models.TextChoices):
        ROAD = "ROAD", "ทางถนน"
        WATER = "WATER", "ทางน้ำ"
        AIR = "AIR", "ทางอากาศ"

    resource_id = models.CharField(max_length=20, unique=True)
    resource_name = models.CharField(max_length=200)
    tambon = models.CharField(max_length=120)
    amphoe = models.CharField(max_length=120)
    province = models.CharField(max_length=120)
    category = models.CharField(max_length=40, blank=True)
    specification = models.TextField(blank=True)
    unit = models.CharField(max_length=40, blank=True)
    owner_agency = models.TextField(blank=True)
    area_location = models.TextField(blank=True)
    coordinator_contact = models.TextField(blank=True)
    mock_coordinates = models.BooleanField(default=False)
    provincial_stock = models.BooleanField(default=False, verbose_name="สต็อกส่วนกลางจังหวัด")
    quantity = models.PositiveIntegerField(default=0)
    status = models.TextField()
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    transport_mode = models.CharField(
        max_length=5, choices=TransportMode.choices, null=True, blank=True,
        help_text="เลือกสำหรับยานพาหนะ เว้นว่างสำหรับอุปกรณ์หรือเมื่อยังไม่ทราบ",
    )
    payload_kg_per_unit = models.DecimalField(
        max_digits=9, decimal_places=3, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.001"))],
        help_text="น้ำหนักสิ่งของที่รับเพิ่มได้ต่อคันหรือต่อลำ (กก.) รถในแถวเดียวกันต้องมีความจุเท่ากัน",
    )
    weight_kg_per_unit = models.DecimalField(
        max_digits=9, decimal_places=3, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.001"))],
        help_text="น้ำหนักพร้อมขนต่อหน่วยตามช่องหน่วยนับ (กก.) เช่น ต่อเครื่องหรือต่อชุด",
    )

    @classmethod
    def mapped_available(cls):
        return cls.objects.filter(
            quantity__gt=0, latitude__isnull=False, longitude__isnull=False,
        ).exclude(status__in=["Assigned", "Archived"])

    @classmethod
    def dispatchable(cls):
        return cls.mapped_available().exclude(resource_name__in=FIXED_RESOURCE_TYPES)

    class Meta:
        ordering = ["province", "amphoe", "tambon", "resource_id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(transport_mode__isnull=True) | models.Q(transport_mode__in=["ROAD", "WATER", "AIR"]),
                name="resource_valid_transport_mode",
            ),
            models.CheckConstraint(
                condition=models.Q(payload_kg_per_unit__isnull=True)
                | models.Q(payload_kg_per_unit__gt=0, transport_mode__isnull=False),
                name="resource_payload_requires_mode",
            ),
            models.CheckConstraint(
                condition=models.Q(weight_kg_per_unit__isnull=True) | models.Q(weight_kg_per_unit__gt=0),
                name="resource_positive_unit_weight",
            ),
        ]

    def __str__(self):
        return f"{self.resource_id} - {self.resource_name} ({self.tambon})"


class Shelter(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        INACTIVE = "INACTIVE", "Inactive"

    resource_id = models.CharField(max_length=20, unique=True)
    resource_name = models.CharField(max_length=200)
    area_location = models.TextField(blank=True)
    tambon = models.CharField(max_length=120, verbose_name="Sub-district")
    amphoe = models.CharField(max_length=120, verbose_name="District")
    province = models.CharField(max_length=120, default="สงขลา")
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    mock_coordinates = models.BooleanField(default=False)
    owner_agency = models.TextField(blank=True)
    contact = models.CharField(max_length=120, blank=True)
    quantity = models.PositiveIntegerField(default=0, verbose_name="Capacity (people)")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.ACTIVE)
    transport_mode = models.CharField(max_length=5, choices=Resource.TransportMode.choices, null=True, blank=True)

    class Meta:
        ordering = ["province", "amphoe", "tambon", "resource_id"]
        verbose_name = "Shelter"
        verbose_name_plural = "Shelters"

    def __str__(self):
        return f"{self.resource_id} - {self.resource_name}"


class LineSession(models.Model):
    external_id = models.CharField(max_length=200, unique=True)
    conversation = models.OneToOneField(Conversation, on_delete=models.CASCADE, related_name="line_session")
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    location_label = models.TextField(blank=True)
    pending_location = models.CharField(max_length=12, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.external_id


class LineEvent(models.Model):
    event_id = models.CharField(max_length=64, primary_key=True)


class TaxonomyRun(models.Model):
    STATUSES = [
        ("DRAFT", "Draft"),
        ("PUBLISHED", "Published"),
        ("ARCHIVED", "Archived"),
        ("CANCELLED", "Cancelled"),
    ]
    version = models.PositiveIntegerField(unique=True)
    status = models.CharField(max_length=12, choices=STATUSES, default="DRAFT")
    prompt = models.TextField()
    model_name = models.CharField(max_length=120, blank=True)
    source_incident_count = models.PositiveIntegerField(default=0)
    metadata = models.JSONField(default=dict)
    raw_response = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-version"]

    def __str__(self):
        return f"Taxonomy v{self.version} ({self.status})"


class TaxonomyCategory(models.Model):
    run = models.ForeignKey(TaxonomyRun, on_delete=models.CASCADE, related_name="categories")
    external_cluster_id = models.CharField(max_length=80)
    name = models.CharField(max_length=240)
    description = models.TextField(blank=True)
    color = models.CharField(max_length=16, default="#1268a8")

    class Meta:
        ordering = ["external_cluster_id"]
        constraints = [models.UniqueConstraint(fields=["run", "external_cluster_id"], name="unique_taxonomy_cluster_per_run")]

    def __str__(self):
        return self.name


class IncidentClassification(models.Model):
    run = models.ForeignKey(TaxonomyRun, on_delete=models.CASCADE, related_name="classifications")
    incident = models.ForeignKey(Incident, on_delete=models.CASCADE, related_name="classifications")
    category = models.ForeignKey(TaxonomyCategory, on_delete=models.CASCADE, related_name="classifications")
    confidence = models.FloatField(null=True, blank=True)
    x = models.FloatField(null=True, blank=True)
    y = models.FloatField(null=True, blank=True)
    source_text = models.TextField(blank=True)
    manually_overridden = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["run", "incident"], name="unique_incident_classification_per_run")]


class EvacuationShelter(models.Model):
    class Status(models.TextChoices):
        UNKNOWN = "unknown", "ยังไม่ยืนยัน"
        OPEN = "open", "เปิดรับ"
        FULL = "full", "เต็ม"
        CLOSED = "closed", "ปิด"

    name = models.CharField(max_length=200)
    address = models.TextField()
    latitude = models.DecimalField(max_digits=9, decimal_places=6, validators=[MinValueValidator(-90), MaxValueValidator(90)])
    longitude = models.DecimalField(max_digits=9, decimal_places=6, validators=[MinValueValidator(-180), MaxValueValidator(180)])
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.UNKNOWN)
    available_spaces = models.PositiveIntegerField(null=True, blank=True)
    contact = models.CharField(max_length=120, blank=True)
    accessibility = models.TextField(blank=True)
    source = models.CharField(max_length=200, help_text="หน่วยงานหรือผู้ยืนยันข้อมูล")
    source_url = models.URLField(blank=True)
    status_verified_at = models.DateTimeField(null=True, blank=True)
    access_notes = models.TextField(blank=True, help_text="ข้อจำกัดหรือทางเข้าที่หน่วยงานแจ้ง")
    access_verified_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.name


class ResourcePlanDraft(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "ร่าง"
        APPROVED = "APPROVED", "อนุมัติแล้ว"
        CLOSED = "CLOSED", "ปิดแผน"

    class JobState(models.TextChoices):
        READY = "READY", "พร้อมตรวจ"
        QUEUED = "QUEUED", "รอคำนวณ"
        RUNNING = "RUNNING", "กำลังคำนวณ"
        FAILED = "FAILED", "คำนวณไม่สำเร็จ"

    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    created_at = models.DateTimeField(auto_now_add=True)
    payload = models.JSONField()
    province = models.CharField(max_length=120, blank=True)
    district = models.CharField(max_length=120, blank=True)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT)
    job_state = models.CharField(max_length=10, choices=JobState.choices, default=JobState.READY)
    started_at = models.DateTimeField(null=True, blank=True)
    cutoff_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                  on_delete=models.SET_NULL, related_name="created_resource_plans")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="approved_resource_plans")
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("province", "district"), condition=(
                models.Q(job_state__in=("QUEUED", "RUNNING")) & ~models.Q(province="")
            ), name="one_running_plan_per_province"),
            models.UniqueConstraint(fields=("province", "district"), condition=(
                models.Q(status="APPROVED") & ~models.Q(province="")
            ), name="one_approved_plan_per_province"),
        ]


class OperationsAssignment(models.Model):
    class Level(models.TextChoices):
        PROVINCE = "province", "จังหวัด"
        DISTRICT = "amphoe", "อำเภอ"
        SUBDISTRICT = "tambon", "ตำบล"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    level = models.CharField(max_length=10, choices=Level.choices)
    province = models.CharField(max_length=120, default="สงขลา")
    amphoe = models.CharField(max_length=120, blank=True)
    tambon = models.CharField(max_length=120, blank=True)

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.level in {self.Level.DISTRICT, self.Level.SUBDISTRICT} and not self.amphoe.strip():
            raise ValidationError({"amphoe": "กรุณาระบุอำเภอ"})
        if self.level == self.Level.SUBDISTRICT and not self.tambon.strip():
            raise ValidationError({"tambon": "กรุณาระบุตำบล"})


class ResourcePlanCase(models.Model):
    draft = models.ForeignKey(ResourcePlanDraft, on_delete=models.CASCADE, related_name="case_results")
    incident_id = models.PositiveBigIntegerField()
    reference = models.CharField(max_length=80, blank=True)
    amphoe = models.CharField(max_length=120, blank=True)
    tambon = models.CharField(max_length=120, blank=True)
    priority = models.CharField(max_length=10)
    reported_at = models.DateTimeField(null=True)
    outcome = models.CharField(max_length=24)
    resource = models.CharField(max_length=120, blank=True)
    unit = models.CharField(max_length=40, blank=True)
    requested = models.PositiveIntegerField(default=0)
    allocated = models.PositiveIntegerField(default=0)
    proposed = models.PositiveIntegerField(default=0)
    dispatches = models.JSONField(default=list)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("draft", "incident_id"), name="unique_provincial_plan_case")]
        indexes = [models.Index(fields=("draft", "amphoe", "tambon"), name="plan_case_area_idx")]


class ResourcePlanQuota(models.Model):
    draft = models.ForeignKey(ResourcePlanDraft, on_delete=models.CASCADE, related_name="quotas")
    amphoe = models.CharField(max_length=120)
    tambon = models.CharField(max_length=120)
    stock_id = models.CharField(max_length=20)
    resource = models.CharField(max_length=120)
    unit = models.CharField(max_length=40)
    reserved_quantity = models.PositiveBigIntegerField()
    allocated_quantity = models.PositiveBigIntegerField()
    receipt = models.ForeignKey(Resource, null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("draft", "amphoe", "tambon", "stock_id"),
                                    name="unique_provincial_stock_quota"),
            models.CheckConstraint(condition=models.Q(allocated_quantity__lte=models.F("reserved_quantity")),
                                   name="plan_quota_within_reserved_stock"),
        ]


class AccessReport(models.Model):
    class Status(models.TextChoices):
        REPORTED = "REPORTED", "รอยืนยัน"
        CONFIRMED = "CONFIRMED", "ยืนยันแล้ว"
        RESOLVED = "RESOLVED", "หมดผล"

    incident = models.OneToOneField(Incident, on_delete=models.CASCADE)
    kind = models.CharField(max_length=100)
    latitude = models.DecimalField(max_digits=10, decimal_places=7, db_index=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.REPORTED)
    updated_at = models.DateTimeField(auto_now=True)
