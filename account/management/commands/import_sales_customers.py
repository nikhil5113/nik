from django.core.management.base import BaseCommand
from django.db import transaction

import re
from difflib import SequenceMatcher

from account.models import Sale, Customer, Vendor


EMAIL_RE = re.compile(r"[\w\.\-+%]+@[\w\.\-]+\.[A-Za-z]{2,}")


def extract_email(text: str):
    if not text:
        return None
    m = EMAIL_RE.search(text)
    return m.group(0).lower() if m else None


def similar(a: str, b: str) -> float:
    return SequenceMatcher(None, (a or '').lower(), (b or '').lower()).ratio()


class Command(BaseCommand):
    help = 'Import customers from Sales entries with missing customer relation'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Show what would be imported without saving')
        parser.add_argument('--link-sales', action='store_true', help='Also set the created customer on the sale record')
        parser.add_argument('--similarity-threshold', type=float, default=0.85, help='Name similarity threshold to consider a duplicate (0-1)')
        parser.add_argument('--create-salesperson', action='store_true', help='Create Vendor (salesperson) records from Sale.created_by')
        parser.add_argument('--process-all', action='store_true', help='Process all sales instead of only those missing a customer')

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        link_sales = options['link_sales']
        threshold = float(options.get('similarity_threshold') or 0.85)

        process_all = options.get('process_all')
        if process_all:
            qs = Sale.objects.all()
        else:
            qs = Sale.objects.filter(customer__isnull=True).exclude(customer_name__isnull=True).exclude(customer_name__exact='')

        total = qs.count()
        if total == 0:
            self.stdout.write('No sales found that need customers imported.')
            return

        created = 0
        skipped = 0

        # cache existing customers (name and email) to avoid many DB hits
        existing = list(Customer.objects.all().only('id', 'name', 'email'))
        existing_vendors = list(Vendor.objects.all().only('id', 'name', 'email', 'user'))

        for sale in qs.select_related('product'):
            name = (sale.customer_name or '').strip()
            if not name:
                skipped += 1
                continue

            email = extract_email(sale.notes) or None

            # If email present, prefer matching by email
            if email:
                match = next((c for c in existing if (c.email or '').lower() == email.lower()), None)
                if match:
                    self.stdout.write(f"Skipping — existing customer by email: {match.name} <{email}> (Sale #{sale.id})")
                    skipped += 1
                    if link_sales and not sale.customer_id:
                        if not dry_run:
                            sale.customer = match
                            sale.save(update_fields=['customer', 'updated_at'])
                        else:
                            self.stdout.write(f"[DRY] Would link Sale #{sale.id} to Customer #{match.id}")
                    continue

            # Exact name match (case-insensitive)
            exact = next((c for c in existing if (c.name or '').lower() == name.lower()), None)
            if exact:
                self.stdout.write(f"Skipping — exact name match: {exact.name} (Sale #{sale.id})")
                skipped += 1
                if link_sales and not sale.customer_id:
                    if not dry_run:
                        sale.customer = exact
                        sale.save(update_fields=['customer', 'updated_at'])
                    else:
                        self.stdout.write(f"[DRY] Would link Sale #{sale.id} to Customer #{exact.id}")
                continue

            # Fuzzy name similarity check
            best = None
            best_score = 0.0
            for c in existing:
                s = similar(name, c.name or '')
                if s > best_score:
                    best_score = s
                    best = c

            if best and best_score >= threshold:
                self.stdout.write(f"Skipping — name similar to existing customer: {best.name} (score={best_score:.2f}) for Sale #{sale.id}")
                skipped += 1
                if link_sales and not sale.customer_id:
                    if not dry_run:
                        sale.customer = best
                        sale.save(update_fields=['customer', 'updated_at'])
                    else:
                        self.stdout.write(f"[DRY] Would link Sale #{sale.id} to Customer #{best.id}")
                continue

            notes_parts = []
            if sale.product:
                notes_parts.append(f"Product: {sale.product.name}")
            if sale.notes:
                notes_parts.append(f"Sale notes: {sale.notes}")
            notes_parts.append(f"Imported from Sale #{sale.id} on {sale.sale_date}")

            customer = Customer(name=name, email=email or '', notes='\n'.join(notes_parts))

            if dry_run:
                self.stdout.write(f"[DRY] Would create customer: {name} <{customer.email}> (from Sale #{sale.id})")
                if link_sales:
                    self.stdout.write(f"[DRY] Would link Sale #{sale.id} to the new customer")
                created += 1
                # handle salesperson dry-run
                if options.get('create_salesperson'):
                    user = sale.created_by
                    if user:
                        # check existing vendor by linked user
                        match_vendor = next((v for v in existing_vendors if getattr(v, 'user_id', None) == user.id), None)
                        if match_vendor:
                            self.stdout.write(f"[DRY] Salesperson exists for user {user.username}: Vendor #{match_vendor.id}")
                        else:
                            vname = (user.get_full_name() or user.username).strip()
                            self.stdout.write(f"[DRY] Would create Vendor: {vname} for user {user.username}")
                continue

            with transaction.atomic():
                customer.save()
                # update cache
                existing.append(customer)
                created += 1
                if link_sales:
                    sale.customer = customer
                    sale.save(update_fields=['customer', 'updated_at'])

            # Optionally create Vendor (salesperson) from sale.created_by
            if options.get('create_salesperson'):
                user = sale.created_by
                if user:
                    # prefer vendor linked to user
                    vendor = next((v for v in existing_vendors if getattr(v, 'user_id', None) == user.id), None)
                    if vendor:
                        self.stdout.write(f"Salesperson exists for user {user.username}: Vendor #{vendor.id}")
                    else:
                        vname = (user.get_full_name() or user.username).strip()
                        vend_notes = f"Imported from Sale #{sale.id} (created_by {user.username})"
                        new_vendor = Vendor(name=vname, email=(user.email or ''), user=user, notes=vend_notes)
                        if dry_run:
                            self.stdout.write(f"[DRY] Would create Vendor: {vname} <{new_vendor.email}> for user {user.username}")
                        else:
                            new_vendor.save()
                            existing_vendors.append(new_vendor)
                            self.stdout.write(f"Created Vendor #{new_vendor.id}: {new_vendor.name} linked to user {user.username}")

            self.stdout.write(f"Created Customer #{customer.id}: {customer.name} (from Sale #{sale.id})")

        self.stdout.write(f"Done. Processed {total} sales — created {created}, skipped {skipped}.")
