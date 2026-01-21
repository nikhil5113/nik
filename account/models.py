from django.db import models
from django.db.models import Sum, Max
from django.contrib.auth.models import User
from django.utils import timezone
from decimal import Decimal


class Profile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    mobile = models.CharField(max_length=15)

    def __str__(self):
        return self.user.username


class Inventory(models.Model):
    # s.no will be the automatic primary key `id`
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='inventories_created')

    customer_name = models.CharField(max_length=150, null=True, blank=True)
    customer_address = models.TextField(null=True, blank=True)
    device_name = models.CharField(max_length=150, null=True, blank=True)
    serial_number = models.CharField(max_length=100, null=True, blank=True)
    mac_address = models.CharField(max_length=50, null=True, blank=True)
    ip_address = models.GenericIPAddressField(protocol="both", null=True, blank=True)
    join_date = models.DateField(null=True, blank=True)
    exp_date = models.DateField(null=True, blank=True)
    technician_name = models.CharField(max_length=150, null=True, blank=True)
    extra_data = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"{self.customer_name} - {self.device_name}"


class InventoryLog(models.Model):
    ACTION_ADD = 'add'
    ACTION_EDIT = 'edit'
    ACTION_DELETE = 'delete'

    ACTION_CHOICES = [
        (ACTION_ADD, 'Added'),
        (ACTION_EDIT, 'Edited'),
        (ACTION_DELETE, 'Deleted'),
    ]

    inventory = models.ForeignKey(Inventory, null=True, blank=True, on_delete=models.SET_NULL)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=10, choices=ACTION_CHOICES)
    timestamp = models.DateTimeField(auto_now_add=True)
    details = models.TextField(blank=True)

    # snapshot of key inventory fields at time of action (so deletes still show data)
    snapshot_customer_name = models.CharField(max_length=150, null=True, blank=True)
    snapshot_device_name = models.CharField(max_length=150, null=True, blank=True)
    snapshot_serial_number = models.CharField(max_length=100, null=True, blank=True)
    snapshot_mac_address = models.CharField(max_length=50, null=True, blank=True)
    snapshot_ip_address = models.GenericIPAddressField(protocol="both", null=True, blank=True)
    snapshot_technician_name = models.CharField(max_length=150, null=True, blank=True)
    snapshot_join_date = models.DateField(null=True, blank=True)
    snapshot_exp_date = models.DateField(null=True, blank=True)

    def __str__(self):
        inv = self.inventory if self.inventory else 'Unknown inventory'
        user = self.user.username if self.user else 'Unknown user'
        return f"{user} {self.get_action_display()} {inv} at {self.timestamp} - {self.details}"


class Product(models.Model):
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='products_created')

    name = models.CharField(max_length=200)
    sku = models.CharField(max_length=100, unique=True)
    serial_number = models.CharField(max_length=100, blank=True)
    mac_address = models.CharField(max_length=50, blank=True)
    description = models.TextField(blank=True)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    stock_quantity = models.PositiveIntegerField(default=0)
    reorder_level = models.PositiveIntegerField(default=0, help_text="When stock <= this level, product is considered low stock")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.name} ({self.sku})"


class StockLog(models.Model):
    ACTION_INITIAL = 'initial'
    ACTION_RESTOCK = 'restock'
    ACTION_ADJUST = 'adjust'
    ACTION_SALE = 'sale'

    ACTION_CHOICES = [
        (ACTION_INITIAL, 'Initial stock'),
        (ACTION_RESTOCK, 'Restock'),
        (ACTION_ADJUST, 'Adjustment'),
        (ACTION_SALE, 'Sale'),
    ]

    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.SET_NULL)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    quantity_change = models.IntegerField(help_text="Positive for additions, negative for removals")
    previous_quantity = models.IntegerField()
    new_quantity = models.IntegerField()
    timestamp = models.DateTimeField(auto_now_add=True)
    notes = models.TextField(blank=True)

    snapshot_product_name = models.CharField(max_length=200, null=True, blank=True)
    snapshot_sku = models.CharField(max_length=100, null=True, blank=True)

    def __str__(self):
        product_name = self.snapshot_product_name or (self.product.name if self.product else 'Unknown product')
        user = self.user.username if self.user else 'System'
        return f"{user} {self.get_action_display()} {product_name} ({self.quantity_change}) at {self.timestamp}"


class Customer(models.Model):
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='customers_created')

    name = models.CharField(max_length=200)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    address = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    salesperson = models.ForeignKey('Vendor', null=True, blank=True, on_delete=models.SET_NULL, related_name='customers')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name or f"Customer #{self.id}"


class Supplier(models.Model):
    STATUS_ACTIVE = "active"
    STATUS_INACTIVE = "inactive"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_INACTIVE, "Inactive"),
    ]

    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='suppliers_created')

    name = models.CharField(max_length=200)
    contact_name = models.CharField(max_length=150, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    address = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class Vendor(models.Model):
    STATUS_ACTIVE = "active"
    STATUS_INACTIVE = "inactive"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_INACTIVE, "Inactive"),
    ]

    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='vendors_created')

    # Optional link to the Django auth user account used by this salesperson to login.
    # This is populated when creating a salesperson via the UI (vendor_add).
    user = models.OneToOneField(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='salesperson_vendor')

    name = models.CharField(max_length=200)
    contact_name = models.CharField(max_length=150, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    address = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class Sale(models.Model):
    STATUS_DRAFT = "draft"
    STATUS_CONFIRMED = "confirmed"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_CONFIRMED, "Confirmed"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='sales_created')

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="sales")
    customer = models.ForeignKey('Customer', null=True, blank=True, on_delete=models.SET_NULL, related_name='sales')
    customer_name = models.CharField(max_length=200, blank=True)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)

    discount_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, editable=False)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_CONFIRMED)
    is_paid = models.BooleanField(default=False)
    payment_date = models.DateField(null=True, blank=True)

    sale_date = models.DateField(default=timezone.now)
    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if self.unit_price is None:
            self.unit_price = self.product.unit_price

        # Ensure numeric types for calculations (avoid string * Decimal issues)
        unit_price = Decimal(self.unit_price or 0)
        quantity = int(self.quantity or 0)
        base = unit_price * quantity

        discount_rate = Decimal(self.discount_percent or 0)
        tax_rate = Decimal(self.tax_percent or 0)

        discount_amount = (base * discount_rate) / Decimal("100") if discount_rate else Decimal("0")
        taxable = base - discount_amount
        self.tax_amount = (taxable * tax_rate) / Decimal("100") if tax_rate else Decimal("0")
        self.total_amount = taxable + self.tax_amount

        # Ensure customer_name is always filled for reporting
        if self.customer and not self.customer_name:
            self.customer_name = self.customer.name

        super().save(*args, **kwargs)

    def __str__(self):
        return f"Sale #{self.id} - {self.product} x {self.quantity} on {self.sale_date}"

    @property
    def total_paid(self):
        """Total of all payments recorded against this sale."""
        total = self.payments.aggregate(total=Sum('amount'))['total'] or Decimal("0.00")
        return total

    @property
    def balance(self):
        """Outstanding balance for this sale (total_amount - total_paid)."""
        return (self.total_amount or Decimal("0.00")) - (self.total_paid or Decimal("0.00"))


class Opportunity(models.Model):
    STAGE_PROSPECTING = "prospecting"
    STAGE_QUALIFICATION = "qualification"
    STAGE_PROPOSAL = "proposal"
    STAGE_NEGOTIATION = "negotiation"
    STAGE_WON = "won"
    STAGE_LOST = "lost"

    STAGE_CHOICES = [
        (STAGE_PROSPECTING, "Prospecting"),
        (STAGE_QUALIFICATION, "Qualification"),
        (STAGE_PROPOSAL, "Proposal"),
        (STAGE_NEGOTIATION, "Negotiation"),
        (STAGE_WON, "Won"),
        (STAGE_LOST, "Lost"),
    ]

    name = models.CharField(max_length=255)
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name="opportunities")
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.SET_NULL, related_name="opportunities")

    estimated_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    probability_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    expected_close_date = models.DateField(null=True, blank=True)

    stage = models.CharField(max_length=30, choices=STAGE_CHOICES, default=STAGE_PROSPECTING)
    owner = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="owned_opportunities")

    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def expected_value(self):
        """Probability-weighted value (estimated_amount * probability/100)."""
        return (self.estimated_amount or Decimal("0.00")) * (self.probability_percent or Decimal("0.00")) / Decimal("100.00")

    def __str__(self):
        return f"Opportunity #{self.id} - {self.name}"


class Activity(models.Model):
    TYPE_CALL = "call"
    TYPE_EMAIL = "email"
    TYPE_MEETING = "meeting"
    TYPE_TASK = "task"
    TYPE_OTHER = "other"

    TYPE_CHOICES = [
        (TYPE_CALL, "Call"),
        (TYPE_EMAIL, "Email"),
        (TYPE_MEETING, "Meeting"),
        (TYPE_TASK, "Task"),
        (TYPE_OTHER, "Other"),
    ]

    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.CASCADE, related_name="activities")
    opportunity = models.ForeignKey(Opportunity, null=True, blank=True, on_delete=models.CASCADE, related_name="activities")
    assigned_to = models.ForeignKey(User, on_delete=models.CASCADE, related_name="assigned_activities")
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_activities")

    subject = models.CharField(max_length=255)
    activity_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default=TYPE_TASK)
    due_date = models.DateField(null=True, blank=True)
    completed = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Activity #{self.id} - {self.subject}"


class Payment(models.Model):
    METHOD_CASH = "cash"
    METHOD_CARD = "card"
    METHOD_BANK = "bank"
    METHOD_OTHER = "other"

    METHOD_CHOICES = [
        (METHOD_CASH, "Cash"),
        (METHOD_CARD, "Card"),
        (METHOD_BANK, "Bank transfer"),
        (METHOD_OTHER, "Other"),
    ]

    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='payments_created')

    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="payments")
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.SET_NULL, related_name="payments")

    amount = models.DecimalField(max_digits=12, decimal_places=2)
    payment_date = models.DateField(default=timezone.now)
    method = models.CharField(max_length=20, choices=METHOD_CHOICES, default=METHOD_OTHER)
    reference = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        # Default customer from sale if not explicitly set
        if self.sale and self.customer is None:
            self.customer = self.sale.customer
        super().save(*args, **kwargs)
        self._recalculate_sale_payment_state()

    def _recalculate_sale_payment_state(self):
        """Update related sale's is_paid/payment_date based on all payments."""
        if not self.sale_id:
            return
        agg = self.sale.payments.aggregate(
            total_paid=Sum('amount'),
            latest_payment_date=Max('payment_date'),
        )
        total_paid = agg['total_paid'] or Decimal("0.00")
        latest_payment_date = agg['latest_payment_date']

        sale = self.sale
        total_amount = sale.total_amount or Decimal("0.00")
        sale.is_paid = total_paid >= total_amount and total_amount > Decimal("0.00")
        sale.payment_date = latest_payment_date if sale.is_paid else None
        # Ensure updated_at is refreshed as well
        sale.save(update_fields=['is_paid', 'payment_date', 'updated_at'])

    def __str__(self):
        return f"Payment #{self.id} - {self.amount} for Sale #{self.sale_id}"


class ProductSupplier(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="product_suppliers")
    supplier = models.ForeignKey(Supplier, on_delete=models.CASCADE, related_name="product_suppliers")

    supplier_sku = models.CharField(max_length=100, blank=True)
    cost_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    lead_time_days = models.PositiveIntegerField(null=True, blank=True, help_text="Typical lead time in days")
    is_primary = models.BooleanField(default=False)

    class Meta:
        unique_together = ('product', 'supplier')

    def __str__(self):
        return f"{self.product} - {self.supplier}"
