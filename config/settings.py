import os
from pathlib import Path
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
LOCAL = os.getenv('APP_ENV') == 'local'
SECRET_KEY = os.getenv('SECRET_KEY', 'local-development-only' if LOCAL else '')
if not LOCAL and (len(SECRET_KEY)<50 or len(set(SECRET_KEY))<10):
    raise ImproperlyConfigured("Set a random SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS = os.getenv('ALLOWED_HOSTS','localhost,127.0.0.1').split(',')
INSTALLED_APPS = ['django.contrib.auth','django.contrib.contenttypes','rest_framework','drf_spectacular','shop']
MIDDLEWARE = ['django.middleware.security.SecurityMiddleware','django.middleware.common.CommonMiddleware','django.middleware.csrf.CsrfViewMiddleware','django.middleware.clickjacking.XFrameOptionsMiddleware']
ROOT_URLCONF = 'config.urls'
DATABASES = {'default': {'ENGINE':'django.db.backends.sqlite3','NAME':BASE_DIR/'local.sqlite3'} if LOCAL else {
    'ENGINE':'django.db.backends.postgresql','NAME':os.environ['POSTGRES_DB'],
    'USER':os.environ['POSTGRES_USER'],'PASSWORD':os.environ['POSTGRES_PASSWORD'],
    'HOST':os.getenv('POSTGRES_HOST','db'),'PORT':os.getenv('POSTGRES_PORT','5432'),
    'OPTIONS':{'sslmode':os.getenv('PGSSLMODE','require'),'connect_timeout':5}}}
DEFAULT_AUTO_FIELD='django.db.models.BigAutoField'
TIME_ZONE='Asia/Damascus'
USE_TZ=True
SECURE_SSL_REDIRECT=not LOCAL
SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO','https')
SECURE_HSTS_INCLUDE_SUBDOMAINS=os.getenv('HSTS_SUBDOMAINS')=='yes'
SECURE_HSTS_PRELOAD=os.getenv('HSTS_PRELOAD')=='yes'
SECURE_HSTS_SECONDS=0 if LOCAL else 31536000
SESSION_COOKIE_SECURE=CSRF_COOKIE_SECURE=True
AUTH_PASSWORD_VALIDATORS=[{'NAME':'django.contrib.auth.password_validation.'+n} for n in
    ['MinimumLengthValidator','CommonPasswordValidator','NumericPasswordValidator','UserAttributeSimilarityValidator']]
REST_FRAMEWORK={
 'DEFAULT_AUTHENTICATION_CLASSES':['shop.auth.Bearer'],
 'DEFAULT_PERMISSION_CLASSES':['rest_framework.permissions.IsAuthenticated'],
 'DEFAULT_RENDERER_CLASSES':['rest_framework.renderers.JSONRenderer'],
 'DEFAULT_PARSER_CLASSES':['rest_framework.parsers.JSONParser'],
 'DEFAULT_SCHEMA_CLASS':'drf_spectacular.openapi.AutoSchema',
 'DEFAULT_THROTTLE_CLASSES':['rest_framework.throttling.AnonRateThrottle','rest_framework.throttling.UserRateThrottle'],
 'DEFAULT_THROTTLE_RATES':{'anon':'60/min','user':'300/min','login':'10/min'},
 'EXCEPTION_HANDLER':'shop.errors.handle',
 'TEST_REQUEST_DEFAULT_FORMAT':'json'}
SPECTACULAR_SETTINGS={'TITLE':'Habat Rumman Mobile API','VERSION':'1.0.0','SERVE_INCLUDE_SCHEMA':False}
MARGIN_BASIS=os.getenv('MARGIN_BASIS','')
LINK_POLICY=os.getenv('LINK_POLICY','')
CURRENCY=os.getenv('CURRENCY','SYP')
FREE_SCOPE=os.getenv('FREE_SCOPE','')
COST_POLICY=os.getenv('COST_POLICY','')
DEPOSIT_POLICY=os.getenv('DEPOSIT_POLICY','')
DISCOUNT_MAX=int(os.getenv('DISCOUNT_MAX','0'))
