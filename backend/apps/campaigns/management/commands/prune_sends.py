"""Poda de CampaignSend de campañas terminadas, con política conservadora.

Solo borra filas de campañas con estado ``sent`` (terminales: no pueden
volver a ``sending`` — ``status`` es read_only en la API y la única vía de
retorno es ``resume``, que exige ``paused``). Las campañas ``paused`` NUNCA
se podan: su ``resume`` depende de estas filas para no reenviar a quienes ya
recibieron el correo. ``duplicate`` crea una campaña nueva con dedup limpio,
así que reenviar una campaña antigua no necesita sus filas.

Sin ``--yes`` solo informa (dry-run). El borrado va en lotes para no
bloquear la tabla.
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = (
        "Poda CampaignSend de campañas 'sent' más antiguas que --months "
        "(12 por defecto). Dry-run salvo que se pase --yes."
    )

    def add_arguments(self, parser):
        parser.add_argument("--months", type=int, default=12,
                            help="Antigüedad mínima de sent_at a podar (default: 12).")
        parser.add_argument("--batch", type=int, default=10000,
                            help="Tamaño de lote de borrado (default: 10000).")
        parser.add_argument("--yes", action="store_true",
                            help="Ejecutar el borrado de verdad (sin esto, dry-run).")

    def handle(self, *args, **options):
        from apps.campaigns.models import Campaign, CampaignSend

        months = options["months"]
        batch_size = options["batch"]
        cutoff = timezone.now() - timedelta(days=30 * months)

        base_qs = CampaignSend.objects.filter(
            campaign__status="sent",
            campaign__sent_at__lt=cutoff,
        )
        total = base_qs.count()
        self.stdout.write(
            f"Política: campañas 'sent' con sent_at < {cutoff:%Y-%m-%d} "
            f"(>={months} meses). Filas a podar: {total}"
        )
        if total == 0:
            self.stdout.write("Nada que podar.")
            return

        if not options["yes"]:
            self.stdout.write(
                "DRY-RUN: no se ha borrado nada. Repite con --yes para ejecutar."
            )
            return

        deleted = 0
        while True:
            ids = list(base_qs.values_list("pk", flat=True)[:batch_size])
            if not ids:
                break
            n, _ = CampaignSend.objects.filter(pk__in=ids).delete()
            deleted += n
            self.stdout.write(f"  lote: {deleted}/{total} borradas")
        self.stdout.write(self.style.SUCCESS(f"Podadas {deleted} filas."))
