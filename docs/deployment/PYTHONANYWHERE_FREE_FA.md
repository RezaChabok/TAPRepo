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

این حساب در حال حاضر Python 3.10 دارد و به system image تازه‌تر ارتقا ندارد.
Python 3.10 از ۱ اکتبر ۲۰۲۶ از پشتیبانی امنیتی upstream خارج شده است. این
استقرار را برای نمایش، آزمایش، API و دادهٔ عمومی threat intelligence نگه دار؛
اطلاعات تارگت مشتری، توکن/کوکی، گزارش، PoC خصوصی یا فایل شواهد ارزیابی واقعی را
روی حساب رایگان قرار نده. برای دادهٔ ارزیابی واقعی، سرور تحت کنترل خودت یا
میزبان دارای runtime پشتیبانی‌شده و پشتیبان‌گیری مناسب انتخاب کن.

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
python -m pip install --upgrade pip --index-url https://mirror.abrha.net/repository/pypi/simple
python -m pip install -r requirements.txt --index-url https://mirror.abrha.net/repository/pypi/simple
```

وابستگی `shared-rag-core` از tag عمومی GitHub نصب می‌شود؛ mirror فقط بسته‌های
PyPI را فراهم می‌کند.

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

در PythonAnywhere، وب‌اپ موجود را روی Python 3.10 نگه دار و این مسیرها را
تنظیم کن:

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
