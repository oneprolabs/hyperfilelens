from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from apps.agent_integration.models import IntegrationOAuthRequest, IntegrationOAuthToken


class Command(BaseCommand):
    help = "Prune expired desktop OAuth request and inactive grant token verifiers; retain grants and audit."

    def handle(self, *args, **options):
        # Keep spent refresh digests while the original grant is still active to detect replays.
        now = timezone.now()
        cutoff = now - timedelta(days=7)
        requests, _ = IntegrationOAuthRequest.objects.filter(expires_at__lt=cutoff).delete()
        tokens, _ = IntegrationOAuthToken.objects.filter(
            Q(grant__expires_at__lt=cutoff) | Q(grant__revoked_at__lt=cutoff),
        ).delete()
        self.stdout.write(f"Pruned {requests} desktop requests and {tokens} token records.")
