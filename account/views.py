from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required, permission_required
from django.db.models import Sum, F, Q, Avg, Count, Prefetch
from django.utils import timezone
from django.db.models.functions import TruncMonth
import csv
import json
import io
import re
import secrets
from decimal import Decimal, InvalidOperation

from django.http import HttpResponse
from django.urls import reverse

from .models import (
    Inventory,
    Profile,
    InventoryLog,
    Product,
    StockLog,
    Supplier,
    Vendor,
    Customer,
    Sale,
    Opportunity,
    Activity,
    Payment,
    ProductSupplier,
)
from django.contrib.auth.models import User, Group, Permission
from django.utils.text import slugify


def _scope_by_user(qs, request, field='created_by'):
    """Restrict a queryset to the logged-in user's rows unless the user is a superuser."""
    if request.user.is_superuser:
        return qs
    return qs.filter(**{field: request.user})


def _extract_sale_notes(value):
    if not value:
        return ""
    # Find "Sale notes: " and take the text after until the next part
    start = value.find("Sale notes: ")
    if start != -1:
        start += len("Sale notes: ")
        # Find the next "Imported from" or end
        end = value.find("Imported from", start)
        if end == -1:
            return value[start:].strip()
        return value[start:end].strip()
    else:
        # If no "Sale notes:", perhaps it's just the notes with "Imported from"
        end = value.find("Imported from")
        if end != -1:
            return value[:end].strip()
        return value.strip()


def _generate_salesperson_username(name: str) -> str:
    """Generate a unique username based on a name (fallback to 'salesperson')."""
    base = slugify(name or '')
    base = (base or 'salesperson').replace('-', '')
    base = base[:24]  # keep it short-ish; we'll append digits if needed

    candidate = base
    if not User.objects.filter(username=candidate).exists():
        return candidate

    for i in range(2, 10000):
        candidate = f"{base}{i}"
        if not User.objects.filter(username=candidate).exists():
            return candidate

    # Fallback (extremely unlikely)
    return f"{base}{secrets.randbelow(1000000)}"


# ===============================
# CSV helpers
# ===============================

def _csv_dict_response(filename, fieldnames, rows):
    """Return a CSV HttpResponse for an iterable of dict rows."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'

    writer = csv.DictWriter(response, fieldnames=fieldnames, extrasaction='ignore')
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return response


def _row_get(row, *keys, default=''):
    for k in keys:
        if k in row and row[k] is not None:
            v = str(row[k]).strip()
            if v != '':
                return v
    return default


def _parse_int(value, default=None):
    v = (value or '').strip() if isinstance(value, str) else value
    if v in [None, '']:
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _parse_decimal(value, default=None):
    v = (value or '').strip() if isinstance(value, str) else value
    if v in [None, '']:
        return default
    try:
        return Decimal(str(v))
    except (InvalidOperation, TypeError, ValueError):
        return default


def _parse_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    v = str(value).strip().lower()
    if v in ['', 'none', 'null']:
        return default
    return v in ['1', 'true', 'yes', 'y', 'on']


def _parse_date_ymd(value, default=None):
    """Parse YYYY-MM-DD into a date."""
    if not value:
        return default
    v = str(value).strip()
    try:
        return timezone.datetime.strptime(v, "%Y-%m-%d").date()
    except ValueError:
        return default


def _parse_invoice_number(value):
    """Invoice number is treated as Sale ID; extract digits from strings like 'Invoice #123'."""
    if value is None:
        return None
    v = str(value).strip()
    if v == '':
        return None
    m = re.search(r"(\d+)", v)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def permission_denied_view(request, exception=None):
    """Custom 403 page for users without permission."""
    return render(request, 'permission_denied.html', status=403)


def login_view(request):
    msg = ''
    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')

        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            return redirect('dashboard')
        else:
            msg = 'Invalid username or password'

    return render(request, 'login.html', {'msg': msg})

def signup_view(request):
    msg = ''
    if request.method == 'POST':
        name = request.POST.get('name')
        mobile = request.POST.get('mobile')
        username = request.POST.get('username')
        password = request.POST.get('password')

        if User.objects.filter(username=username).exists():
            msg = 'Username already taken'
        else:
            user = User.objects.create_user(
                username=username,
                password=password,
                first_name=name,
            )
            Profile.objects.create(user=user, mobile=mobile)
            msg = 'Account created successfully. Please log in.'
            return redirect('login')

    return render(request, 'signup.html', {'msg': msg})

@login_required(login_url='login')
def dashboard(request):
    """Main dashboard at '/' using the inventory dashboard layout/data."""
    today = timezone.now().date()

    # Inventory metrics (scoped per user, except superuser)
    inventory_qs = _scope_by_user(Inventory.objects.all(), request)
    inventory_total = inventory_qs.count()
    inventory_active_count = inventory_qs.filter(exp_date__gte=today).count()
    inventory_expiring_soon_count = inventory_qs.filter(
        exp_date__gte=today,
        exp_date__lte=today + timezone.timedelta(days=7)
    ).count()
    inventory_expired_count = inventory_qs.filter(exp_date__lt=today).count()

    # Customer metrics (scoped per user, except superuser)
    total_customers = _scope_by_user(Customer.objects.all(), request).count()

    # Product metrics (visible to all users)
    total_products = Product.objects.count()

    # Opportunities (scoped by owner for non-superuser)
    open_opps = Opportunity.objects.exclude(stage__in=[
        Opportunity.STAGE_WON,
        Opportunity.STAGE_LOST,
    ])
    if not request.user.is_superuser:
        open_opps = open_opps.filter(owner=request.user)
    open_opportunities = open_opps.count()

    # Recent sales (last 30 days), scoped per user
    last_30_days = today - timezone.timedelta(days=30)
    recent_sales_qs = Sale.objects.select_related('product').filter(sale_date__gte=last_30_days).order_by('-sale_date', '-id')
    recent_sales_qs = _scope_by_user(recent_sales_qs, request)
    total_sales_30d = recent_sales_qs.aggregate(total=Sum('total_amount'))['total'] or 0
    recent_sales = recent_sales_qs[:10]

    context = {
        # Keys used by account/templates/inventory_dashboard.html
        'total_customers': total_customers,
        'total_products': total_products,
        'inventory_total': inventory_total,
        'open_opportunities': open_opportunities,
        'inventory_active_count': inventory_active_count,
        'inventory_expiring_soon_count': inventory_expiring_soon_count,
        'inventory_expired_count': inventory_expired_count,
        'recent_sales': recent_sales,
        'total_sales_30d': total_sales_30d,

        # Backwards-compatible keys (not used by this template, but kept safe)
        'total_records': inventory_total,
        'active_count': inventory_active_count,
        'expiring_soon_count': inventory_expiring_soon_count,
        'expired_count': inventory_expired_count,
    }

    return render(request, 'inventory_dashboard.html', context)

@login_required(login_url='login')
def profile_view(request):
    profile = None
    try:
        profile = Profile.objects.get(user=request.user)
    except Profile.DoesNotExist:
        profile = None
    context = {
        'user': request.user,
        'profile': profile,
    }
    return render(request, 'profile.html', context)

@login_required(login_url='login')
def settings_view(request):
    profile = None
    try:
        profile = Profile.objects.get(user=request.user)
    except Profile.DoesNotExist:
        profile = None

    error = ''
    success = ''

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        name = request.POST.get('name', '').strip()
        mobile = request.POST.get('mobile', '').strip()

        current_password = request.POST.get('current_password', '')
        new_password1 = request.POST.get('new_password1', '')
        new_password2 = request.POST.get('new_password2', '')

        # Update basic details first
        if not username or not name:
            error = 'Username and name are required.'
        elif User.objects.filter(username=username).exclude(pk=request.user.pk).exists():
            error = 'Username already taken.'
        else:
            user = request.user
            user.username = username
            user.first_name = name
            user.save()

            if profile is None:
                profile = Profile.objects.create(user=user, mobile=mobile)
            else:
                profile.mobile = mobile
                profile.save()

            success = 'Details updated successfully.'

        # Then, if requested, handle password change
        if not error and (current_password or new_password1 or new_password2):
            if not current_password or not new_password1 or not new_password2:
                error = 'Please fill in all password fields.'
            elif not request.user.check_password(current_password):
                error = 'Current password is incorrect.'
            elif new_password1 != new_password2:
                error = 'New passwords do not match.'
            elif len(new_password1) < 6:
                error = 'New password must be at least 6 characters long.'
            else:
                user = request.user
                user.set_password(new_password1)
                user.save()
                update_session_auth_hash(request, user)
                success = 'Password updated successfully.' if not success else success + ' Password updated successfully.'

    context = {
        'user': request.user,
        'profile': profile,
        'error': error,
        'success': success,
    }
    return render(request, 'settings.html', context)

def logout_view(request):
    logout(request)
    return redirect('login')
# add inventory start
@login_required(login_url='login')
@permission_required('account.add_inventory', raise_exception=True)
def add_inventory(request):
    if request.method == 'POST':
        customer_name = request.POST.get('customer_name')
        customer_address = request.POST.get('customer_address')
        device_name = request.POST.get('device_name')
        serial_number = request.POST.get('serial_number')
        mac_address = request.POST.get('mac_address')
        ip_address = request.POST.get('ip_address')
        join_date = request.POST.get('join_date')
        exp_date = request.POST.get('exp_date')
        technician_name = request.POST.get('technician_name')

        # collect custom columns (extra_data)
        extra_keys = request.POST.getlist('extra_key[]')
        extra_values = request.POST.getlist('extra_value[]')
        extra_data = {}
        for k, v in zip(extra_keys, extra_values):
            k = (k or '').strip()
            if k:
                extra_data[k] = v

        if customer_name and device_name:
            inv = Inventory.objects.create(
                created_by=request.user,
                customer_name=customer_name,
                customer_address=customer_address,
                device_name=device_name,
                serial_number=serial_number,
                mac_address=mac_address,
                ip_address=ip_address,
                join_date=join_date,
                exp_date=exp_date,
                technician_name=technician_name,
                extra_data=extra_data,
            )
            details = f"Added with Serial {serial_number or '-'}, MAC {mac_address or '-'}, IP {ip_address or '-'}, technician {technician_name or '-'}"
            InventoryLog.objects.create(
                inventory=inv,
                user=request.user,
                action=InventoryLog.ACTION_ADD,
                details=details,
                snapshot_customer_name=customer_name,
                snapshot_device_name=device_name,
                snapshot_serial_number=serial_number,
                snapshot_mac_address=mac_address,
                snapshot_ip_address=ip_address,
                snapshot_technician_name=technician_name,
                snapshot_join_date=join_date,
                snapshot_exp_date=exp_date,
            )
            return redirect('inventory_list')

    return render(request, 'inventory.html')

@login_required(login_url='login')
@permission_required('account.change_inventory', raise_exception=True)
def edit_inventory(request, pk):
    inv = get_object_or_404(_scope_by_user(Inventory.objects.all(), request), pk=pk)

    if request.method == 'POST':
        # capture old values for change tracking
        old_customer_name = inv.customer_name
        old_customer_address = inv.customer_address
        old_device_name = inv.device_name
        old_serial_number = inv.serial_number
        old_mac_address = inv.mac_address
        old_ip_address = inv.ip_address
        old_join_date = inv.join_date
        old_exp_date = inv.exp_date
        old_technician_name = inv.technician_name

        # new values from form
        new_customer_name = request.POST.get('customer_name')
        new_customer_address = request.POST.get('customer_address')
        new_device_name = request.POST.get('device_name')
        new_serial_number = request.POST.get('serial_number')
        new_mac_address = request.POST.get('mac_address')
        new_ip_address = request.POST.get('ip_address')
        new_join_date = request.POST.get('join_date')
        new_exp_date = request.POST.get('exp_date')
        new_technician_name = request.POST.get('technician_name')

        # extra_data
        extra_keys = request.POST.getlist('extra_key[]')
        extra_values = request.POST.getlist('extra_value[]')
        extra_data = {}
        for k, v in zip(extra_keys, extra_values):
            k = (k or '').strip()
            if k:
                extra_data[k] = v

        # apply changes
        inv.customer_name = new_customer_name
        inv.customer_address = new_customer_address
        inv.device_name = new_device_name
        inv.serial_number = new_serial_number
        inv.mac_address = new_mac_address
        inv.ip_address = new_ip_address
        inv.join_date = new_join_date
        inv.exp_date = new_exp_date
        inv.technician_name = new_technician_name
        inv.extra_data = extra_data
        inv.save()

        changed_fields = []
        if old_customer_name != new_customer_name:
            changed_fields.append('customer_name')
        if old_customer_address != new_customer_address:
            changed_fields.append('customer_address')
        if old_device_name != new_device_name:
            changed_fields.append('device_name')
        if old_serial_number != new_serial_number:
            changed_fields.append('serial_number')
        if old_mac_address != new_mac_address:
            changed_fields.append('mac_address')
        if old_ip_address != new_ip_address:
            changed_fields.append('ip_address')
        if old_join_date != new_join_date:
            changed_fields.append('join_date')
        if old_exp_date != new_exp_date:
            changed_fields.append('exp_date')
        if old_technician_name != new_technician_name:
            changed_fields.append('technician_name')

        if changed_fields:
            details = 'Changed fields: ' + ', '.join(changed_fields)
        else:
            details = 'Saved without changing any fields.'

        InventoryLog.objects.create(
            inventory=inv,
            user=request.user,
            action=InventoryLog.ACTION_EDIT,
            details=details,
            snapshot_customer_name=new_customer_name,
            snapshot_device_name=new_device_name,
            snapshot_serial_number=new_serial_number,
            snapshot_mac_address=new_mac_address,
            snapshot_ip_address=new_ip_address,
            snapshot_technician_name=new_technician_name,
            snapshot_join_date=new_join_date,
            snapshot_exp_date=new_exp_date,
        )

        return redirect('inventory_list')

    context = {'inventory': inv}
    return render(request, 'inventory_edit.html', context)

@login_required(login_url='login')
@permission_required('account.delete_inventory', raise_exception=True)
def delete_inventory(request, pk):
    inv = get_object_or_404(_scope_by_user(Inventory.objects.all(), request), pk=pk)
    if request.method == 'POST':
        details = f"Deleted item with Serial {inv.serial_number or '-'}, MAC {inv.mac_address or '-'}, IP {inv.ip_address or '-'}, technician {inv.technician_name or '-'}"
        InventoryLog.objects.create(
            inventory=inv,
            user=request.user,
            action=InventoryLog.ACTION_DELETE,
            details=details,
            snapshot_customer_name=inv.customer_name,
            snapshot_device_name=inv.device_name,
            snapshot_serial_number=inv.serial_number,
            snapshot_mac_address=inv.mac_address,
            snapshot_ip_address=inv.ip_address,
            snapshot_technician_name=inv.technician_name,
            snapshot_join_date=inv.join_date,
            snapshot_exp_date=inv.exp_date,
        )
        inv.delete()
        return redirect('inventory_list')
    return render(request, 'inventory_delete_confirm.html', {'inventory': inv})

@login_required(login_url='login')
@permission_required('account.view_inventory', raise_exception=True)
def inventory_list(request):
    qs = Inventory.objects.all().order_by('id')
    qs = _scope_by_user(qs, request)

    # NOTE: Default to empty strings so templates don't render Python None as the literal text "None".
    status = request.GET.get('status') or ''
    search_query = request.GET.get('q') or ''
    today = timezone.now().date()

    if status == 'active':
        qs = qs.filter(exp_date__gte=today)
    elif status == 'expiring':
        qs = qs.filter(exp_date__gte=today,
                       exp_date__lte=today + timezone.timedelta(days=7))
    elif status == 'expired':
        qs = qs.filter(exp_date__lt=today)

    if search_query:
        qs = qs.filter(
            Q(customer_name__icontains=search_query)
            | Q(customer_address__icontains=search_query)
            | Q(device_name__icontains=search_query)
            | Q(serial_number__icontains=search_query)
            | Q(mac_address__icontains=search_query)
            | Q(ip_address__icontains=search_query)
            | Q(technician_name__icontains=search_query)
        )

    context = {
        'data': qs,
        'status': status,
        'search_query': search_query,
    }
    return render(request, 'inventory_list.html', context)

@login_required(login_url='login')
@permission_required('account.view_inventorylog', raise_exception=True)
def inventory_log(request):
    logs = InventoryLog.objects.select_related('inventory', 'user')
    if not request.user.is_superuser:
        logs = logs.filter(user=request.user)
    logs = logs.order_by('-timestamp')

    context = {
        'logs': logs,
    }
    return render(request, 'inventory_log.html', context)



# ===============================
# Product management
# ===============================

@login_required(login_url='login')
@permission_required('account.view_product', raise_exception=True)
def product_list(request):
    qs = Product.objects.all().order_by('name')
    # NOTE: Default to empty strings so templates don't render Python None as the literal text "None"
    # (which breaks Export CSV links by sending q=None and filtering out all rows).
    search = request.GET.get('q') or ''
    active = request.GET.get('active') or ''

    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(sku__icontains=search)
            | Q(serial_number__icontains=search)
            | Q(mac_address__icontains=search)
        )
    if active == '1':
        qs = qs.filter(is_active=True)
    elif active == '0':
        qs = qs.filter(is_active=False)

    context = {
        'products': qs,
        'search': search,
        'active': active,
    }
    return render(request, 'product_list.html', context)


@login_required(login_url='login')
@permission_required('account.view_product', raise_exception=True)
def product_stock(request):
    qs = Product.objects.all().order_by('name')
    # NOTE: Default to empty string to avoid templates emitting q=None in export links.
    search = request.GET.get('q') or ''

    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(sku__icontains=search)
            | Q(serial_number__icontains=search)
            | Q(mac_address__icontains=search)
        )

    # aggregate totals
    total_units = qs.aggregate(total=Sum('stock_quantity'))['total'] or 0
    inventory_value = 0
    low_count = 0
    for p in qs:
        if p.unit_price is not None:
            inventory_value += float(p.unit_price) * float(p.stock_quantity or 0)
        threshold = p.reorder_level or 5  # fallback threshold
        if (p.stock_quantity or 0) <= threshold:
            low_count += 1

    context = {
        'products': qs,
        'search': search,
        'total_units': int(total_units),
        'inventory_value': inventory_value,
        'low_count': low_count,
    }
    return render(request, 'product_stock.html', context)


@login_required(login_url='login')
@permission_required('account.add_product', raise_exception=True)
def product_add(request):
    if request.method == 'POST':
        name = request.POST.get('name')
        sku = request.POST.get('sku')
        description = request.POST.get('description') or ''
        serial_number = request.POST.get('serial_number') or ''
        mac_address = request.POST.get('mac_address') or ''
        unit_price = request.POST.get('unit_price')
        stock_quantity = int(request.POST.get('stock_quantity') or 0)
        reorder_level = int(request.POST.get('reorder_level') or 0)
        is_active = bool(request.POST.get('is_active'))

        if name and sku and unit_price:
            product = Product.objects.create(
                created_by=request.user,
                name=name,
                sku=sku,
                description=description,
                serial_number=serial_number,
                mac_address=mac_address,
                unit_price=unit_price,
                stock_quantity=stock_quantity,
                reorder_level=reorder_level,
                is_active=is_active,
            )

            # Log initial stock, if any
            if stock_quantity != 0:
                StockLog.objects.create(
                    product=product,
                    user=request.user,
                    action=StockLog.ACTION_INITIAL,
                    quantity_change=stock_quantity,
                    previous_quantity=0,
                    new_quantity=stock_quantity,
                    snapshot_product_name=product.name,
                    snapshot_sku=product.sku,
                    notes="Initial stock on product creation",
                )

            return redirect('product_list')

    return render(request, 'product_form.html', {'mode': 'add'})


@login_required(login_url='login')
@permission_required('account.change_product', raise_exception=True)
def product_edit(request, pk):
    product = get_object_or_404(Product, pk=pk)

    if request.method == 'POST':
        old_quantity = product.stock_quantity or 0

        product.name = request.POST.get('name')
        product.sku = request.POST.get('sku')
        product.description = request.POST.get('description') or ''
        product.serial_number = request.POST.get('serial_number') or ''
        product.mac_address = request.POST.get('mac_address') or ''
        product.unit_price = request.POST.get('unit_price')
        new_quantity = int(request.POST.get('stock_quantity') or 0)
        product.stock_quantity = new_quantity
        product.reorder_level = int(request.POST.get('reorder_level') or 0)
        product.is_active = bool(request.POST.get('is_active'))
        product.save()

        # Log manual adjustment if quantity changed
        if new_quantity != old_quantity:
            StockLog.objects.create(
                product=product,
                user=request.user,
                action=StockLog.ACTION_ADJUST,
                quantity_change=new_quantity - old_quantity,
                previous_quantity=old_quantity,
                new_quantity=new_quantity,
                snapshot_product_name=product.name,
                snapshot_sku=product.sku,
                notes="Manual stock adjustment via product edit form",
            )

        return redirect('product_list')

    context = {
        'mode': 'edit',
        'product': product,
    }
    return render(request, 'product_form.html', context)


@login_required(login_url='login')
@permission_required('account.change_product', raise_exception=True)
def product_restock(request, pk):
    product = get_object_or_404(Product, pk=pk)

    if request.method == 'POST':
        add_qty = int(request.POST.get('add_quantity') or 0)
        if add_qty > 0:
            old_quantity = product.stock_quantity or 0
            new_quantity = old_quantity + add_qty
            product.stock_quantity = new_quantity
            product.save()

            StockLog.objects.create(
                product=product,
                user=request.user,
                action=StockLog.ACTION_RESTOCK,
                quantity_change=add_qty,
                previous_quantity=old_quantity,
                new_quantity=new_quantity,
                snapshot_product_name=product.name,
                snapshot_sku=product.sku,
                notes="Restock via Current Stock page",
            )
        return redirect('product_stock')

    context = {
        'product': product,
    }
    return render(request, 'product_restock.html', context)


@login_required(login_url='login')
@permission_required('account.delete_product', raise_exception=True)
def product_delete(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if request.method == 'POST':
        product.delete()
        return redirect('product_list')
    return render(request, 'product_delete_confirm.html', {'product': product})


# ===============================
# Customer management (CRM)
# ===============================

@login_required(login_url='login')
@permission_required('account.view_customer', raise_exception=True)
def customer_list(request):
    qs = Customer.objects.prefetch_related(
        Prefetch('sales', queryset=Sale.objects.select_related('product').order_by('-sale_date'), to_attr='ordered_sales')
    ).all().order_by('name')
    qs = _scope_by_user(qs, request)
    # NOTE: Default to empty string to avoid templates emitting q=None in export links.
    search = request.GET.get('q') or ''
    if search:
        qs = qs.filter(Q(name__icontains=search) | Q(email__icontains=search) | Q(phone__icontains=search))

    customers = list(qs)
    for c in customers:
        c.cleaned_notes = _extract_sale_notes(c.notes or "")

    context = {
        'customers': customers,
        'search': search,
    }
    return render(request, 'customer_list.html', context)


@login_required(login_url='login')
@permission_required('account.add_customer', raise_exception=True)
def customer_add(request):
    if request.method == 'POST':
        name = request.POST.get('name')
        email = request.POST.get('email') or ''
        phone = request.POST.get('phone') or ''
        address = request.POST.get('address') or ''
        notes = request.POST.get('notes') or ''

        if name:
            Customer.objects.create(
                created_by=request.user,
                name=name,
                email=email,
                phone=phone,
                address=address,
                notes=notes,
            )
            return redirect('customer_list')

    return render(request, 'customer_form.html', {'mode': 'add'})


@login_required(login_url='login')
@permission_required('account.change_customer', raise_exception=True)
def customer_edit(request, pk):
    customer = get_object_or_404(_scope_by_user(Customer.objects.all(), request), pk=pk)

    if request.method == 'POST':
        customer.name = request.POST.get('name')
        customer.email = request.POST.get('email') or ''
        customer.phone = request.POST.get('phone') or ''
        customer.address = request.POST.get('address') or ''
        customer.notes = request.POST.get('notes') or ''
        customer.save()
        return redirect('customer_list')

    return render(request, 'customer_form.html', {'mode': 'edit', 'customer': customer})


@login_required(login_url='login')
@permission_required('account.delete_customer', raise_exception=True)
def customer_delete(request, pk):
    customer = get_object_or_404(_scope_by_user(Customer.objects.all(), request), pk=pk)
    if request.method == 'POST':
        customer.delete()
        return redirect('customer_list')
    return render(request, 'customer_delete_confirm.html', {'customer': customer})


@login_required(login_url='login')
@permission_required('account.view_customer', raise_exception=True)
def customer_detail(request, pk):
    customer = get_object_or_404(_scope_by_user(Customer.objects.all(), request), pk=pk)

    sales = Sale.objects.filter(customer=customer).select_related('product').order_by('-sale_date')
    sales = _scope_by_user(sales, request)

    # Inventory records roughly matched by name; can be linked more tightly later
    inventory_records = Inventory.objects.filter(customer_name__iexact=customer.name).order_by('-join_date')
    inventory_records = _scope_by_user(inventory_records, request)

    # CRM KPIs
    confirmed_sales = sales.filter(status=Sale.STATUS_CONFIRMED)
    from django.db.models import Max as _Max  # local import to avoid circulars in older Django versions
    lifetime_value = confirmed_sales.aggregate(total=Sum('total_amount'))['total'] or 0
    last_order = confirmed_sales.aggregate(last=_Max('sale_date'))['last']

    # Open opportunities and next activity
    open_opportunities = customer.opportunities.exclude(stage__in=[
        Opportunity.STAGE_WON,
        Opportunity.STAGE_LOST,
    ])
    if not request.user.is_superuser:
        open_opportunities = open_opportunities.filter(owner=request.user)
    open_opportunities_count = open_opportunities.count()
    open_opportunities_value = sum((opp.expected_value for opp in open_opportunities), 0)

    upcoming_activity_qs = Activity.objects.filter(customer=customer, completed=False, due_date__isnull=False)
    if not request.user.is_superuser:
        upcoming_activity_qs = upcoming_activity_qs.filter(assigned_to=request.user)
    upcoming_activity = (
        upcoming_activity_qs
        .order_by('due_date', 'id')
        .first()
    )

    # Outstanding balance from all confirmed sales for this customer
    outstanding_balance = 0
    for sale in confirmed_sales:
        balance = sale.balance
        if balance > 0:
            outstanding_balance += balance

    context = {
        'customer': customer,
        'sales': sales,
        'inventory_records': inventory_records,
        'lifetime_value': lifetime_value,
        'last_order': last_order,
        'open_opportunities_count': open_opportunities_count,
        'open_opportunities_value': open_opportunities_value,
        'upcoming_activity': upcoming_activity,
        'outstanding_balance': outstanding_balance,
    }
    return render(request, 'customer_detail.html', context)


# ===============================
# Supplier management
# ===============================

@login_required(login_url='login')
@permission_required('account.view_supplier', raise_exception=True)
def supplier_list(request):
    qs = Supplier.objects.all().order_by('name')
    qs = _scope_by_user(qs, request)
    # NOTE: Default to empty strings so templates don't render Python None as the literal text "None".
    status = request.GET.get('status') or ''
    search = request.GET.get('q') or ''

    if status in [Supplier.STATUS_ACTIVE, Supplier.STATUS_INACTIVE]:
        qs = qs.filter(status=status)
    if search:
        qs = qs.filter(Q(name__icontains=search) | Q(contact_name__icontains=search))

    context = {
        'suppliers': qs,
        'status': status,
        'search': search,
    }
    return render(request, 'supplier_list.html', context)


@login_required(login_url='login')
@permission_required('account.add_supplier', raise_exception=True)
def supplier_add(request):
    if request.method == 'POST':
        name = request.POST.get('name')
        contact_name = request.POST.get('contact_name') or ''
        email = request.POST.get('email') or ''
        phone = request.POST.get('phone') or ''
        address = request.POST.get('address') or ''
        status = request.POST.get('status') or Supplier.STATUS_ACTIVE
        notes = request.POST.get('notes') or ''

        if name:
            Supplier.objects.create(
                created_by=request.user,
                name=name,
                contact_name=contact_name,
                email=email,
                phone=phone,
                address=address,
                status=status,
                notes=notes,
            )
            return redirect('supplier_list')

    context = {
        'mode': 'add',
        'status_choices': Supplier.STATUS_CHOICES,
    }
    return render(request, 'supplier_form.html', context)


@login_required(login_url='login')
@permission_required('account.change_supplier', raise_exception=True)
def supplier_edit(request, pk):
    supplier = get_object_or_404(_scope_by_user(Supplier.objects.all(), request), pk=pk)

    if request.method == 'POST':
        supplier.name = request.POST.get('name')
        supplier.contact_name = request.POST.get('contact_name') or ''
        supplier.email = request.POST.get('email') or ''
        supplier.phone = request.POST.get('phone') or ''
        supplier.address = request.POST.get('address') or ''
        supplier.status = request.POST.get('status') or Supplier.STATUS_ACTIVE
        supplier.notes = request.POST.get('notes') or ''
        supplier.save()
        return redirect('supplier_list')

    context = {
        'mode': 'edit',
        'supplier': supplier,
        'status_choices': Supplier.STATUS_CHOICES,
    }
    return render(request, 'supplier_form.html', context)


@login_required(login_url='login')
@permission_required('account.delete_supplier', raise_exception=True)
def supplier_delete(request, pk):
    supplier = get_object_or_404(_scope_by_user(Supplier.objects.all(), request), pk=pk)
    if request.method == 'POST':
        supplier.delete()
        return redirect('supplier_list')
    return render(request, 'supplier_delete_confirm.html', {'supplier': supplier})


# ===============================
# Salesperson management
# ===============================


@login_required(login_url='login')
@permission_required('account.view_sale', raise_exception=True)
def salesperson_sales(request, pk):
    """Show all sales created by a given salesperson (Vendor).

    Notes:
    - Sales are linked to the salesperson via Sale.created_by (auth.User).
    - Vendor.user is the login user for that salesperson.
    """
    vendor = get_object_or_404(
        _scope_by_user(Vendor.objects.select_related('user'), request),
        pk=pk,
    )

    sales_qs = Sale.objects.select_related('product', 'created_by').order_by('-sale_date', '-id')

    if vendor.user_id:
        sales_qs = sales_qs.filter(created_by_id=vendor.user_id)
    else:
        sales_qs = sales_qs.none()

    total_amount = sales_qs.aggregate(total=Sum('total_amount'))['total'] or 0

    context = {
        'vendor': vendor,
        'sales': sales_qs,
        'total_amount': total_amount,
    }
    return render(request, 'salesperson_sales.html', context)

@login_required(login_url='login')
@permission_required('account.view_vendor', raise_exception=True)
def vendor_list(request):
    qs = Vendor.objects.select_related('user').all().order_by('name')
    qs = _scope_by_user(qs, request)
    # NOTE: Default to empty strings so templates don't render Python None as the literal text "None".
    status = request.GET.get('status') or ''
    search = request.GET.get('q') or ''

    if status in [Vendor.STATUS_ACTIVE, Vendor.STATUS_INACTIVE]:
        qs = qs.filter(status=status)
    if search:
        qs = qs.filter(Q(name__icontains=search) | Q(contact_name__icontains=search))

    # Display new login credentials once after creating a salesperson.
    new_credentials = request.session.pop('new_salesperson_credentials', None)

    context = {
        'vendors': qs,
        'status': status,
        'search': search,
        'new_credentials': new_credentials,
    }
    return render(request, 'vendor_list.html', context)


@login_required(login_url='login')
@permission_required('account.add_vendor', raise_exception=True)
def vendor_add(request):
    if request.method == 'POST':
        name = request.POST.get('name')
        contact_name = request.POST.get('contact_name') or ''
        email = request.POST.get('email') or ''
        phone = request.POST.get('phone') or ''
        address = request.POST.get('address') or ''
        status = request.POST.get('status') or Vendor.STATUS_ACTIVE
        notes = request.POST.get('notes') or ''

        if name:
            vendor = Vendor.objects.create(
                created_by=request.user,
                name=name,
                contact_name=contact_name,
                email=email,
                phone=phone,
                address=address,
                status=status,
                notes=notes,
            )

            # Create a login for this salesperson and show credentials once on the list page.
            # If anything fails, we still keep the salesperson record.
            try:
                username = _generate_salesperson_username(name)
                # OLD: password = secrets.token_urlsafe(10)
                # Requested: fixed default password for new salesperson accounts.
                password = 'password'

                user = User.objects.create_user(
                    username=username,
                    password=password,
                    first_name=name,
                    email=email or '',
                )
                # Ensure profile exists (used by profile/settings pages).
                Profile.objects.get_or_create(user=user, defaults={'mobile': phone or ''})

                vendor.user = user
                vendor.save(update_fields=['user'])

                group = _ensure_salesperson_group()
                user.groups.add(group)

                request.session['new_salesperson_credentials'] = {
                    'name': name,
                    'username': username,
                    'password': password,
                }
            except Exception:
                # DISABLED: We intentionally avoid raising here so adding a salesperson never fails
                # just because login provisioning had an issue.
                pass

            return redirect('vendor_list')

    context = {
        'mode': 'add',
        'status_choices': Vendor.STATUS_CHOICES,
    }
    return render(request, 'vendor_form.html', context)


@login_required(login_url='login')
@permission_required('account.change_vendor', raise_exception=True)
def vendor_edit(request, pk):
    vendor = get_object_or_404(_scope_by_user(Vendor.objects.all(), request), pk=pk)

    if request.method == 'POST':
        vendor.name = request.POST.get('name')
        vendor.contact_name = request.POST.get('contact_name') or ''
        vendor.email = request.POST.get('email') or ''
        vendor.phone = request.POST.get('phone') or ''
        vendor.address = request.POST.get('address') or ''
        vendor.status = request.POST.get('status') or Vendor.STATUS_ACTIVE
        vendor.notes = request.POST.get('notes') or ''
        vendor.save()
        return redirect('vendor_list')

    context = {
        'mode': 'edit',
        'vendor': vendor,
        'status_choices': Vendor.STATUS_CHOICES,
    }
    return render(request, 'vendor_form.html', context)


@login_required(login_url='login')
@permission_required('account.delete_vendor', raise_exception=True)
def vendor_delete(request, pk):
    vendor = get_object_or_404(_scope_by_user(Vendor.objects.all(), request), pk=pk)
    if request.method == 'POST':
        vendor.delete()
        return redirect('vendor_list')
    return render(request, 'vendor_delete_confirm.html', {'vendor': vendor})


# ===============================
# Department dashboards
# ===============================

@login_required(login_url='login')
@permission_required('auth.view_user', raise_exception=True)
def admin_dashboard(request):
    user_count = User.objects.count()
    product_count = Product.objects.count()
    supplier_count = Supplier.objects.count()
    vendor_count = Vendor.objects.count()

    context = {
        'user_count': user_count,
        'product_count': product_count,
        'supplier_count': supplier_count,
        'vendor_count': vendor_count,
    }
    return render(request, 'admin_dashboard.html', context)


@login_required(login_url='login')
@permission_required('account.view_supplier', raise_exception=True)
def purchasing_dashboard(request):
    supplier_count = Supplier.objects.count()
    active_suppliers = Supplier.objects.filter(status=Supplier.STATUS_ACTIVE).count()
    upcoming_expiring_inventory = Inventory.objects.filter(
        exp_date__gte=timezone.now().date(),
        exp_date__lte=timezone.now().date() + timezone.timedelta(days=30),
    ).count()

    # Product–supplier linkage KPIs
    products_with_supplier_ids = ProductSupplier.objects.values_list('product_id', flat=True).distinct()
    products_without_supplier = Product.objects.exclude(id__in=products_with_supplier_ids).count()

    # Low stock products (using reorder_level when set, otherwise a small default threshold)
    low_stock_count = 0
    for p in Product.objects.all():
        threshold = p.reorder_level or 5
        if (p.stock_quantity or 0) <= threshold:
            low_stock_count += 1

    context = {
        'supplier_count': supplier_count,
        'active_suppliers': active_suppliers,
        'upcoming_expiring_inventory': upcoming_expiring_inventory,
        'products_without_supplier': products_without_supplier,
        'low_stock_count': low_stock_count,
    }
    return render(request, 'purchasing_dashboard.html', context)


@login_required(login_url='login')
@permission_required('account.view_product', raise_exception=True)
def product_detail(request, pk):
    product = get_object_or_404(Product, pk=pk)

    stock_logs = StockLog.objects.filter(product=product).order_by('-timestamp')[:50]

    sales = Sale.objects.filter(product=product).order_by('-sale_date', '-id')
    sales = _scope_by_user(sales, request)
    sales = sales[:50]

    suppliers = ProductSupplier.objects.select_related('supplier').filter(product=product)
    if not request.user.is_superuser:
        suppliers = suppliers.filter(supplier__created_by=request.user)

    context = {
        'product': product,
        'stock_logs': stock_logs,
        'sales': sales,
        'product_suppliers': suppliers,
    }
    return render(request, 'product_detail.html', context)


@login_required(login_url='login')
@permission_required('account.view_sale', raise_exception=True)
def sales_dashboard(request):
    today = timezone.now().date()
    last_30_days = today - timezone.timedelta(days=30)
    recent_sales = Sale.objects.filter(sale_date__gte=last_30_days)
    total_sales_amount = recent_sales.aggregate(total=Sum('total_amount'))['total'] or 0
    sale_count = recent_sales.count()

    # Opportunity pipeline metrics for sales department
    open_opps = Opportunity.objects.exclude(stage__in=[
        Opportunity.STAGE_WON,
        Opportunity.STAGE_LOST,
    ])
    pipeline_total = 0
    stage_summary = {}
    for opp in open_opps:
        ev = opp.expected_value
        pipeline_total += ev
        stage_summary.setdefault(opp.stage, 0)
        stage_summary[opp.stage] += ev

    # Won vs lost opportunities in last 30 days
    recent_opps = Opportunity.objects.filter(expected_close_date__range=(last_30_days, today))
    won_count = recent_opps.filter(stage=Opportunity.STAGE_WON).count()
    lost_count = recent_opps.filter(stage=Opportunity.STAGE_LOST).count()

    context = {
        'sale_count': sale_count,
        'total_sales_amount': total_sales_amount,
        'pipeline_total': pipeline_total,
        'stage_summary': stage_summary,
        'won_count': won_count,
        'lost_count': lost_count,
    }
    return render(request, 'sales_dashboard.html', context)


@login_required(login_url='login')
@permission_required('account.view_product', raise_exception=True)
def product_department_dashboard(request):
    total_products = Product.objects.count()
    active_products = Product.objects.filter(is_active=True).count()

    context = {
        'total_products': total_products,
        'active_products': active_products,
    }
    return render(request, 'product_department_dashboard.html', context)


@login_required(login_url='login')
@permission_required('account.view_product', raise_exception=True)
def customizations_dashboard(request):
    # For now, show real counts from other modules instead of fake numbers
    total_products = Product.objects.count()
    total_inventory = Inventory.objects.count()

    context = {
        'total_products': total_products,
        'total_inventory': total_inventory,
    }
    return render(request, 'customizations_dashboard.html', context)


@login_required(login_url='login')
@permission_required('account.view_inventory', raise_exception=True)
def distribution_dashboard(request):
    # Use customer-related info from inventory as a proxy for distribution reach
    total_customers = Inventory.objects.exclude(customer_name__isnull=True).exclude(customer_name__exact='').values('customer_name').distinct().count()
    total_devices = Inventory.objects.count()

    context = {
        'total_customers': total_customers,
        'total_devices': total_devices,
    }
    return render(request, 'distribution_dashboard.html', context)


# ===============================
# Sales management & reporting
# ===============================

@login_required(login_url='login')
@permission_required('account.view_sale', raise_exception=True)
def sale_list(request):
    sales = Sale.objects.select_related('product', 'customer', 'created_by').order_by('-sale_date', '-id')
    sales = _scope_by_user(sales, request)

    # NOTE: Default to empty strings so templates don't render Python None as the literal text "None"
    # (which breaks Export CSV links by sending product=None/customer=None/status=None).
    product_id = request.GET.get('product') or ''
    customer_id = request.GET.get('customer') or ''
    status = request.GET.get('status') or ''

    if product_id:
        sales = sales.filter(product_id=product_id)
    if customer_id:
        sales = sales.filter(customer_id=customer_id)
    if status:
        sales = sales.filter(status=status)

    products = Product.objects.all().order_by('name')
    customers = _scope_by_user(Customer.objects.all().order_by('name'), request)
    total_amount = sales.aggregate(total=Sum('total_amount'))['total'] or 0

    context = {
        'sales': sales,
        'products': products,
        'customers': customers,
        'selected_product_id': product_id,
        'selected_customer_id': customer_id,
        'selected_status': status,
        'total_amount': total_amount,
        'status_choices': Sale.STATUS_CHOICES,
    }
    return render(request, 'sale_list.html', context)


@login_required(login_url='login')
@permission_required('account.add_sale', raise_exception=True)
def sale_add(request):
    products = Product.objects.filter(is_active=True).order_by('name')

    # Allow pre-filling customer_name from query string (e.g. from salesperson list)
    initial_customer_name = request.GET.get('customer_name', '').strip()

    if request.method == 'POST':
        product_id = request.POST.get('product')
        customer_name = request.POST.get('customer_name') or ''
        quantity = int(request.POST.get('quantity') or 1)
        unit_price = request.POST.get('unit_price')
        sale_date_str = request.POST.get('sale_date')
        discount_percent = request.POST.get('discount_percent') or '0'
        tax_percent = request.POST.get('tax_percent') or '0'
        status = request.POST.get('status') or Sale.STATUS_CONFIRMED
        is_paid = bool(request.POST.get('is_paid'))
        notes = request.POST.get('notes') or ''

        product = get_object_or_404(Product, pk=product_id)
        customer = None

        if not unit_price:
            unit_price = product.unit_price

        sale = Sale(
            created_by=request.user,
            product=product,
            customer=customer,
            customer_name=customer_name,
            quantity=quantity,
            unit_price=unit_price,
            discount_percent=discount_percent,
            tax_percent=tax_percent,
            status=status,
            is_paid=is_paid,
            notes=notes,
        )
        if sale_date_str:
            try:
                sale.sale_date = timezone.datetime.strptime(sale_date_str, "%Y-%m-%d").date()
            except ValueError:
                pass
        sale.save()

        # Decrease stock and log movement
        old_quantity = product.stock_quantity or 0
        new_quantity = max(0, old_quantity - quantity)
        quantity_change = new_quantity - old_quantity  # negative or zero
        if quantity_change != 0:
            product.stock_quantity = new_quantity
            product.save()

            StockLog.objects.create(
                product=product,
                user=request.user,
                action=StockLog.ACTION_SALE,
                quantity_change=quantity_change,
                previous_quantity=old_quantity,
                new_quantity=new_quantity,
                snapshot_product_name=product.name,
                snapshot_sku=product.sku,
                notes=f"Stock reduced due to sale ID {sale.id}",
            )

        return redirect('sale_list')

    context = {
        'products': products,
        'mode': 'add',
        'status_choices': Sale.STATUS_CHOICES,
        'prefill_customer_name': initial_customer_name,
        'salesperson_username': request.user.username,
    }
    return render(request, 'sale_form.html', context)


@login_required(login_url='login')
@permission_required('account.change_sale', raise_exception=True)
def sale_edit(request, pk):
    sale = get_object_or_404(_scope_by_user(Sale.objects.all(), request), pk=pk)

    products = Product.objects.filter(is_active=True).order_by('name')

    if request.method == 'POST':
        customer_name = request.POST.get('customer_name') or ''
        unit_price = request.POST.get('unit_price') or sale.unit_price
        discount_percent = request.POST.get('discount_percent') or sale.discount_percent
        tax_percent = request.POST.get('tax_percent') or sale.tax_percent
        status = request.POST.get('status') or sale.status
        is_paid = bool(request.POST.get('is_paid'))
        sale_date_str = request.POST.get('sale_date')
        notes = request.POST.get('notes') or ''

        # Vendor/customer dropdown removed from form; preserve existing FK and only update free-text name.
        if customer_name.strip():
            sale.customer_name = customer_name
        sale.unit_price = unit_price
        sale.discount_percent = discount_percent
        sale.tax_percent = tax_percent
        sale.status = status
        sale.is_paid = is_paid
        sale.notes = notes
        if sale_date_str:
            try:
                sale.sale_date = timezone.datetime.strptime(sale_date_str, "%Y-%m-%d").date()
            except ValueError:
                pass
        sale.save()
        return redirect('sale_list')

    context = {
        'mode': 'edit',
        'sale': sale,
        'products': products,
        'status_choices': Sale.STATUS_CHOICES,
        'prefill_customer_name': '',
        'salesperson_username': request.user.username,
    }
    return render(request, 'sale_form.html', context)


@login_required(login_url='login')
@permission_required('account.delete_sale', raise_exception=True)
def sale_delete(request, pk):
    sale = get_object_or_404(_scope_by_user(Sale.objects.all(), request), pk=pk)
    product = sale.product

    if request.method == 'POST':
        # restore stock only for non-cancelled sales
        if sale.status != Sale.STATUS_CANCELLED and sale.quantity:
            old_quantity = product.stock_quantity or 0
            new_quantity = old_quantity + sale.quantity
            product.stock_quantity = new_quantity
            product.save()

            StockLog.objects.create(
                product=product,
                user=request.user,
                action=StockLog.ACTION_ADJUST,
                quantity_change=sale.quantity,
                previous_quantity=old_quantity,
                new_quantity=new_quantity,
                snapshot_product_name=product.name,
                snapshot_sku=product.sku,
                notes=f"Stock restored due to deletion of sale ID {sale.id}",
            )

        sale.delete()
        return redirect('sale_list')

    context = {
        'sale': sale,
    }
    return render(request, 'sale_delete_confirm.html', context)


@login_required(login_url='login')
@permission_required('account.view_sale', raise_exception=True)
def sale_invoice(request, pk):
    sale_qs = Sale.objects.select_related('product', 'created_by')
    sale = get_object_or_404(_scope_by_user(sale_qs, request), pk=pk)
    return render(request, 'sale_invoice.html', {'sale': sale})


@login_required(login_url='login')
@permission_required('account.view_stocklog', raise_exception=True)
def stock_log(request):
    logs = StockLog.objects.select_related('product', 'user').order_by('-timestamp')

    context = {
        'logs': logs,
    }
    return render(request, 'stock_log.html', context)


@login_required(login_url='login')
@permission_required('account.view_sale', raise_exception=True)
def sales_report(request):
    """Daily sales amount over the last 30 days (line graph + summary stats)."""
    today = timezone.now().date()
    start_date = today - timezone.timedelta(days=29)

    # Aggregate sales by day
    sales_by_day = (
        Sale.objects.filter(sale_date__range=(start_date, today))
        .values('sale_date')
        .annotate(total=Sum('total_amount'))
        .order_by('sale_date')
    )

    # Build continuous date range so graph doesn't skip days with no sales
    labels = []
    data = []
    totals_by_date = {row['sale_date']: row['total'] for row in sales_by_day}
    current = start_date
    while current <= today:
        labels.append(current.strftime('%Y-%m-%d'))
        data.append(float(totals_by_date.get(current, 0) or 0))
        current += timezone.timedelta(days=1)

    total_sales_amount = sum(data)
    day_count = len(labels) or 1
    sale_count = Sale.objects.filter(sale_date__range=(start_date, today)).count()

    avg_daily_sales = total_sales_amount / day_count if day_count else 0
    max_day_amount = max(data) if data else 0
    min_day_amount = min(data) if data else 0

    context = {
        'labels': labels,
        'data': data,
        'total_sales_amount': total_sales_amount,
        'sale_count': sale_count,
        'avg_daily_sales': avg_daily_sales,
        'max_day_amount': max_day_amount,
        'min_day_amount': min_day_amount,
        'start_date': start_date,
        'end_date': today,
    }
    return render(request, 'sales_report.html', context)


@login_required(login_url='login')
@permission_required('account.view_sale', raise_exception=True)
def sales_by_product_report(request):
    """Aggregate sales by product over a date range (defaults to last 30 days)."""
    today = timezone.now().date()
    start_str = request.GET.get('start')
    end_str = request.GET.get('end')

    if start_str and end_str:
        try:
            start_date = timezone.datetime.strptime(start_str, "%Y-%m-%d").date()
            end_date = timezone.datetime.strptime(end_str, "%Y-%m-%d").date()
        except ValueError:
            start_date = today - timezone.timedelta(days=29)
            end_date = today
    else:
        start_date = today - timezone.timedelta(days=29)
        end_date = today

    qs = (
        Sale.objects.filter(sale_date__range=(start_date, end_date))
        .values('product__id', 'product__name', 'product__sku')
        .annotate(total_amount=Sum('total_amount'), total_qty=Sum('quantity'))
        .order_by('-total_amount')
    )

    rows = list(qs)
    labels = [row['product__name'] or 'Unknown' for row in rows][:10]
    values = [float(row['total_amount'] or 0) for row in rows][:10]

    grand_total = sum((row['total_amount'] or 0 for row in rows)) or 0
    total_qty = sum((row['total_qty'] or 0 for row in rows)) or 0

    context = {
        'rows': rows,
        'labels': labels,
        'values': values,
        'start_date': start_date,
        'end_date': end_date,
        'grand_total': grand_total,
        'total_qty': total_qty,
    }
    return render(request, 'sales_by_product_report.html', context)


@login_required(login_url='login')
@permission_required('account.view_sale', raise_exception=True)
def sales_by_customer_report(request):
    """Aggregate sales by CRM customer or free-text name over a date range."""
    today = timezone.now().date()
    start_str = request.GET.get('start')
    end_str = request.GET.get('end')

    if start_str and end_str:
        try:
            start_date = timezone.datetime.strptime(start_str, "%Y-%m-%d").date()
            end_date = timezone.datetime.strptime(end_str, "%Y-%m-%d").date()
        except ValueError:
            start_date = today - timezone.timedelta(days=29)
            end_date = today
    else:
        start_date = today - timezone.timedelta(days=29)
        end_date = today

    qs = (
        Sale.objects.filter(sale_date__range=(start_date, end_date))
        .values('customer_id', 'customer_name')
        .annotate(total_amount=Sum('total_amount'), total_qty=Sum('quantity'))
        .order_by('-total_amount')
    )

    rows = list(qs)
    labels = [row['customer_name'] or 'Unknown' for row in rows][:10]
    values = [float(row['total_amount'] or 0) for row in rows][:10]

    grand_total = sum((row['total_amount'] or 0 for row in rows)) or 0
    total_qty = sum((row['total_qty'] or 0 for row in rows)) or 0

    context = {
        'rows': rows,
        'labels': labels,
        'values': values,
        'start_date': start_date,
        'end_date': end_date,
        'grand_total': grand_total,
        'total_qty': total_qty,
    }
    return render(request, 'sales_by_customer_report.html', context)


@login_required(login_url='login')
@permission_required('account.view_inventory', raise_exception=True)
def reports_home(request):
    """All reports hub using real data from the system across departments."""
    today = timezone.now().date()

    # Inventory & products
    total_inventory = Inventory.objects.count()
    total_products = Product.objects.count()
    total_suppliers = Supplier.objects.count()
    total_vendors = Vendor.objects.count()

    # Inventory status
    active_inventory = Inventory.objects.filter(exp_date__gte=today).count()
    expiring_soon_inventory = Inventory.objects.filter(
        exp_date__gte=today,
        exp_date__lte=today + timezone.timedelta(days=7),
    ).count()
    expired_inventory = Inventory.objects.filter(exp_date__lt=today).count()

    # Sales & customers
    total_sales_amount = Sale.objects.aggregate(total=Sum('total_amount'))['total'] or 0
    total_sales_count = Sale.objects.count()
    customer_count = Customer.objects.count()
    customers_with_sales = Customer.objects.filter(sales__isnull=False).distinct().count()

    # Pipeline & AR
    from decimal import Decimal as _Dec
    open_opps = Opportunity.objects.exclude(stage__in=[
        Opportunity.STAGE_WON,
        Opportunity.STAGE_LOST,
    ])
    pipeline_total = sum((opp.expected_value for opp in open_opps), _Dec("0.00"))

    outstanding_balance_total = _Dec("0.00")
    confirmed_sales = Sale.objects.filter(status=Sale.STATUS_CONFIRMED)
    for sale in confirmed_sales:
        bal = sale.balance
        if bal > 0:
            outstanding_balance_total += bal

    # Product stock health
    from .models import ProductSupplier  # local import to avoid circular
    products_with_supplier_ids = ProductSupplier.objects.values_list('product_id', flat=True).distinct()
    products_without_supplier = Product.objects.exclude(id__in=products_with_supplier_ids).count()
    low_stock_products = 0
    for p in Product.objects.all():
        threshold = p.reorder_level or 5
        if (p.stock_quantity or 0) <= threshold:
            low_stock_products += 1

    context = {
        'total_inventory': total_inventory,
        'total_products': total_products,
        'total_suppliers': total_suppliers,
        'total_vendors': total_vendors,
        'active_inventory': active_inventory,
        'expiring_soon_inventory': expiring_soon_inventory,
        'expired_inventory': expired_inventory,
        'total_sales_amount': total_sales_amount,
        'total_sales_count': total_sales_count,
        'customer_count': customer_count,
        'customers_with_sales': customers_with_sales,
        'pipeline_total': pipeline_total,
        'outstanding_balance_total': outstanding_balance_total,
        'products_without_supplier': products_without_supplier,
        'low_stock_products': low_stock_products,
    }
    return render(request, 'reports_home.html', context)


# ===============================
# Department-specific reports
# ===============================


@login_required(login_url='login')
@permission_required('auth.view_user', raise_exception=True)
def admin_report(request):
    """System-wide admin analytics: users and core object counts."""
    user_count = User.objects.count()
    staff_count = User.objects.filter(is_staff=True).count()
    superuser_count = User.objects.filter(is_superuser=True).count()

    # Recently joined users (last 30 days)
    today = timezone.now().date()
    last_30 = today - timezone.timedelta(days=30)
    recent_users = User.objects.filter(date_joined__date__gte=last_30).order_by('-date_joined')

    # Object counts
    product_count = Product.objects.count()
    inventory_count = Inventory.objects.count()
    supplier_count = Supplier.objects.count()
    vendor_count = Vendor.objects.count()
    customer_count = Customer.objects.count()
    sale_count = Sale.objects.count()

    context = {
        'user_count': user_count,
        'staff_count': staff_count,
        'superuser_count': superuser_count,
        'recent_users': recent_users,
        'product_count': product_count,
        'inventory_count': inventory_count,
        'supplier_count': supplier_count,
        'vendor_count': vendor_count,
        'customer_count': customer_count,
        'sale_count': sale_count,
    }
    return render(request, 'admin_report.html', context)


@login_required(login_url='login')
@permission_required('account.view_inventory', raise_exception=True)
def inventory_report(request):
    """Detailed inventory analytics: status, technicians, devices, expiry profile."""
    today = timezone.now().date()
    qs = Inventory.objects.all()

    total_inventory = qs.count()
    active_count = qs.filter(exp_date__gte=today).count()
    expiring_soon_count = qs.filter(
        exp_date__gte=today,
        exp_date__lte=today + timezone.timedelta(days=7),
    ).count()
    expired_count = qs.filter(exp_date__lt=today).count()
    no_expiry_count = qs.filter(exp_date__isnull=True).count()

    # Top technicians by inventory count
    top_technicians = (
        qs.exclude(technician_name__isnull=True)
        .exclude(technician_name__exact='')
        .values('technician_name')
        .annotate(total=Count('id'))
        .order_by('-total')[:10]
    )

    # Top customers by device count
    top_customers = (
        qs.exclude(customer_name__isnull=True)
        .exclude(customer_name__exact='')
        .values('customer_name')
        .annotate(total=Count('id'))
        .order_by('-total')[:10]
    )

    context = {
        'total_inventory': total_inventory,
        'active_count': active_count,
        'expiring_soon_count': expiring_soon_count,
        'expired_count': expired_count,
        'no_expiry_count': no_expiry_count,
        'top_technicians': top_technicians,
        'top_customers': top_customers,
    }
    return render(request, 'inventory_report.html', context)


@login_required(login_url='login')
@permission_required('account.view_supplier', raise_exception=True)
def purchasing_report(request):
    """Purchasing analytics: suppliers, activity, and product coverage."""
    suppliers = Supplier.objects.all()
    total_suppliers = suppliers.count()
    active_suppliers = suppliers.filter(status=Supplier.STATUS_ACTIVE).count()
    inactive_suppliers = suppliers.filter(status=Supplier.STATUS_INACTIVE).count()

    # Products per supplier via ProductSupplier bridge
    from .models import ProductSupplier  # local import for clarity
    supplier_products = (
        ProductSupplier.objects
        .values('supplier__id', 'supplier__name')
        .annotate(product_count=Count('product', distinct=True))
        .order_by('-product_count')
    )

    context = {
        'total_suppliers': total_suppliers,
        'active_suppliers': active_suppliers,
        'inactive_suppliers': inactive_suppliers,
        'supplier_products': supplier_products,
    }
    return render(request, 'purchasing_report.html', context)


@login_required(login_url='login')
@permission_required('account.view_product', raise_exception=True)
def product_report(request):
    """Product analytics: stock health and portfolio overview."""
    products = Product.objects.all()
    total_products = products.count()
    active_products = products.filter(is_active=True).count()
    inactive_products = products.filter(is_active=False).count()

    low_stock_products = 0
    total_inventory_value = 0.0
    for p in products:
        threshold = p.reorder_level or 5
        stock = p.stock_quantity or 0
        if stock <= threshold:
            low_stock_products += 1
        if p.unit_price is not None:
            total_inventory_value += float(p.unit_price) * float(stock)

    # Top products by stock value
    top_by_value = []
    for p in products:
        stock = p.stock_quantity or 0
        value = float(p.unit_price or 0) * float(stock)
        if value > 0:
            top_by_value.append({'product': p, 'value': value, 'stock': stock})
    top_by_value = sorted(top_by_value, key=lambda x: x['value'], reverse=True)[:10]

    context = {
        'total_products': total_products,
        'active_products': active_products,
        'inactive_products': inactive_products,
        'low_stock_products': low_stock_products,
        'total_inventory_value': total_inventory_value,
        'top_by_value': top_by_value,
    }
    return render(request, 'product_report.html', context)


@login_required(login_url='login')
@permission_required('account.view_inventory', raise_exception=True)
def distribution_report(request):
    """Distribution analytics: where devices are deployed."""
    qs = Inventory.objects.all()

    total_devices = qs.count()
    named_customers = (
        qs.exclude(customer_name__isnull=True)
        .exclude(customer_name__exact='')
    )
    unique_customers = named_customers.values('customer_name').distinct().count()

    top_customers = (
        named_customers
        .values('customer_name')
        .annotate(device_count=Count('id'))
        .order_by('-device_count')[:10]
    )

    context = {
        'total_devices': total_devices,
        'unique_customers': unique_customers,
        'top_customers': top_customers,
    }
    return render(request, 'distribution_report.html', context)


@login_required(login_url='login')
@permission_required('account.view_inventory', raise_exception=True)
def customizations_report(request):
    """Customizations analytics: how many products/devices can be tailored."""
    total_products = Product.objects.count()
    total_inventory = Inventory.objects.count()

    # As a proxy, use products/inventory counts; can be expanded later with flags.
    context = {
        'total_products': total_products,
        'total_inventory': total_inventory,
    }
    return render(request, 'customizations_report.html', context)


@login_required(login_url='login')
@permission_required('account.view_product', raise_exception=True)
def product_stock_export(request):
    """Export current stock to CSV, honoring ?q filter."""
    qs = Product.objects.all().order_by('name')
    search = request.GET.get('q')
    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(sku__icontains=search)
            | Q(serial_number__icontains=search)
            | Q(mac_address__icontains=search)
        )

    response = redirect('/')  # placeholder, will be replaced below
    from django.http import HttpResponse
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="product_stock.csv"'

    writer = csv.writer(response)
    writer.writerow(['Name', 'SKU', 'Serial no.', 'MAC address', 'Unit price', 'Stock quantity', 'Reorder level', 'Needs reorder', 'Line value'])

    for p in qs:
        threshold = p.reorder_level or 5
        stock = p.stock_quantity or 0
        needs_reorder = 'Yes' if stock <= threshold else 'No'
        unit_price = float(p.unit_price or 0)
        line_value = unit_price * stock
        writer.writerow([
            p.name,
            p.sku,
            p.serial_number,
            p.mac_address,
            unit_price,
            stock,
            threshold,
            needs_reorder,
            f"{line_value:.2f}",
        ])

    return response


# ===============================
# Opportunity management
# ===============================


@login_required(login_url='login')
@permission_required('account.view_opportunity', raise_exception=True)
def opportunity_list(request):
    qs = Opportunity.objects.select_related('customer', 'product', 'owner').order_by('-expected_close_date', '-id')

    # NOTE: Default to empty strings so templates don't render Python None as the literal text "None".
    stage = request.GET.get('stage') or ''
    owner_id = request.GET.get('owner') or ''

    if not request.user.is_superuser:
        qs = qs.filter(owner=request.user)
        owner_id = str(request.user.id)
    customer_id = request.GET.get('customer') or ''
    search = request.GET.get('q') or ''

    if stage:
        qs = qs.filter(stage=stage)
    if owner_id:
        qs = qs.filter(owner_id=owner_id)
    if customer_id:
        qs = qs.filter(customer_id=customer_id)
    if search:
        qs = qs.filter(Q(name__icontains=search) | Q(customer__name__icontains=search))

    pipeline_total = 0
    for opp in qs:
        pipeline_total += opp.expected_value

    customers = _scope_by_user(Customer.objects.all().order_by('name'), request)
    owners = User.objects.all().order_by('first_name', 'username')
    if not request.user.is_superuser:
        owners = owners.filter(pk=request.user.pk)

    context = {
        'opportunities': qs,
        'selected_stage': stage,
        'selected_owner_id': owner_id,
        'selected_customer_id': customer_id,
        'search': search,
        'pipeline_total': pipeline_total,
        'customers': customers,
        'owners': owners,
        'stage_choices': Opportunity.STAGE_CHOICES,
    }
    return render(request, 'opportunity_list.html', context)


@login_required(login_url='login')
@permission_required('account.add_opportunity', raise_exception=True)
def opportunity_add(request):
    customers = _scope_by_user(Customer.objects.all().order_by('name'), request)
    products = Product.objects.all().order_by('name')
    owners = User.objects.all().order_by('first_name', 'username')
    if not request.user.is_superuser:
        owners = owners.filter(pk=request.user.pk)

    if request.method == 'POST':
        name = request.POST.get('name')
        customer_id = request.POST.get('customer')
        product_id = request.POST.get('product')
        estimated_amount = request.POST.get('estimated_amount') or '0'
        probability_percent = request.POST.get('probability_percent') or '0'
        stage = request.POST.get('stage') or Opportunity.STAGE_PROSPECTING
        expected_close_str = request.POST.get('expected_close_date')
        owner_id = request.POST.get('owner') or str(request.user.id)
        if not request.user.is_superuser:
            owner_id = str(request.user.id)
        notes = request.POST.get('notes') or ''

        if name and customer_id:
            customer = get_object_or_404(_scope_by_user(Customer.objects.all(), request), pk=customer_id)
            product = Product.objects.filter(pk=product_id).first() if product_id else None
            owner = User.objects.filter(pk=owner_id).first() if owner_id else request.user

            opp = Opportunity(
                name=name,
                customer=customer,
                product=product,
                estimated_amount=estimated_amount,
                probability_percent=probability_percent,
                stage=stage,
                owner=owner,
                notes=notes,
            )
            if expected_close_str:
                try:
                    opp.expected_close_date = timezone.datetime.strptime(expected_close_str, "%Y-%m-%d").date()
                except ValueError:
                    pass
            opp.save()
            return redirect('opportunity_list')

    context = {
        'mode': 'add',
        'customers': customers,
        'products': products,
        'owners': owners,
        'stage_choices': Opportunity.STAGE_CHOICES,
    }
    return render(request, 'opportunity_form.html', context)


@login_required(login_url='login')
@permission_required('account.change_opportunity', raise_exception=True)
def opportunity_edit(request, pk):
    opp_qs = Opportunity.objects.all()
    if not request.user.is_superuser:
        opp_qs = opp_qs.filter(owner=request.user)
    opp = get_object_or_404(opp_qs, pk=pk)
    customers = _scope_by_user(Customer.objects.all().order_by('name'), request)
    products = Product.objects.all().order_by('name')
    owners = User.objects.all().order_by('first_name', 'username')
    if not request.user.is_superuser:
        owners = owners.filter(pk=request.user.pk)

    if request.method == 'POST':
        name = request.POST.get('name')
        customer_id = request.POST.get('customer')
        product_id = request.POST.get('product')
        estimated_amount = request.POST.get('estimated_amount') or '0'
        probability_percent = request.POST.get('probability_percent') or '0'
        stage = request.POST.get('stage') or opp.stage
        expected_close_str = request.POST.get('expected_close_date')
        owner_id = request.POST.get('owner')
        notes = request.POST.get('notes') or ''

        if name and customer_id:
            opp.name = name
            opp.customer = get_object_or_404(_scope_by_user(Customer.objects.all(), request), pk=customer_id)
            opp.product = Product.objects.filter(pk=product_id).first() if product_id else None
            opp.estimated_amount = estimated_amount
            opp.probability_percent = probability_percent
            opp.stage = stage
            opp.notes = notes
            if owner_id and request.user.is_superuser:
                opp.owner = User.objects.filter(pk=owner_id).first() or opp.owner
            if expected_close_str:
                try:
                    opp.expected_close_date = timezone.datetime.strptime(expected_close_str, "%Y-%m-%d").date()
                except ValueError:
                    pass
            opp.save()
            return redirect('opportunity_detail', pk=opp.pk)

    context = {
        'mode': 'edit',
        'opportunity': opp,
        'customers': customers,
        'products': products,
        'owners': owners,
        'stage_choices': Opportunity.STAGE_CHOICES,
    }
    return render(request, 'opportunity_form.html', context)


@login_required(login_url='login')
@permission_required('account.view_opportunity', raise_exception=True)
def opportunity_detail(request, pk):
    opp_qs = Opportunity.objects.all()
    if not request.user.is_superuser:
        opp_qs = opp_qs.filter(owner=request.user)
    opp = get_object_or_404(opp_qs, pk=pk)
    activities = opp.activities.select_related('customer', 'assigned_to').order_by('completed', 'due_date', 'id')
    related_sales = Sale.objects.filter(customer=opp.customer, product=opp.product).order_by('-sale_date')

    context = {
        'opportunity': opp,
        'activities': activities,
        'related_sales': related_sales,
    }
    return render(request, 'opportunity_detail.html', context)


@login_required(login_url='login')
@permission_required('account.delete_opportunity', raise_exception=True)
def opportunity_delete(request, pk):
    opp_qs = Opportunity.objects.all()
    if not request.user.is_superuser:
        opp_qs = opp_qs.filter(owner=request.user)
    opp = get_object_or_404(opp_qs, pk=pk)
    if request.method == 'POST':
        opp.delete()
        return redirect('opportunity_list')
    return render(request, 'opportunity_delete_confirm.html', {'opportunity': opp})


# ===============================
# Activity management
# ===============================


@login_required(login_url='login')
@permission_required('account.view_activity', raise_exception=True)
def activity_list(request):
    qs = Activity.objects.select_related('customer', 'opportunity', 'assigned_to').order_by('completed', 'due_date', 'id')

    my_only = request.GET.get('mine') == '1'
    if not request.user.is_superuser:
        my_only = True
        qs = qs.filter(assigned_to=request.user)
    # NOTE: Default to empty string to avoid templates emitting status=None in export links.
    status = request.GET.get('status') or ''  # open/completed/all

    if my_only and request.user.is_superuser:
        qs = qs.filter(assigned_to=request.user)
    if status == 'open':
        qs = qs.filter(completed=False)
    elif status == 'completed':
        qs = qs.filter(completed=True)

    context = {
        'activities': qs,
        'my_only': my_only,
        'status': status,
    }
    return render(request, 'activity_list.html', context)


@login_required(login_url='login')
@permission_required('account.add_activity', raise_exception=True)
def activity_add(request):
    customers = _scope_by_user(Customer.objects.all().order_by('name'), request)
    opportunities = Opportunity.objects.all().order_by('name')
    if not request.user.is_superuser:
        opportunities = opportunities.filter(owner=request.user)

    # Allow preselection from query string when coming from detail pages
    initial_customer_id = request.GET.get('customer')
    initial_opportunity_id = request.GET.get('opportunity')

    if request.method == 'POST':
        customer_id = request.POST.get('customer')
        opportunity_id = request.POST.get('opportunity')
        subject = request.POST.get('subject')
        activity_type = request.POST.get('activity_type') or Activity.TYPE_TASK
        due_date_str = request.POST.get('due_date')
        completed = bool(request.POST.get('completed'))
        notes = request.POST.get('notes') or ''

        customer = Customer.objects.filter(pk=customer_id).first() if customer_id else None
        opportunity = Opportunity.objects.filter(pk=opportunity_id).first() if opportunity_id else None

        if subject:
            act = Activity(
                customer=customer,
                opportunity=opportunity,
                assigned_to=request.user,
                created_by=request.user,
                subject=subject,
                activity_type=activity_type,
                completed=completed,
                notes=notes,
            )
            if due_date_str:
                try:
                    act.due_date = timezone.datetime.strptime(due_date_str, "%Y-%m-%d").date()
                except ValueError:
                    pass
            if completed and act.completed_at is None:
                act.completed_at = timezone.now()
            act.save()
            return redirect('activity_list')

    context = {
        'mode': 'add',
        'customers': customers,
        'opportunities': opportunities,
        'initial_customer_id': initial_customer_id,
        'initial_opportunity_id': initial_opportunity_id,
        'type_choices': Activity.TYPE_CHOICES,
    }
    return render(request, 'activity_form.html', context)


@login_required(login_url='login')
@permission_required('account.change_activity', raise_exception=True)
def activity_edit(request, pk):
    activity_qs = Activity.objects.all()
    if not request.user.is_superuser:
        activity_qs = activity_qs.filter(assigned_to=request.user)
    activity = get_object_or_404(activity_qs, pk=pk)
    customers = _scope_by_user(Customer.objects.all().order_by('name'), request)
    opportunities = Opportunity.objects.all().order_by('name')
    if not request.user.is_superuser:
        opportunities = opportunities.filter(owner=request.user)

    if request.method == 'POST':
        customer_id = request.POST.get('customer')
        opportunity_id = request.POST.get('opportunity')
        subject = request.POST.get('subject')
        activity_type = request.POST.get('activity_type') or activity.activity_type
        due_date_str = request.POST.get('due_date')
        completed = bool(request.POST.get('completed'))
        notes = request.POST.get('notes') or ''

        activity.customer = Customer.objects.filter(pk=customer_id).first() if customer_id else None
        activity.opportunity = Opportunity.objects.filter(pk=opportunity_id).first() if opportunity_id else None
        activity.subject = subject or activity.subject
        activity.activity_type = activity_type
        activity.completed = completed
        activity.notes = notes
        if due_date_str:
            try:
                activity.due_date = timezone.datetime.strptime(due_date_str, "%Y-%m-%d").date()
            except ValueError:
                pass
        if completed and activity.completed_at is None:
            activity.completed_at = timezone.now()
        elif not completed:
            activity.completed_at = None
        activity.save()
        return redirect('activity_list')

    context = {
        'mode': 'edit',
        'activity': activity,
        'customers': customers,
        'opportunities': opportunities,
        'type_choices': Activity.TYPE_CHOICES,
    }
    return render(request, 'activity_form.html', context)


@login_required(login_url='login')
@permission_required('account.delete_activity', raise_exception=True)
def activity_delete(request, pk):
    activity_qs = Activity.objects.all()
    if not request.user.is_superuser:
        activity_qs = activity_qs.filter(assigned_to=request.user)
    activity = get_object_or_404(activity_qs, pk=pk)
    if request.method == 'POST':
        activity.delete()
        return redirect('activity_list')
    return render(request, 'activity_delete_confirm.html', {'activity': activity})


# ===============================
# Payments & AR
# ===============================


@login_required(login_url='login')
@permission_required('account.add_payment', raise_exception=True)
def payment_add(request, sale_id):
    sale = get_object_or_404(_scope_by_user(Sale.objects.all(), request), pk=sale_id)

    if request.method == 'POST':
        amount = request.POST.get('amount')
        payment_date_str = request.POST.get('payment_date')
        method = request.POST.get('method') or Payment.METHOD_OTHER
        reference = request.POST.get('reference') or ''
        notes = request.POST.get('notes') or ''

        if amount:
            payment = Payment(
                created_by=request.user,
                sale=sale,
                customer=sale.customer,
                amount=amount,
                method=method,
                reference=reference,
                notes=notes,
            )
            if payment_date_str:
                try:
                    payment.payment_date = timezone.datetime.strptime(payment_date_str, "%Y-%m-%d").date()
                except ValueError:
                    pass
            payment.save()
            return redirect('sale_invoice', pk=sale.id)

    context = {
        'sale': sale,
        'method_choices': Payment.METHOD_CHOICES,
    }
    return render(request, 'payment_form.html', context)


@login_required(login_url='login')
@permission_required('account.view_payment', raise_exception=True)
def payment_list(request):
    payments = Payment.objects.select_related('sale', 'customer').order_by('-payment_date', '-id')
    payments = _scope_by_user(payments, request)

    # NOTE: Default to empty strings so templates don't render Python None as the literal text "None".
    customer_id = request.GET.get('customer') or ''
    method = request.GET.get('method') or ''

    if customer_id:
        payments = payments.filter(customer_id=customer_id)
    if method:
        payments = payments.filter(method=method)

    total_paid = payments.aggregate(total=Sum('amount'))['total'] or 0
    customers = _scope_by_user(Customer.objects.all().order_by('name'), request)

    context = {
        'payments': payments,
        'customers': customers,
        'selected_customer_id': customer_id,
        'selected_method': method,
        'method_choices': Payment.METHOD_CHOICES,
        'total_paid': total_paid,
    }
    return render(request, 'payment_list.html', context)


@login_required(login_url='login')
@permission_required('account.view_sale', raise_exception=True)
def ar_aging_report(request):
    today = timezone.now().date()
    open_sales = Sale.objects.filter(status=Sale.STATUS_CONFIRMED).select_related('customer')

    buckets = {
        '0_30': {'label': '0-30 days', 'total': 0, 'items': []},
        '31_60': {'label': '31-60 days', 'total': 0, 'items': []},
        '61_90': {'label': '61-90 days', 'total': 0, 'items': []},
        '90_plus': {'label': '90+ days', 'total': 0, 'items': []},
    }

    for sale in open_sales:
        balance = sale.balance
        if balance <= 0:
            continue
        age_days = (today - sale.sale_date).days
        if age_days <= 30:
            bucket_key = '0_30'
        elif age_days <= 60:
            bucket_key = '31_60'
        elif age_days <= 90:
            bucket_key = '61_90'
        else:
            bucket_key = '90_plus'

        info = {
            'sale': sale,
            'customer': sale.customer,
            'balance': balance,
            'age_days': age_days,
        }
        buckets[bucket_key]['items'].append(info)
        buckets[bucket_key]['total'] += balance

    context = {
        'buckets': buckets,
        'today': today,
    }
    return render(request, 'ar_aging_report.html', context)


# ===============================
# Product–supplier relations helpers
# ===============================


@login_required(login_url='login')
@permission_required('account.add_productsupplier', raise_exception=True)
def product_supplier_add(request, product_id):
    product = get_object_or_404(Product, pk=product_id)
    suppliers = _scope_by_user(Supplier.objects.all().order_by('name'), request)

    if request.method == 'POST':
        supplier_id = request.POST.get('supplier')
        supplier_sku = request.POST.get('supplier_sku') or ''
        cost_price = request.POST.get('cost_price') or None
        lead_time_days = request.POST.get('lead_time_days') or None
        is_primary = bool(request.POST.get('is_primary'))

        if supplier_id:
            supplier = get_object_or_404(_scope_by_user(Supplier.objects.all(), request), pk=supplier_id)
            ps, created = ProductSupplier.objects.get_or_create(
                product=product,
                supplier=supplier,
                defaults={
                    'supplier_sku': supplier_sku,
                    'cost_price': cost_price,
                    'lead_time_days': lead_time_days or None,
                    'is_primary': is_primary,
                },
            )
            if not created:
                ps.supplier_sku = supplier_sku
                ps.cost_price = cost_price
                ps.lead_time_days = int(lead_time_days) if lead_time_days else None
                ps.is_primary = is_primary
                ps.save()

            if is_primary:
                ProductSupplier.objects.filter(product=product).exclude(pk=ps.pk).update(is_primary=False)

        return redirect('product_detail', pk=product.id)

    context = {
        'product': product,
        'suppliers': suppliers,
    }
    return render(request, 'product_supplier_form.html', context)


@login_required(login_url='login')
@permission_required('account.delete_productsupplier', raise_exception=True)
def product_supplier_delete(request, pk):
    ps = get_object_or_404(ProductSupplier.objects.select_related('product'), pk=pk)
    product_id = ps.product_id
    if request.method == 'POST':
        ps.delete()
        return redirect('product_detail', pk=product_id)
    return render(request, 'product_supplier_delete_confirm.html', {'product_supplier': ps})


@login_required(login_url='login')
@permission_required('account.view_inventory', raise_exception=True)
def inventory_export(request):
    """Export inventory list (including custom columns) to CSV, honoring ?q and ?status filters."""
    qs = Inventory.objects.all().order_by('id')
    qs = _scope_by_user(qs, request)
    status = request.GET.get('status')
    search_query = request.GET.get('q')
    today = timezone.now().date()

    if status == 'active':
        qs = qs.filter(exp_date__gte=today)
    elif status == 'expiring':
        qs = qs.filter(exp_date__gte=today,
                       exp_date__lte=today + timezone.timedelta(days=7))
    elif status == 'expired':
        qs = qs.filter(exp_date__lt=today)

    if search_query:
        qs = qs.filter(
            Q(customer_name__icontains=search_query)
            | Q(customer_address__icontains=search_query)
            | Q(device_name__icontains=search_query)
            | Q(mac_address__icontains=search_query)
            | Q(ip_address__icontains=search_query)
            | Q(technician_name__icontains=search_query)
        )

    from django.http import HttpResponse
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="inventory.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'ID', 'Customer name', 'Customer address', 'Device name', 'Serial no.', 'MAC address',
        'IP address', 'Join date', 'Exp date', 'Technician', 'Extra data (JSON)'
    ])

    for inv in qs:
        writer.writerow([
            inv.id,
            inv.customer_name,
            inv.customer_address,
            inv.device_name,
            inv.serial_number,
            inv.mac_address,
            inv.ip_address,
            inv.join_date,
            inv.exp_date,
            inv.technician_name,
            json.dumps(inv.extra_data or {}),
        ])

    return response


# ===============================
# CSV Export / Import endpoints
# ===============================


def _csv_import_page(request, *, title, back_url, export_url, example_headers, process_row):
    """Shared CSV import handler. process_row should return 'created' or 'updated'."""
    created_count = None
    updated_count = None
    errors = []

    if request.method == 'POST' and request.FILES.get('file'):
        created_count = 0
        updated_count = 0

        f = io.TextIOWrapper(request.FILES['file'].file, encoding='utf-8-sig')
        reader = csv.DictReader(f)

        for line_no, row in enumerate(reader, start=2):
            try:
                outcome = process_row(row)
                if outcome == 'created':
                    created_count += 1
                elif outcome == 'updated':
                    updated_count += 1
            except Exception as e:
                if len(errors) < 50:
                    errors.append(f"Line {line_no}: {e}")

    context = {
        'title': title,
        'back_url': back_url,
        'export_url': export_url,
        'example_headers': example_headers,
        'created_count': created_count,
        'updated_count': updated_count,
        'errors': errors,
    }
    return render(request, 'csv_import.html', context)


# -------- Products --------


@login_required(login_url='login')
@permission_required('account.view_product', raise_exception=True)
def product_export(request):
    qs = Product.objects.all().order_by('name')
    search = request.GET.get('q')
    active = request.GET.get('active')

    if search:
        qs = qs.filter(Q(name__icontains=search) | Q(sku__icontains=search) | Q(serial_number__icontains=search) | Q(mac_address__icontains=search))
    if active == '1':
        qs = qs.filter(is_active=True)
    elif active == '0':
        qs = qs.filter(is_active=False)

    fieldnames = [
        'id', 'sku', 'name', 'serial_number', 'mac_address', 'description',
        'unit_price', 'stock_quantity', 'reorder_level', 'is_active'
    ]
    rows = (
        {
            'id': p.id,
            'sku': p.sku,
            'name': p.name,
            'serial_number': p.serial_number,
            'mac_address': p.mac_address,
            'description': p.description,
            'unit_price': p.unit_price,
            'stock_quantity': p.stock_quantity,
            'reorder_level': p.reorder_level,
            'is_active': 1 if p.is_active else 0,
        }
        for p in qs
    )
    return _csv_dict_response('products.csv', fieldnames, rows)


@login_required(login_url='login')
@permission_required('account.add_product', raise_exception=True)
def product_import(request):
    def process_row(row):
        sku = _row_get(row, 'sku', 'SKU')
        if not sku:
            raise ValueError('Missing sku')

        obj = Product.objects.filter(sku=sku).first()
        is_new = obj is None
        if is_new:
            obj = Product(sku=sku)
            obj.created_by = request.user

        # update-if-present behavior
        name = _row_get(row, 'name', 'Name')
        if name:
            obj.name = name
        serial_number = _row_get(row, 'serial_number', 'serial', 'Serial no.', 'Serial No.')
        if serial_number or is_new:
            obj.serial_number = serial_number
        mac_address = _row_get(row, 'mac_address', 'mac', 'MAC address', 'MAC Address')
        if mac_address or is_new:
            obj.mac_address = mac_address
        description = _row_get(row, 'description', 'Description')
        if description or is_new:
            obj.description = description

        unit_price = _parse_decimal(_row_get(row, 'unit_price', 'Unit price'), default=None)
        if unit_price is not None:
            obj.unit_price = unit_price
        stock_quantity = _parse_int(_row_get(row, 'stock_quantity', 'Stock quantity'), default=None)
        if stock_quantity is not None:
            obj.stock_quantity = stock_quantity
        reorder_level = _parse_int(_row_get(row, 'reorder_level', 'Reorder level'), default=None)
        if reorder_level is not None:
            obj.reorder_level = reorder_level
        is_active = _row_get(row, 'is_active', 'Active')
        if is_active != '':
            obj.is_active = _parse_bool(is_active, default=obj.is_active if not is_new else True)

        obj.save()
        return 'created' if is_new else 'updated'

    return _csv_import_page(
        request,
        title='Import Products (CSV)',
        back_url=reverse('product_list'),
        export_url=reverse('product_export'),
        example_headers=['sku', 'name', 'serial_number', 'mac_address', 'description', 'unit_price', 'stock_quantity', 'reorder_level', 'is_active'],
        process_row=process_row,
    )


# -------- Inventory --------


@login_required(login_url='login')
@permission_required('account.add_inventory', raise_exception=True)
def inventory_import(request):
    def process_row(row):
        inv_id = _parse_int(_row_get(row, 'id', 'ID'), default=None)

        if inv_id is not None:
            qs = _scope_by_user(Inventory.objects.all(), request)
            inv = qs.filter(pk=inv_id).first()
            if not inv:
                raise ValueError(f'Inventory ID {inv_id} not found or not accessible')
            is_new = False
        else:
            inv = Inventory(created_by=request.user)
            is_new = True

        inv.customer_name = _row_get(row, 'customer_name', 'Customer name', default=inv.customer_name)
        inv.customer_address = _row_get(row, 'customer_address', 'Customer address', default=inv.customer_address)
        inv.device_name = _row_get(row, 'device_name', 'Device name', default=inv.device_name)
        inv.serial_number = _row_get(row, 'serial_number', 'Serial no.', 'Serial No.', default=inv.serial_number)
        inv.mac_address = _row_get(row, 'mac_address', 'MAC address', 'MAC Address', default=inv.mac_address)
        inv.ip_address = _row_get(row, 'ip_address', 'IP address', 'IP Address', default=inv.ip_address)
        inv.technician_name = _row_get(row, 'technician_name', 'Technician', default=inv.technician_name)

        join_date = _parse_date_ymd(_row_get(row, 'join_date', 'Join date'), default=None)
        if join_date is not None:
            inv.join_date = join_date
        exp_date = _parse_date_ymd(_row_get(row, 'exp_date', 'Exp date'), default=None)
        if exp_date is not None:
            inv.exp_date = exp_date

        extra_raw = _row_get(row, 'extra_data', 'Extra data (JSON)')
        if extra_raw:
            try:
                inv.extra_data = json.loads(extra_raw)
            except json.JSONDecodeError:
                # Keep old extra_data if JSON is invalid
                pass

        inv.save()
        return 'created' if is_new else 'updated'

    return _csv_import_page(
        request,
        title='Import Inventory (CSV)',
        back_url=reverse('inventory_list'),
        export_url=reverse('inventory_export'),
        example_headers=['ID', 'Customer name', 'Customer address', 'Device name', 'Serial no.', 'MAC address', 'IP address', 'Join date', 'Exp date', 'Technician', 'Extra data (JSON)'],
        process_row=process_row,
    )


# -------- Customers --------


@login_required(login_url='login')
@permission_required('account.view_customer', raise_exception=True)
def customer_export(request):
    qs = _scope_by_user(Customer.objects.all().order_by('name'), request)
    search = request.GET.get('q')
    if search:
        qs = qs.filter(Q(name__icontains=search) | Q(email__icontains=search) | Q(phone__icontains=search))

    fieldnames = ['id', 'name', 'email', 'phone', 'address', 'notes']
    rows = (
        {
            'id': c.id,
            'name': c.name,
            'email': c.email,
            'phone': c.phone,
            'address': c.address,
            'notes': c.notes,
        }
        for c in qs
    )
    return _csv_dict_response('customers.csv', fieldnames, rows)


@login_required(login_url='login')
@permission_required('account.add_customer', raise_exception=True)
def customer_import(request):
    def process_row(row):
        qs = _scope_by_user(Customer.objects.all(), request)
        customer_id = _parse_int(_row_get(row, 'id', 'ID'), default=None)
        email = _row_get(row, 'email', 'Email')
        name = _row_get(row, 'name', 'Name')

        obj = None
        if customer_id is not None:
            obj = qs.filter(pk=customer_id).first()
        if obj is None and email:
            obj = qs.filter(email__iexact=email).first()
        if obj is None and name:
            obj = qs.filter(name__iexact=name).first()

        is_new = obj is None
        if is_new:
            if not name:
                raise ValueError('Missing name')
            obj = Customer(created_by=request.user)
            obj.name = name

        if name:
            obj.name = name
        if email or is_new:
            obj.email = email
        phone = _row_get(row, 'phone', 'Phone')
        if phone or is_new:
            obj.phone = phone
        address = _row_get(row, 'address', 'Address')
        if address or is_new:
            obj.address = address
        notes = _row_get(row, 'notes', 'Notes')
        if notes or is_new:
            obj.notes = notes

        obj.save()
        return 'created' if is_new else 'updated'

    return _csv_import_page(
        request,
        title='Import Customers (CSV)',
        back_url=reverse('customer_list'),
        export_url=reverse('customer_export'),
        example_headers=['id', 'name', 'email', 'phone', 'address', 'notes'],
        process_row=process_row,
    )


# -------- Suppliers --------


@login_required(login_url='login')
@permission_required('account.view_supplier', raise_exception=True)
def supplier_export(request):
    qs = _scope_by_user(Supplier.objects.all().order_by('name'), request)
    status = request.GET.get('status')
    search = request.GET.get('q')

    if status in [Supplier.STATUS_ACTIVE, Supplier.STATUS_INACTIVE]:
        qs = qs.filter(status=status)
    if search:
        qs = qs.filter(Q(name__icontains=search) | Q(contact_name__icontains=search))

    fieldnames = ['id', 'name', 'contact_name', 'email', 'phone', 'address', 'status', 'notes']
    rows = (
        {
            'id': s.id,
            'name': s.name,
            'contact_name': s.contact_name,
            'email': s.email,
            'phone': s.phone,
            'address': s.address,
            'status': s.status,
            'notes': s.notes,
        }
        for s in qs
    )
    return _csv_dict_response('suppliers.csv', fieldnames, rows)


@login_required(login_url='login')
@permission_required('account.add_supplier', raise_exception=True)
def supplier_import(request):
    def process_row(row):
        qs = _scope_by_user(Supplier.objects.all(), request)
        supplier_id = _parse_int(_row_get(row, 'id', 'ID'), default=None)
        name = _row_get(row, 'name', 'Name')

        obj = None
        if supplier_id is not None:
            obj = qs.filter(pk=supplier_id).first()
        if obj is None and name:
            obj = qs.filter(name__iexact=name).first()

        is_new = obj is None
        if is_new:
            if not name:
                raise ValueError('Missing name')
            obj = Supplier(created_by=request.user)
            obj.name = name

        if name:
            obj.name = name
        contact_name = _row_get(row, 'contact_name', 'Contact name', 'Contact')
        if contact_name or is_new:
            obj.contact_name = contact_name
        email = _row_get(row, 'email', 'Email')
        if email or is_new:
            obj.email = email
        phone = _row_get(row, 'phone', 'Phone')
        if phone or is_new:
            obj.phone = phone
        address = _row_get(row, 'address', 'Address')
        if address or is_new:
            obj.address = address
        status = _row_get(row, 'status', 'Status')
        if status:
            obj.status = status
        notes = _row_get(row, 'notes', 'Notes')
        if notes or is_new:
            obj.notes = notes

        obj.save()
        return 'created' if is_new else 'updated'

    return _csv_import_page(
        request,
        title='Import Suppliers (CSV)',
        back_url=reverse('supplier_list'),
        export_url=reverse('supplier_export'),
        example_headers=['id', 'name', 'contact_name', 'email', 'phone', 'address', 'status', 'notes'],
        process_row=process_row,
    )


# -------- Salespeople (Vendor model) --------


@login_required(login_url='login')
@permission_required('account.view_vendor', raise_exception=True)
def salesperson_export(request):
    qs = _scope_by_user(Vendor.objects.all().order_by('name'), request)
    status = request.GET.get('status')
    search = request.GET.get('q')

    if status in [Vendor.STATUS_ACTIVE, Vendor.STATUS_INACTIVE]:
        qs = qs.filter(status=status)
    if search:
        qs = qs.filter(Q(name__icontains=search) | Q(contact_name__icontains=search))

    fieldnames = ['id', 'name', 'contact_name', 'email', 'phone', 'address', 'status', 'notes']
    rows = (
        {
            'id': v.id,
            'name': v.name,
            'contact_name': v.contact_name,
            'email': v.email,
            'phone': v.phone,
            'address': v.address,
            'status': v.status,
            'notes': v.notes,
        }
        for v in qs
    )
    return _csv_dict_response('salespeople.csv', fieldnames, rows)


@login_required(login_url='login')
@permission_required('account.add_vendor', raise_exception=True)
def salesperson_import(request):
    def process_row(row):
        qs = _scope_by_user(Vendor.objects.all(), request)
        salesperson_id = _parse_int(_row_get(row, 'id', 'ID'), default=None)
        name = _row_get(row, 'name', 'Name')

        obj = None
        if salesperson_id is not None:
            obj = qs.filter(pk=salesperson_id).first()
        if obj is None and name:
            obj = qs.filter(name__iexact=name).first()

        is_new = obj is None
        if is_new:
            if not name:
                raise ValueError('Missing name')
            obj = Vendor(created_by=request.user)
            obj.name = name

        if name:
            obj.name = name
        contact_name = _row_get(row, 'contact_name', 'Contact name', 'Contact')
        if contact_name or is_new:
            obj.contact_name = contact_name
        email = _row_get(row, 'email', 'Email')
        if email or is_new:
            obj.email = email
        phone = _row_get(row, 'phone', 'Phone')
        if phone or is_new:
            obj.phone = phone
        address = _row_get(row, 'address', 'Address')
        if address or is_new:
            obj.address = address
        status = _row_get(row, 'status', 'Status')
        if status:
            obj.status = status
        notes = _row_get(row, 'notes', 'Notes')
        if notes or is_new:
            obj.notes = notes

        obj.save()
        return 'created' if is_new else 'updated'

    return _csv_import_page(
        request,
        title='Import Salespeople (CSV)',
        back_url=reverse('vendor_list'),
        export_url=reverse('salesperson_export'),
        example_headers=['id', 'name', 'contact_name', 'email', 'phone', 'address', 'status', 'notes'],
        process_row=process_row,
    )


# -------- Sales --------


@login_required(login_url='login')
@permission_required('account.view_sale', raise_exception=True)
def sale_export(request):
    sales = Sale.objects.select_related('product', 'created_by').order_by('-sale_date', '-id')
    sales = _scope_by_user(sales, request)

    product_id = request.GET.get('product')
    customer_id = request.GET.get('customer')
    status = request.GET.get('status')

    if product_id:
        sales = sales.filter(product_id=product_id)
    if customer_id:
        sales = sales.filter(customer_id=customer_id)
    if status:
        sales = sales.filter(status=status)

    fieldnames = [
        'invoice_number', 'sale_date', 'product_sku', 'quantity', 'unit_price',
        'discount_percent', 'tax_percent', 'status', 'is_paid',
        'customer_name', 'notes', 'salesperson_username'
    ]
    rows = (
        {
            'invoice_number': s.id,
            'sale_date': s.sale_date,
            'product_sku': s.product.sku if s.product_id else '',
            'quantity': s.quantity,
            'unit_price': s.unit_price,
            'discount_percent': s.discount_percent,
            'tax_percent': s.tax_percent,
            'status': s.status,
            'is_paid': 1 if s.is_paid else 0,
            'customer_name': s.customer_name,
            'notes': s.notes,
            'salesperson_username': s.created_by.username if s.created_by_id else '',
        }
        for s in sales
    )
    return _csv_dict_response('sales.csv', fieldnames, rows)


@login_required(login_url='login')
@permission_required('account.add_sale', raise_exception=True)
def sale_import(request):
    def process_row(row):
        invoice_number = _parse_invoice_number(_row_get(row, 'invoice_number', 'Invoice', 'Invoice #'))
        product_sku = _row_get(row, 'product_sku', 'SKU')

        if invoice_number is not None:
            qs = _scope_by_user(Sale.objects.select_related('product'), request)
            sale = qs.filter(pk=invoice_number).first()
            if not sale:
                raise ValueError(f'Invoice {invoice_number} not found or not accessible')
            is_new = False
        else:
            if not product_sku:
                raise ValueError('Missing product_sku for new sale')
            product = Product.objects.filter(sku=product_sku).first()
            if not product:
                raise ValueError(f'Unknown product_sku {product_sku}')

            quantity = _parse_int(_row_get(row, 'quantity', 'Qty'), default=1) or 1
            unit_price = _parse_decimal(_row_get(row, 'unit_price', 'Unit price'), default=None)
            if unit_price is None:
                unit_price = Decimal(product.unit_price or 0)

            sale = Sale(
                created_by=request.user,
                product=product,
                quantity=quantity,
                unit_price=unit_price,
            )
            is_new = True

        # update allowed fields
        customer_name = _row_get(row, 'customer_name', 'Customer', 'Customer name')
        if customer_name:
            sale.customer_name = customer_name
        notes = _row_get(row, 'notes', 'Notes')
        if notes:
            sale.notes = notes

        discount_percent = _parse_decimal(_row_get(row, 'discount_percent', 'Discount (%)', 'Discount'), default=None)
        if discount_percent is not None:
            sale.discount_percent = discount_percent
        tax_percent = _parse_decimal(_row_get(row, 'tax_percent', 'Tax (%)', 'Tax'), default=None)
        if tax_percent is not None:
            sale.tax_percent = tax_percent

        status = _row_get(row, 'status', 'Status')
        if status:
            sale.status = status
        is_paid_raw = _row_get(row, 'is_paid', 'Paid')
        if is_paid_raw != '':
            sale.is_paid = _parse_bool(is_paid_raw, default=sale.is_paid)

        sale_date = _parse_date_ymd(_row_get(row, 'sale_date', 'Date'), default=None)
        if sale_date is not None:
            sale.sale_date = sale_date

        # For existing sales, do not allow changing product or quantity via import
        if not is_new:
            if product_sku and sale.product and sale.product.sku != product_sku:
                raise ValueError('Cannot change product_sku on an existing sale')
            qty = _row_get(row, 'quantity', 'Qty')
            if qty and str(sale.quantity) != str(_parse_int(qty, default=sale.quantity)):
                raise ValueError('Cannot change quantity on an existing sale')

        sale.save()

        # When creating sales via import, mirror stock adjustment + log from sale_add
        if is_new and sale.product_id and sale.quantity:
            product = sale.product
            old_quantity = product.stock_quantity or 0
            new_quantity = max(0, old_quantity - int(sale.quantity or 0))
            quantity_change = new_quantity - old_quantity
            if quantity_change != 0:
                product.stock_quantity = new_quantity
                product.save()
                StockLog.objects.create(
                    product=product,
                    user=request.user,
                    action=StockLog.ACTION_SALE,
                    quantity_change=quantity_change,
                    previous_quantity=old_quantity,
                    new_quantity=new_quantity,
                    snapshot_product_name=product.name,
                    snapshot_sku=product.sku,
                    notes=f"Stock reduced due to imported sale ID {sale.id}",
                )

        return 'created' if is_new else 'updated'

    return _csv_import_page(
        request,
        title='Import Sales (CSV)',
        back_url=reverse('sale_list'),
        export_url=reverse('sale_export'),
        example_headers=['invoice_number', 'sale_date', 'product_sku', 'quantity', 'unit_price', 'discount_percent', 'tax_percent', 'status', 'is_paid', 'customer_name', 'notes'],
        process_row=process_row,
    )


# -------- Payments --------


@login_required(login_url='login')
@permission_required('account.view_payment', raise_exception=True)
def payment_export(request):
    payments = Payment.objects.select_related('sale').order_by('-payment_date', '-id')
    payments = _scope_by_user(payments, request)

    customer_id = request.GET.get('customer')
    method = request.GET.get('method')

    if customer_id:
        payments = payments.filter(customer_id=customer_id)
    if method:
        payments = payments.filter(method=method)

    fieldnames = ['id', 'invoice_number', 'payment_date', 'amount', 'method', 'reference', 'notes']
    rows = (
        {
            'id': p.id,
            'invoice_number': p.sale_id,
            'payment_date': p.payment_date,
            'amount': p.amount,
            'method': p.method,
            'reference': p.reference,
            'notes': p.notes,
        }
        for p in payments
    )
    return _csv_dict_response('payments.csv', fieldnames, rows)


@login_required(login_url='login')
@permission_required('account.add_payment', raise_exception=True)
def payment_import(request):
    def process_row(row):
        payment_id = _parse_int(_row_get(row, 'id', 'ID'), default=None)
        invoice_number = _parse_invoice_number(_row_get(row, 'invoice_number', 'Invoice', 'Invoice #'))
        if invoice_number is None:
            raise ValueError('Missing invoice_number')

        sale_qs = _scope_by_user(Sale.objects.all(), request)
        sale = sale_qs.filter(pk=invoice_number).first()
        if not sale:
            raise ValueError(f'Invoice {invoice_number} not found or not accessible')

        payments_qs = _scope_by_user(Payment.objects.all(), request)
        payment = payments_qs.filter(pk=payment_id).first() if payment_id is not None else None
        is_new = payment is None

        if is_new:
            payment = Payment(created_by=request.user, sale=sale)
        else:
            # keep sale fixed unless blank; always set to the referenced invoice
            payment.sale = sale

        amount = _parse_decimal(_row_get(row, 'amount', 'Amount'), default=None)
        if amount is not None:
            payment.amount = amount

        payment_date = _parse_date_ymd(_row_get(row, 'payment_date', 'Date'), default=None)
        if payment_date is not None:
            payment.payment_date = payment_date

        method = _row_get(row, 'method', 'Method')
        if method:
            payment.method = method

        reference = _row_get(row, 'reference', 'Reference')
        if reference or is_new:
            payment.reference = reference

        notes = _row_get(row, 'notes', 'Notes')
        if notes or is_new:
            payment.notes = notes

        payment.save()
        return 'created' if is_new else 'updated'

    return _csv_import_page(
        request,
        title='Import Payments (CSV)',
        back_url=reverse('payment_list'),
        export_url=reverse('payment_export'),
        example_headers=['id', 'invoice_number', 'payment_date', 'amount', 'method', 'reference', 'notes'],
        process_row=process_row,
    )


# -------- Opportunities --------


@login_required(login_url='login')
@permission_required('account.view_opportunity', raise_exception=True)
def opportunity_export(request):
    qs = Opportunity.objects.select_related('customer', 'product', 'owner').order_by('-expected_close_date', '-id')

    stage = request.GET.get('stage')
    owner_id = request.GET.get('owner')
    customer_id = request.GET.get('customer')
    search = request.GET.get('q')

    if not request.user.is_superuser:
        qs = qs.filter(owner=request.user)

    if stage:
        qs = qs.filter(stage=stage)
    if owner_id and request.user.is_superuser:
        qs = qs.filter(owner_id=owner_id)
    if customer_id:
        qs = qs.filter(customer_id=customer_id)
    if search:
        qs = qs.filter(Q(name__icontains=search) | Q(customer__name__icontains=search))

    fieldnames = ['id', 'name', 'customer_name', 'product_sku', 'stage', 'estimated_amount', 'probability_percent', 'expected_close_date', 'owner_username', 'notes']
    rows = (
        {
            'id': o.id,
            'name': o.name,
            'customer_name': o.customer.name if o.customer_id else '',
            'product_sku': o.product.sku if o.product_id else '',
            'stage': o.stage,
            'estimated_amount': o.estimated_amount,
            'probability_percent': o.probability_percent,
            'expected_close_date': o.expected_close_date,
            'owner_username': o.owner.username if o.owner_id else '',
            'notes': o.notes,
        }
        for o in qs
    )
    return _csv_dict_response('opportunities.csv', fieldnames, rows)


@login_required(login_url='login')
@permission_required('account.add_opportunity', raise_exception=True)
def opportunity_import(request):
    def process_row(row):
        opp_id = _parse_int(_row_get(row, 'id', 'ID'), default=None)

        opp_qs = Opportunity.objects.all()
        if not request.user.is_superuser:
            opp_qs = opp_qs.filter(owner=request.user)

        opp = opp_qs.filter(pk=opp_id).first() if opp_id is not None else None
        is_new = opp is None
        if is_new:
            opp = Opportunity()
            opp.owner = request.user

        name = _row_get(row, 'name', 'Name')
        if name:
            opp.name = name

        customer_name = _row_get(row, 'customer_name', 'Customer')
        if customer_name:
            cust_qs = _scope_by_user(Customer.objects.all(), request)
            customer = cust_qs.filter(name__iexact=customer_name).first()
            if not customer:
                raise ValueError(f'Unknown customer_name {customer_name}')
            opp.customer = customer

        product_sku = _row_get(row, 'product_sku', 'SKU')
        if product_sku:
            product = Product.objects.filter(sku=product_sku).first()
            if not product:
                raise ValueError(f'Unknown product_sku {product_sku}')
            opp.product = product

        stage = _row_get(row, 'stage', 'Stage')
        if stage:
            opp.stage = stage

        est = _parse_decimal(_row_get(row, 'estimated_amount', 'Est. Amount', 'Estimated amount'), default=None)
        if est is not None:
            opp.estimated_amount = est

        prob = _parse_decimal(_row_get(row, 'probability_percent', 'Probability %', 'Probability'), default=None)
        if prob is not None:
            opp.probability_percent = prob

        expected_close = _parse_date_ymd(_row_get(row, 'expected_close_date', 'Expected Close', 'Expected close'), default=None)
        if expected_close is not None:
            opp.expected_close_date = expected_close

        notes = _row_get(row, 'notes', 'Notes')
        if notes or is_new:
            opp.notes = notes

        # owner can be set only by superuser
        owner_username = _row_get(row, 'owner_username', 'Owner')
        if owner_username and request.user.is_superuser:
            owner = User.objects.filter(username=owner_username).first()
            if owner:
                opp.owner = owner

        opp.save()
        return 'created' if is_new else 'updated'

    return _csv_import_page(
        request,
        title='Import Opportunities (CSV)',
        back_url=reverse('opportunity_list'),
        export_url=reverse('opportunity_export'),
        example_headers=['id', 'name', 'customer_name', 'product_sku', 'stage', 'estimated_amount', 'probability_percent', 'expected_close_date', 'owner_username', 'notes'],
        process_row=process_row,
    )


# -------- Activities --------


@login_required(login_url='login')
@permission_required('account.view_activity', raise_exception=True)
def activity_export(request):
    qs = Activity.objects.select_related('customer', 'opportunity', 'assigned_to').order_by('completed', 'due_date', 'id')

    my_only = request.GET.get('mine') == '1'
    status = request.GET.get('status')

    if not request.user.is_superuser:
        qs = qs.filter(assigned_to=request.user)
    elif my_only:
        qs = qs.filter(assigned_to=request.user)

    if status == 'open':
        qs = qs.filter(completed=False)
    elif status == 'completed':
        qs = qs.filter(completed=True)

    fieldnames = ['id', 'activity_type', 'subject', 'customer_name', 'opportunity_name', 'due_date', 'completed', 'assigned_to_username', 'notes']
    rows = (
        {
            'id': a.id,
            'activity_type': a.activity_type,
            'subject': a.subject,
            'customer_name': a.customer.name if a.customer_id else '',
            'opportunity_name': a.opportunity.name if a.opportunity_id else '',
            'due_date': a.due_date,
            'completed': 1 if a.completed else 0,
            'assigned_to_username': a.assigned_to.username if a.assigned_to_id else '',
            'notes': a.notes,
        }
        for a in qs
    )
    return _csv_dict_response('activities.csv', fieldnames, rows)


@login_required(login_url='login')
@permission_required('account.add_activity', raise_exception=True)
def activity_import(request):
    def process_row(row):
        act_id = _parse_int(_row_get(row, 'id', 'ID'), default=None)

        qs = Activity.objects.all()
        if not request.user.is_superuser:
            qs = qs.filter(assigned_to=request.user)

        act = qs.filter(pk=act_id).first() if act_id is not None else None
        is_new = act is None
        if is_new:
            act = Activity()
            act.assigned_to = request.user
            act.created_by = request.user

        subject = _row_get(row, 'subject', 'Subject')
        if subject:
            act.subject = subject

        activity_type = _row_get(row, 'activity_type', 'Type')
        if activity_type:
            act.activity_type = activity_type

        customer_name = _row_get(row, 'customer_name', 'Customer')
        if customer_name:
            cust_qs = _scope_by_user(Customer.objects.all(), request)
            customer = cust_qs.filter(name__iexact=customer_name).first()
            if not customer:
                raise ValueError(f'Unknown customer_name {customer_name}')
            act.customer = customer

        # opportunity by name (optional)
        opportunity_name = _row_get(row, 'opportunity_name', 'Opportunity')
        if opportunity_name:
            opp_qs = Opportunity.objects.all()
            if not request.user.is_superuser:
                opp_qs = opp_qs.filter(owner=request.user)
            opp = opp_qs.filter(name__iexact=opportunity_name).first()
            if opp:
                act.opportunity = opp

        due_date = _parse_date_ymd(_row_get(row, 'due_date', 'Due'), default=None)
        if due_date is not None:
            act.due_date = due_date

        completed_raw = _row_get(row, 'completed', 'Completed?')
        if completed_raw != '':
            act.completed = _parse_bool(completed_raw, default=act.completed)

        notes = _row_get(row, 'notes', 'Notes')
        if notes or is_new:
            act.notes = notes

        # assigned_to can be set only by superuser
        assigned_to_username = _row_get(row, 'assigned_to_username', 'Assigned to')
        if assigned_to_username and request.user.is_superuser:
            u = User.objects.filter(username=assigned_to_username).first()
            if u:
                act.assigned_to = u

        act.save()
        return 'created' if is_new else 'updated'

    return _csv_import_page(
        request,
        title='Import Activities (CSV)',
        back_url=reverse('activity_list'),
        export_url=reverse('activity_export'),
        example_headers=['id', 'activity_type', 'subject', 'customer_name', 'opportunity_name', 'due_date', 'completed', 'assigned_to_username', 'notes'],
        process_row=process_row,
    )


# -------- Logs (export only) --------


@login_required(login_url='login')
@permission_required('account.view_inventorylog', raise_exception=True)
def inventory_log_export(request):
    logs = InventoryLog.objects.select_related('inventory', 'user')
    if not request.user.is_superuser:
        logs = logs.filter(user=request.user)
    logs = logs.order_by('-timestamp')

    fieldnames = [
        'timestamp', 'action', 'inventory_id',
        'customer_name', 'device_name', 'serial_number', 'mac_address', 'ip_address',
        'technician_name', 'join_date', 'exp_date', 'user', 'details'
    ]
    rows = (
        {
            'timestamp': l.timestamp,
            'action': l.action,
            'inventory_id': l.inventory_id,
            'customer_name': l.snapshot_customer_name,
            'device_name': l.snapshot_device_name,
            'serial_number': l.snapshot_serial_number,
            'mac_address': l.snapshot_mac_address,
            'ip_address': l.snapshot_ip_address,
            'technician_name': l.snapshot_technician_name,
            'join_date': l.snapshot_join_date,
            'exp_date': l.snapshot_exp_date,
            'user': l.user.username if l.user_id else '',
            'details': l.details,
        }
        for l in logs
    )
    return _csv_dict_response('inventory_log.csv', fieldnames, rows)


@login_required(login_url='login')
@permission_required('account.view_stocklog', raise_exception=True)
def stock_log_export(request):
    logs = StockLog.objects.select_related('product', 'user').order_by('-timestamp')

    fieldnames = [
        'timestamp', 'action', 'product_sku', 'product_name',
        'quantity_change', 'previous_quantity', 'new_quantity', 'user', 'notes'
    ]
    rows = (
        {
            'timestamp': l.timestamp,
            'action': l.action,
            'product_sku': l.snapshot_sku or (l.product.sku if l.product_id else ''),
            'product_name': l.snapshot_product_name or (l.product.name if l.product_id else ''),
            'quantity_change': l.quantity_change,
            'previous_quantity': l.previous_quantity,
            'new_quantity': l.new_quantity,
            'user': l.user.username if l.user_id else '',
            'notes': l.notes,
        }
        for l in logs
    )
    return _csv_dict_response('stock_log.csv', fieldnames, rows)
