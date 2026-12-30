# استقرار TAPRepo و RAG روی PythonAnywhere Free

## معماری پیشنهادی

- PythonAnywhere فقط وب‌اپ Django، APIها، داشبورد و دیتابیس SQLite مرکزی را
  میزبانی می‌کند. موتور RAG روی همین SQLite با FTS5 اجرا می‌شود؛ سرویس جدا،
  بردار دیتابیس، worker یا سرور PostgreSQL لازم نیست.
- VIH در GitHub Actions به جمع‌آوری روزانه ادامه می‌دهد و رکوردهای جدید یا
  تغییرکرده را از `POST /api/v1/vih/ingest/` به TAPRepo می‌فرستد. corpus در
  دیتابیس TAPRepo نگهداری می‌شود؛ GitHub Actions برایش فایل دیتابیس مشترک لازم
  ندارد.
- داشبورد و ایجنت‌ها فید/RAG را از APIهای TAPRepo می‌خوانند. کلاینت Hermes از
  HTTPS و JWT استفاده می‌کند؛ فقط sync روزانه توکن اختصاصی ingest دارد.

## محدودیت حساب رایگان

استقرار فعلی روی system image قدیمی `haggis` و Python 3.10 است. Python 3.10 از
۱ اکتبر ۲۰۲۶ از پشتیبانی امنیتی upstream خارج شده است. پنل Account → System
Image گزینهٔ `innit` را نیز ارائه می‌کند که Python 3.13 دارد. ارتقای تصویر
سیستم و نسخهٔ Python باید پس از تهیهٔ بکاپ کامل، ساخت virtualenv تازه و اجرای
تست‌ها انجام شود؛ virtualenv قدیمی ممکن است بعد از تغییر تصویر از کار بیفتد.
تا پیش از مهاجرت به runtime پشتیبانی‌شده و پشتیبان‌گیری منظم خارج از هاست، دادهٔ
خصوصی ارزیابی را روی این استقرار نگه ندار. برای داده‌های حساس، میزبان تحت
کنترل خودت یا هاست دارای runtime پشتیبانی‌شده و بکاپ کامل مناسب‌تر است.

PythonAnywhere Free یک وب‌اپ و فضای دیسک محدود دارد؛ SQLite/FTS5 ساده‌ترین
گزینه برای این نسخه است. MySQL صفحهٔ دیتابیس برای این طراحی لازم نیست و
PostgreSQL هم در طرح رایگان در دسترس این حساب نیست. وب‌اپ رایگان را باید پس از
انقضای دورهٔ میزبانی از پنل تمدید کرد.

## آماده‌سازی checkout و محیط

نسخهٔ تاییدشدهٔ `main` را در checkout وب‌اپ بگیر؛ دیتابیس قدیمی داخل
`API/db.sqlite3` را migrate نکن:

```bash
cd /home/TAPRepo/TAPRepo
git pull --ff-only origin main
python3.10 -m venv /home/TAPRepo/venvs/taprepo
source /home/TAPRepo/venvs/taprepo/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

وابستگی `shared-rag-core` از tag عمومی GitHub نصب می‌شود. از میرور پارس‌پک فقط
روی محیطی با IP ایران استفاده کن؛ PythonAnywhere و GitHub Actions به آن نیاز
ندارند.

مسیر دادهٔ تازه و خصوصی بساز:

```bash
mkdir -p /home/TAPRepo/.local/share/taprepo/artifacts
chmod 700 /home/TAPRepo/.local /home/TAPRepo/.local/share /home/TAPRepo/.local/share/taprepo
```

فایل `API/.env` را با مجوز `600` بساز و این تنظیم‌ها را با دامنهٔ واقعی حساب
پر کن. مقدارهای `SECRET_KEY` و `VIH_INGEST_TOKEN` را با password manager یا
مولد تصادفی محلی بساز؛ آن‌ها را در Git یا گفتگو قرار نده:

```dotenv
SECRET_KEY=<random Django key>
VIH_INGEST_TOKEN=<random token with at least 32 characters>
DEBUG=False
ALLOWED_HOSTS=TAPRepo.pythonanywhere.com
CSRF_TRUSTED_ORIGINS=https://TAPRepo.pythonanywhere.com
TRUST_PROXY_SSL=True
TAPREPO_DB_PATH=/home/TAPRepo/.local/share/taprepo/taprepo.sqlite3
TAPREPO_ARTIFACT_ROOT=/home/TAPRepo/.local/share/taprepo/artifacts
```

پوشهٔ داده باید بیرون از checkout باشد تا فایل SQLite، journal و artifactها با
`git pull` یا پاک‌سازی کد جابه‌جا نشوند. دیتابیس قدیمی و backup آن را نگه دار؛
این استقرار از فایل تازه استفاده می‌کند.

## ساخت دیتابیس تازه

```bash
cd /home/TAPRepo/TAPRepo/API
/home/TAPRepo/venvs/taprepo/bin/python manage.py migrate
/home/TAPRepo/venvs/taprepo/bin/python manage.py collectstatic --noinput
/home/TAPRepo/venvs/taprepo/bin/python manage.py createsuperuser
```

`migrate` باید روی فایل تازهٔ `taprepo.sqlite3` اجرا شود. برای ایجاد حساب مدیر،
رمز را فقط در prompt خود PythonAnywhere وارد کن. این رمز را به ایجنت نده.

## تنظیم Web tab

در PythonAnywhere، پیش از ارتقای کنترل‌شدهٔ runtime، مسیرهای وب‌اپ موجود را
به این صورت تنظیم کن:

- Source code و working directory: `/home/TAPRepo/TAPRepo/API`
- Virtualenv: `/home/TAPRepo/venvs/taprepo`
- WSGI import path باید `/home/TAPRepo/TAPRepo/API` را به `sys.path` اضافه و
  `API.wsgi.application` را بارگذاری کند.
- Static mapping: URL `/static/` به
  `/home/TAPRepo/TAPRepo/API/staticfiles`
- برای `/media/` mapping عمومی نساز؛ فایل‌های artifact بیرون از وب‌روت هستند.

وقتی آمادهٔ دسترسی agent شدی، Password protection سراسری PythonAnywhere باید
خاموش باشد؛ آن لایه مانع رسیدن GitHub Actions و Hermes به API می‌شود. در این
حالت داشبورد با ورود Django، API خواندن با JWT، و sync نویسنده با توکن جداگانه
محافظت می‌شود. قبل از خاموش‌کردنش مطمئن شو DB تازه است، `DEBUG=False` است،
`ALLOWED_HOSTS` محدود به دامنهٔ حساب است و superuser ساخته شده.

وب‌اپ قدیمی را تا پایان این تنظیمات Disabled نگه دار. بعد از ساخت محیط و DB،
`python manage.py check --deploy` را اجرا و warningهای باقیمانده را بررسی کن؛
سپس در PythonAnywhere Reload بزن.

## اتصال روزانهٔ VIH

در مخزن VIH، GitHub Actions Secrets را تنظیم کن:

- `TAPREPO_BASE_URL`: مانند `https://TAPRepo.pythonanywhere.com`
- `TAPREPO_VIH_INGEST_TOKEN`: همان مقدار خصوصی `VIH_INGEST_TOKEN` در TAPRepo

Sync state فقط بعد از موفقیت همهٔ batchها در Actions cache ذخیره می‌شود. اگر
ارسال نیمه‌کاره بماند، اجرای بعدی دوباره تلاش می‌کند؛ TAPRepo با `article_id`
و hash محتوا تکراری‌ها را upsert می‌کند. در اجرای دستی workflow می‌توانی اولین
همگام‌سازی را شروع کنی. Dashboard باید در summary تعداد فید و RAG را نشان دهد.

## اتصال Hermes و سایر ایجنت‌ها

برای ایجنت یک کاربر Django جداگانه بساز و در workspace فقط نقش `editor` بده.
سپس در secret store ایجنت `TAPREPO_BASE_URL` و credentials همان کاربر یا JWT را
تعریف کن. مهارت `vih-threat-intel` از `agent-context` استفاده می‌کند؛ پاسخ فقط
برای engagement فعال و target صریحاً داخل scope صادر می‌شود. پیشنهاد تغییر
متدولوژی تا بازبینی مدیر `pending` می‌ماند و agent نمی‌تواند آن را بپذیرد.

جزئیات API و جریان پیشنهاد متدولوژی در
[`VIH_DASHBOARD_INTEGRATION.md`](../architecture/VIH_DASHBOARD_INTEGRATION.md)
است.

برای اتصال native MCP در Hermes، MCP Server را به‌صورت یک subprocess محلی با
`stdio` روی لپ‌تاپ اجرا کن؛ آن را داخل virtualenv وب‌اپ PythonAnywhere نصب نکن.
این آداپتر از APIهای HTTPS بالا استفاده می‌کند و مدل و ایندکس محلی روی لپ‌تاپ
می‌مانند. endpoint خروجی VIH یک تغییر عادی Django است؛ پس از انتشار کد و reload
وب‌اپ موجود در دسترس می‌شود. وب‌اپ دوم یا ASGI لازم نیست. راهنمای نصب جداگانه در
[`integrations/mcp-server/README.md`](../../integrations/mcp-server/README.md)
است.

## مهاجرت ارجاع‌های نسخه‌دار VIH

از SQLite و فایل‌های وابسته بکاپ خارج از هاست بگیرید و سلامت بازیابی را محلی
بررسی کنید. اسکیما را ابتدا روی کپی دیتابیس به‌روز کنید. در هاست از محیط فعال
Python 3.10 و همان تنظیمات WSGI استفاده کنید. در پنجرهٔ نگهداری، دستورهای
زیر از پوشهٔ API قابل اجرا هستند.

```bash
python manage.py migrate --noinput
python manage.py check
```

ایندکس سالم با این مهاجرت بازسازی نمی‌شود. وقتی ایندکس نیازمند نگهداری است،
سهمیهٔ دیسک را بررسی کنید و در طول توقف نوشتن، فرمان مربوط به همان ایندکس را
اجرا کنید.

```bash
python manage.py rebuild_vih_fts
python manage.py rebuild_knowledge_fts
```

ارجاع جدید را همراه `record_sha256` و `chunker_version` ذخیره کنید.
نسخه‌های دریافتی MCP در فایل کنار ایندکس با پسوند `.archive` ثبت
می‌شوند. این فایل را مستقل از ایندکس برداری بکاپ بگیرید. در صورت نیاز به
بازگشت نسخه، ابتدا ارسال رویداد ترتیبی را متوقف کنید. گیرندهٔ قدیمی ترتیب
و tombstone را رعایت نمی‌کند.

برای بررسی آستانه‌های ۸۰ و ۹۰ درصد، اعداد کل حساب را از پنل بگیرید و
به `python manage.py report_vih_storage --account-used-bytes ... --account-quota-bytes ...`
بدهید. گزارش هیچ ردیفی را تغییر نمی‌دهد. MCP می‌تواند با `vih_changes`
نشانگر حذف صریح را بخواند و با `confirm_vih_archive` پس از بررسی نسخهٔ محلی
رسید بفرستد. رسید به‌تنهایی مجوز پاک‌سازی نیست.
