from shop.api import routes
from shop import accounts,inventory,reservations,sales,operations
from shop.identity import routes as identity_routes
from shop.catalog import routes as catalog_routes
urlpatterns=routes+identity_routes+catalog_routes
from shop.cycle03 import routes as stock_routes
urlpatterns=urlpatterns+stock_routes
from shop.pos import routes as pos_routes

# Only the versioned checkout can write sales and consume device allocations.
urlpatterns=[route for route in urlpatterns if str(route.pattern) not in ('v1/staff/sales','v1/staff/sync')]+pos_routes

from shop.finance import routes as finance_routes
retired={'v1/staff/returns','v1/staff/invoices/<int:pk>/payment','v1/staff/expenses',
         'v1/staff/report','v1/staff/debts','v1/staff/invoices/<int:pk>/export'}
urlpatterns=[p for p in urlpatterns if str(p.pattern) not in retired]+finance_routes
