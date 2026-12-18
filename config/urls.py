from shop.api import routes
from shop import accounts,inventory,reservations,sales,operations
from shop.identity import routes as identity_routes
from shop.catalog import routes as catalog_routes
urlpatterns=routes+identity_routes+catalog_routes
from shop.cycle03 import routes as stock_routes
urlpatterns=urlpatterns+stock_routes
