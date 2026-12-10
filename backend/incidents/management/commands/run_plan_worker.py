import logging
from importlib import import_module
from time import sleep

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from incidents.models import ResourcePlanDraft

logger = logging.getLogger(__name__)
WORKER_LOCK = 490_024


class Command(BaseCommand):
    help = "Process queued provincial resource plans at one snapshot per province."

    def handle(self, *args, **options):
        if connection.vendor != "postgresql":
            raise CommandError("The plan worker requires PostgreSQL")
        job = ResourcePlanDraft.JobState
        build = import_module("incidents.02-resource_agent.v2.province_plan").build_province_plan
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s)", [WORKER_LOCK])
            if not cursor.fetchone()[0]:
                raise CommandError("A plan worker is already running")
        try:
            # A previous worker may have stopped before its atomic result write completed.
            ResourcePlanDraft.objects.filter(job_state=job.RUNNING).update(job_state=job.QUEUED)
            while True:
                with transaction.atomic():
                    draft = (ResourcePlanDraft.objects.select_for_update()
                             .filter(job_state=job.QUEUED).order_by("pk").first())
                    if draft:
                        draft.job_state = job.RUNNING
                        draft.started_at = timezone.now()
                        draft.save(update_fields=["job_state", "started_at"])
                if draft is None:
                    sleep(2)
                    continue
                try:
                    build(draft)
                except Exception:
                    logger.exception("Provincial plan %d failed", draft.pk)
                    ResourcePlanDraft.objects.filter(pk=draft.pk).update(job_state=job.FAILED)
        finally:
            connection.close()
