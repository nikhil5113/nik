from django.urls import path
from django.views.generic import RedirectView
from . import views

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('dashboard/', RedirectView.as_view(pattern_name='dashboard', permanent=True)),
    # Alias used by older templates/links
    path('inventory-dashboard/', views.dashboard, name='inventory_dashboard'),
    path('login/', views.login_view, name='login'),
    path('signup/', views.signup_view, name='signup'),
    path('profile/', views.profile_view, name='profile'),
    path('settings/', views.settings_view, name='settings'),
    path('logout/', views.logout_view, name='logout'),

    # Inventory
    path('inventory/add/', views.add_inventory, name='add_inventory'),
    path('inventory/<int:pk>/edit/', views.edit_inventory, name='edit_inventory'),
    path('inventory/<int:pk>/delete/', views.delete_inventory, name='delete_inventory'),
    path('inventory/list/', views.inventory_list, name='inventory_list'),
    path('inventory/log/', views.inventory_log, name='inventory_log'),
    path('inventory/import/', views.inventory_import, name='inventory_import'),
    path('inventory/log/export/', views.inventory_log_export, name='inventory_log_export'),

    # Products
    path('products/', views.product_list, name='product_list'),
    path('products/export/', views.product_export, name='product_export'),
    path('products/import/', views.product_import, name='product_import'),
    path('products/<int:pk>/', views.product_detail, name='product_detail'),
    path('products/add/', views.product_add, name='product_add'),
    path('products/stock/', views.product_stock, name='product_stock'),
    path('products/<int:pk>/restock/', views.product_restock, name='product_restock'),
    path('products/<int:pk>/edit/', views.product_edit, name='product_edit'),
    path('products/<int:pk>/delete/', views.product_delete, name='product_delete'),
    path('products/stock-log/', views.stock_log, name='stock_log'),
    path('products/stock-log/export/', views.stock_log_export, name='stock_log_export'),

    # Customers (CRM)
    path('customers/', views.customer_list, name='customer_list'),
    path('customers/export/', views.customer_export, name='customer_export'),
    path('customers/import/', views.customer_import, name='customer_import'),
    path('customers/add/', views.customer_add, name='customer_add'),
    path('customers/<int:pk>/', views.customer_detail, name='customer_detail'),
    path('customers/<int:pk>/edit/', views.customer_edit, name='customer_edit'),
    path('customers/<int:pk>/delete/', views.customer_delete, name='customer_delete'),

    # Suppliers
    path('suppliers/', views.supplier_list, name='supplier_list'),
    path('suppliers/export/', views.supplier_export, name='supplier_export'),
    path('suppliers/import/', views.supplier_import, name='supplier_import'),
    path('suppliers/add/', views.supplier_add, name='supplier_add'),
    path('suppliers/<int:pk>/edit/', views.supplier_edit, name='supplier_edit'),
    path('suppliers/<int:pk>/delete/', views.supplier_delete, name='supplier_delete'),

    # Vendors (Salespeople)
    path('vendors/', views.vendor_list, name='vendor_list'),
    path('vendors/<int:pk>/sales/', views.salesperson_sales, name='salesperson_sales'),
    path('salespeople/export/', views.salesperson_export, name='salesperson_export'),
    path('salespeople/import/', views.salesperson_import, name='salesperson_import'),
    path('vendors/add/', views.vendor_add, name='vendor_add'),
    path('vendors/<int:pk>/edit/', views.vendor_edit, name='vendor_edit'),
    path('vendors/<int:pk>/delete/', views.vendor_delete, name='vendor_delete'),

    # Opportunities (sales pipeline)
    path('opportunities/', views.opportunity_list, name='opportunity_list'),
    path('opportunities/export/', views.opportunity_export, name='opportunity_export'),
    path('opportunities/import/', views.opportunity_import, name='opportunity_import'),
    path('opportunities/add/', views.opportunity_add, name='opportunity_add'),
    path('opportunities/<int:pk>/', views.opportunity_detail, name='opportunity_detail'),
    path('opportunities/<int:pk>/edit/', views.opportunity_edit, name='opportunity_edit'),
    path('opportunities/<int:pk>/delete/', views.opportunity_delete, name='opportunity_delete'),

    # Activities / Tasks
    path('activities/', views.activity_list, name='activity_list'),
    path('activities/export/', views.activity_export, name='activity_export'),
    path('activities/import/', views.activity_import, name='activity_import'),
    path('activities/add/', views.activity_add, name='activity_add'),
    path('activities/<int:pk>/edit/', views.activity_edit, name='activity_edit'),
    path('activities/<int:pk>/delete/', views.activity_delete, name='activity_delete'),

    # Payments and AR
    path('payments/', views.payment_list, name='payment_list'),
    path('payments/export/', views.payment_export, name='payment_export'),
    path('payments/import/', views.payment_import, name='payment_import'),
    path('sales/<int:sale_id>/payments/add/', views.payment_add, name='payment_add'),
    path('reports/ar-aging/', views.ar_aging_report, name='ar_aging_report'),

    # Product–supplier relations
    path('products/<int:product_id>/suppliers/add/', views.product_supplier_add, name='product_supplier_add'),
    path('products/suppliers/<int:pk>/delete/', views.product_supplier_delete, name='product_supplier_delete'),

    # Department dashboards
    path('admin-dashboard/', views.admin_dashboard, name='admin_dashboard'),
    path('purchasing-dashboard/', views.purchasing_dashboard, name='purchasing_dashboard'),
    path('sales-dashboard/', views.sales_dashboard, name='sales_dashboard'),
    path('product-department-dashboard/', views.product_department_dashboard, name='product_department_dashboard'),
    path('customizations-dashboard/', views.customizations_dashboard, name='customizations_dashboard'),
    path('distribution-dashboard/', views.distribution_dashboard, name='distribution_dashboard'),

    # Sales and reports
    path('sales/', views.sale_list, name='sale_list'),
    path('sales/export/', views.sale_export, name='sale_export'),
    path('sales/import/', views.sale_import, name='sale_import'),
    path('sales/add/', views.sale_add, name='sale_add'),
    path('sales/<int:pk>/edit/', views.sale_edit, name='sale_edit'),
    path('sales/<int:pk>/delete/', views.sale_delete, name='sale_delete'),
    path('sales/<int:pk>/invoice/', views.sale_invoice, name='sale_invoice'),
    path('sales/stock-export/', views.product_stock_export, name='product_stock_export'),
    path('inventory/export/', views.inventory_export, name='inventory_export'),
    path('reports/sales/', views.sales_report, name='sales_report'),
    path('reports/sales-by-product/', views.sales_by_product_report, name='sales_by_product_report'),
    path('reports/sales-by-customer/', views.sales_by_customer_report, name='sales_by_customer_report'),
    path('reports/admin/', views.admin_report, name='admin_report'),
    path('reports/inventory-detail/', views.inventory_report, name='inventory_report'),
    path('reports/purchasing/', views.purchasing_report, name='purchasing_report'),
    path('reports/products/', views.product_report, name='product_report'),
    path('reports/distribution-detail/', views.distribution_report, name='distribution_report'),
    path('reports/customizations/', views.customizations_report, name='customizations_report'),
    path('reports/', views.reports_home, name='reports_home'),
]
