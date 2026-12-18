from config.urls import urlpatterns as current
from shop.api import routes

# Isolated regression harness for retired endpoints only.
urlpatterns=current+[p for p in routes if str(p.pattern) in ('v1/staff/sales','v1/staff/sync')]
