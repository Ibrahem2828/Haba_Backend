# حبّة رمان | خدمة الجوال
خدمة مستقلة Django REST وPostgreSQL 17 لتطبيقين. حالة التسليم نسخة تطوير، لم تعتمد للإنتاج. ملفات التطبيقات خارج سياق بناء الصورة. قاعدة البيانات الافتراضية PostgreSQL. لا يعمل SQLite إلا عند ضبط APP_ENV=local.

## اختبار محلي في PowerShell من backend
```powershell
$env:APP_ENV='local'
python manage.py migrate
python manage.py test shop -v 2
python manage.py spectacular --file openapi.yaml --validate --fail-on-warn
python manage.py provision_account manager
python manage.py runserver 127.0.0.1:8000
```
يتطلب Python 3.13 واعتماديات requirements.txt. على جهاز جديد استخدم بيئة افتراضية، ثم python -m pip install -r requirements.txt. حساب المدير ينشأ بأمر تفاعلي فقط. لا تعرّض خادم التطوير للإنترنت.

## تحقق مستقل على PostgreSQL قبل النشر
```sh
docker compose -f compose.test.yaml up --build --abort-on-container-exit --exit-code-from tests
docker compose -f compose.test.yaml down
```
يجب نجاح اختبار Race دون تخطٍّ. تستخدم البيئة قاعدة مؤقتة منفصلة. قفل PostgreSQL استشاري على مستوى المعاملة لكتابات المحل الواحد. تحقّق من زمن انتظار القفل تحت الحمل. لا تستخدم أكثر من نسخة SQLite للتحقق من التزامن.

## تهيئة خادم Linux جديد
1. انقل محتويات backend فقط. أنشئ .env من .env.example بصلاحية 600. أنشئ ثلاث قيم عشوائية مستقلة للأسرار عبر openssl rand -hex 48 لكل قيمة. ضع النطاق الفعلي مع localhost في ALLOWED_HOSTS. اترك اسم المستخدم habat_api عند استخدام init-db.sh. تهيئة الدور تحصل مرة واحدة لقسم بيانات فارغ.
2. راجع العملة والمنطقة الزمنية والسياسات الواردة أدناه. PGSSLMODE=disable محصور بشبكة Compose الداخلية. لاتصال خارجي استعمل خدمة PostgreSQL وشهادة موثوقة وverify-full وتعديلات Compose لإزالة اعتماد db المحلي.
3. نفذ الأوامر التالية بعد اجتياز بيئة الاختبار.
```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps -a
docker compose exec api python manage.py check --deploy
docker compose exec api python manage.py provision_account manager
curl -fsS -H 'X-Forwarded-Proto: https' http://127.0.0.1:8000/v1/ready
```
4. مرّر الطلبات عبر وكيل HTTPS إلى 127.0.0.1:8000 فقط. استبدل X-Forwarded-Proto وX-Forwarded-For بقيم من الوكيل ولا تثق بقيم العميل. طبّق تحديد محاولات الدخول في الوكيل لأن عدادات Django محلية لكل عامل. لا تضبط HSTS_SUBDOMAINS أو HSTS_PRELOAD إلى yes قبل مراجعة جميع النطاقات. راقب انتهاء الشهادة وفشل readiness وخدمة expiry وحجم القرص. لا تسجل رؤوس التفويض أو الأجسام.
5. قبل أي تحديث احتفظ بصورة الإصدار ونسخة مشفرة خارج الخادم. مثال نسخ على Linux لقاعدة habat الافتراضية.
```sh
umask 077
docker compose exec -T db pg_dump -U postgres -Fc habat > "habat-$(date +%Y%m%d-%H%M%S).dump"
```
اختبر pg_restore --exit-on-error --no-owner في قاعدة فارغة معزولة، وقارن الفواتير والأرصدة. عند الفشل أوقف الكتابة واعزل النسخة المتضررة وأعد توجيه نسخة التطبيق السابقة لقاعدة متوافقة بعد التحقق. لا تستبدل قاعدة حيّة دون خطة لحفظ العمليات اللاحقة للنسخ.

## قرارات مطلوبة
- D-01 تفعيل DEPOSIT_POLICY=manual يعني طلباً معلقاً لا يخصص كمية قبل التحقق. أكد المبلغ والمهلة ومعالجة التسويات قبل التفعيل. حالة deposit_review تحفظ المرجع ولا تنشئ حجزاً فعالاً. لا توجد تسوية مالية آلية للعربون المنتهي.
- D-02 FREE_SCOPE يقبل product أو variant. دون اختيار يُمنع تكرار المتغير المنتهي وتُطلب مراجعة للمتغير الآخر من المنتج نفسه.
- D-03 COST_POLICY=fifo لاستهلاك الدفعات بترتيب الاستلام عند اختلاف التكلفة. MARGIN_BASIS يساوي cost للزيادة على التكلفة أو sale للهامش. تخصيص التكلفة على مستوى المتغير عبر الموقعين.
- D-04 التفويض credit صريح وقابل للسحب، يتطلب اسم المدين وخطة سداد. لا تمنحه قبل اعتماد حدود المستفيدين والتفويض. الموافقة المنفردة ومهلة التفويض غير مؤتمتتين.
- D-05 DISCOUNT_MAX نسبة قصوى صحيحة من 0 إلى 100. الحسم المرسل قيمة نقدية للوحدة. تبديل متساوي السعر فقط. لا استرداد مالي إلكتروني. الإرجاع يلزم تسوية الدين والعربون أولاً.
- D-06 المزامنة تقبل مبيعات نقدية غير مؤكدة بعد التحقق من الإصدار عند الاتصال فقط. لا حصص أجهزة أو بيع نهائي دون اتصال. التعارض لا يخصم مخزوناً. تدوين حل النزاع لا ينشئ فاتورة تلقائياً.
- D-07 LINK_POLICY=manual يتطلب تحقق الموظف خارج النظام وتسجيل مرجع تحقق دون معلومات حساسة. تصدير JSON فقط. ترحيل البيانات الافتتاحية والتحقق الآلي غير منفذين.
- D-08 راجع الأداء والإشعارات والاستعادة والتجربة الفعلية على الهاتف. الإشعارات داخلية والصور بروابط HTTPS خارجية. لا توجد خدمة Push أو رفع ملفات في هذا الإصدار.

## أدلة التنفيذ
- shop/accounts.py وauth.py للحسابات وتفويض العاملين. التسجيل العام للزبون فقط. ينشئ المدير حساب الموظف من تطبيق المحل. راجع CYCLE01.md للتغييرات.
- shop/inventory.py وoperations.py للمنتجات والشراء والجرد والتسعير والتصدير والتدقيق. AT-01 و02 و03 و12 و13.
- shop/reservations.py للحجز والطلب والتأكيد. AT-04 إلى AT-07. تنتهي الأهلية حسب ساعة الخادم ولو تأخرت مهمة الإشعار.
- shop/sales.py للفواتير والدين والمرتجعات والمزامنة. AT-07 إلى AT-11 و13. تقارير التصنيف تحسب التبديل على المنتج الأصلي، ولا توزع المصروفات العامة.
- shop/tests.py للاختبارات وcycle01.json لعقد الهوية وopenapi.yaml لباقي المسارات. لا تعني تغطية المسار اجتياز قبول العميل أو اكتمال جميع الحالات الفرعية.


## HR-SRS-C04 · Retail checkout

One shared till, retail prices in SYP, manager-defined staff discount ceilings.
Cash and manually confirmed Sham Cash references are recorded. No payment gateway.
Use the paired cycle04.json contract. Apply migration 0009 before updating staff devices.
Legacy sale and sync endpoints are disabled. Reconcile outstanding legacy queues before upgrading.

| Acceptance | Evidence |
| --- | --- |
| T04-01 and T04-06 | Checkout.test_once, test_offline and RaceCheckout.test_concurrent_replay (PostgreSQL) |
| T04-02 and T04-03 | test_markup, test_limit_combines_both and mobile cash math |
| T04-04 and T04-05 | test_offline, test_expired and mobile quota and storage recovery tests |
| T04-07 | test_pdf, test_employee_cannot_administer_shared_register |

Offline cash requires a previously refreshed device quota and open till.
Provisional operations retry in the register with an empty cart. Review conflicts manually.
Sync every device before closing. Reopening the app offline, Android PDF storage,
physical device network transitions and PostgreSQL concurrency require acceptance on target infrastructure.
