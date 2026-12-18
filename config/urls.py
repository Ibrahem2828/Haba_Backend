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
