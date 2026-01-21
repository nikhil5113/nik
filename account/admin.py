from django.contrib import admin

from .models import (
    Profile,
    Inventory,
    InventoryLog,
    Product,
    StockLog,
    Customer,
    Supplier,
    Vendor,
    Sale,
    Opportunity,
    Activity,
    Payment,
    ProductSupplier,
)


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "mobile")


@admin.register(Inventory)
class InventoryAdmin(admin.ModelAdmin):
    list_display = ("id", "customer_name", "device_name", "serial_number", "mac_address", "ip_address", "join_date", "exp_date")
    search_fields = ("customer_name", "device_name", "serial_number", "mac_address", "ip_address")


@admin.register(InventoryLog)
class InventoryLogAdmin(admin.ModelAdmin):
    list_display = ("id", "inventory", "user", "action", "timestamp")
    list_filter = ("action", "timestamp")


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "sku", "unit_price", "stock_quantity", "reorder_level", "is_active")
    search_fields = ("name", "sku", "serial_number", "mac_address")


@admin.register(StockLog)
class StockLogAdmin(admin.ModelAdmin):
    list_display = ("product", "user", "action", "quantity_change", "previous_quantity", "new_quantity", "timestamp")
    list_filter = ("action", "timestamp")


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ("name", "email", "phone", "salesperson", "created_at")
    search_fields = ("name", "email", "phone")


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):
    list_display = ("name", "status", "email", "phone")
    list_filter = ("status",)


@admin.register(Vendor)
class VendorAdmin(admin.ModelAdmin):
    list_display = ("name", "status", "email", "phone")
    list_filter = ("status",)


@admin.register(Sale)
class SaleAdmin(admin.ModelAdmin):
    list_display = ("id", "product", "customer", "customer_name", "sale_date", "status", "is_paid", "total_amount")
    list_filter = ("status", "is_paid", "sale_date")
    search_fields = ("customer_name", "product__name", "product__sku")


@admin.register(Opportunity)
class OpportunityAdmin(admin.ModelAdmin):
    list_display = ("name", "customer", "product", "stage", "estimated_amount", "probability_percent", "expected_close_date", "owner")
    list_filter = ("stage", "owner")
    search_fields = ("name", "customer__name", "product__name")


@admin.register(Activity)
class ActivityAdmin(admin.ModelAdmin):
    list_display = ("subject", "activity_type", "customer", "opportunity", "assigned_to", "due_date", "completed")
    list_filter = ("activity_type", "completed", "due_date")
    search_fields = ("subject", "customer__name", "opportunity__name")


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("id", "sale", "customer", "amount", "payment_date", "method")
    list_filter = ("method", "payment_date")


@admin.register(ProductSupplier)
class ProductSupplierAdmin(admin.ModelAdmin):
    list_display = ("product", "supplier", "supplier_sku", "cost_price", "lead_time_days", "is_primary")
    list_filter = ("is_primary",)
