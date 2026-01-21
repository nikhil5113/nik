from collections import Counter

from django.core.management.base import BaseCommand
from django.db import transaction

from account.models import Customer


class Command(BaseCommand):
    help = 'Backfill the Customer.salesperson field from related Sales/Vendor data'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Show changes without saving')
        parser.add_argument('--update-existing', action='store_true', help='Also update customers that already have a salesperson')
        parser.add_argument('--limit', type=int, default=0, help='Limit number of customers to process (0 = no limit)')

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        update_existing = options['update_existing']
        limit = int(options.get('limit') or 0)

        qs = Customer.objects.all()
        if not update_existing:
            qs = qs.filter(salesperson__isnull=True)

        total = qs.count()
        if total == 0:
            self.stdout.write('No customers to backfill.')
            return

        processed = 0
        updated = 0
        skipped = 0

        if limit > 0:
            qs = qs[:limit]

        for cust in qs.select_related():
            processed += 1

            # Gather vendors from related sales by using sale.created_by -> salesperson_vendor
            vendor_counts = Counter()
            for sale in cust.sales.select_related('created_by').all():
                user = sale.created_by
                if not user:
                    continue
                vendor = getattr(user, 'salesperson_vendor', None)
                if vendor:
                    vendor_counts[vendor.id] += 1

            if not vendor_counts:
                skipped += 1
                continue

            # choose most common vendor for this customer
            vendor_id, _count = vendor_counts.most_common(1)[0]
            vendor = None
            try:
                from account.models import Vendor

                vendor = Vendor.objects.filter(id=vendor_id).first()
            except Exception:
                vendor = None

            if not vendor:
                skipped += 1
                continue

            if dry_run:
                self.stdout.write(f"[DRY] Would set Customer #{cust.id} salesperson -> Vendor #{vendor.id} ({vendor.name})")
                updated += 1
                continue

            with transaction.atomic():
                cust.salesperson = vendor
                cust.save(update_fields=['salesperson', 'updated_at'])
                updated += 1

        self.stdout.write(f"Done. Processed {processed} customers — updated {updated}, skipped {skipped}.")
