from shop.api import routes
from shop import accounts,inventory,reservations,sales,operations
from shop.identity import routes as identity_routes
urlpatterns=routes+identity_routes
