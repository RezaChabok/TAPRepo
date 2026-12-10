# اتصال داشبورد به VIH

داشبورد TAPRepo نقش پوستهٔ مرکزی Pentest Workbench را دارد. VIH به‌صورت
ماژول هوش تهدید در همین رابط نمایش داده می‌شود؛ مدل‌های Django یا داده‌های
VIH با هم ادغام یا منتقل نمی‌شوند.

## مرز اتصال

- پنل به مخزن فید VIH (`tweets` و `posts`) و sidecar محلی RAG (`articles`،
  `chunks` و `chunks_fts`) وصل می‌شود. فید از SQLite یا PostgreSQL می‌آید؛ RAG
  فعلاً SQLite محلی باقی می‌ماند.
- اتصال SQLite با `mode=ro` و `PRAGMA query_only=ON` باز می‌شود؛ اتصال
  PostgreSQL هم با تراکنش `default_transaction_read_only` کار می‌کند. هیچ مسیر
  عمومی برای نوشتن در VIH، اجرای scraper، تحلیل مدل یا ارسال تلگرام اضافه نشده است.
- مسیرها باید جداگانه تنظیم شوند. داشبورد فایل گم‌شده را ایجاد نمی‌کند و
  schema را migrate نمی‌کند.
- جست‌وجوی RAG از همان `build_fts5_query` در `shared-rag-core` استفاده می‌کند؛
  خروجی شامل متن chunk، منبع، بازهٔ متن و citation اصلی VIH است.
- مسیرهای فید و RAG و مسیر context ایجنت فقط GET هستند و از JWT فعلی Pentest
  Workbench استفاده می‌کنند. API ثبت پیشنهاد فقط در دیتابیس Workbench می‌نویسد؛
  مخزن‌های VIH فقط‌خواندنی می‌مانند. مرورگر به صفحهٔ داخلی داشبورد می‌رود.

## راه‌اندازی محلی

در `TAPRepo/API/.env`، مخزن فید و مسیر sidecar RAG را وارد کنید:

```dotenv
VIH_DATABASE_URL=sqlite:////absolute/path/to/VIH/security_feed.db
VIH_RAG_DB_PATH=/absolute/path/to/vih/rag.sqlite3
```

`VIH_DATABASE_URL` می‌تواند به PostgreSQL هم اشاره کند، برای نمونه:

```dotenv
VIH_DATABASE_URL=postgresql+psycopg2://readonly_user:password@127.0.0.1:5432/vih_db
```

برای این حالت extra در TAPRepo را نصب کنید:

```bash
python -m pip install '.[vih-postgres]'
```

کاربر PostgreSQL را با مجوز `SELECT` بسازید؛ اتصال نیز با تراکنش
`default_transaction_read_only` باز می‌شود. `VIH_DB_PATH` shorthand برای
فایل SQLite است. `VIH_RAG_DB_PATH` اختیاری است. فایل RAG باید قبلاً با ابزار محلی VIH ساخته
شده باشد. برای نمونه، اگر مسیر آن `~/.local/share/vih/rag.sqlite3` باشد،
مسیر را به شکل کامل در `.env` بنویسید. کاربر اجرای Django باید اجازهٔ خواندن
فایل را داشته باشد؛ مالک فایل نیز باید همان کاربر اجرای پنل باشد.

پس از راه‌اندازی مجدد Django، ماژول «هوش تهدید VIH» در منو ظاهر می‌شود. اگر
مسیر خالی یا نامعتبر باشد، پنل وضعیت تنظیمات را نشان می‌دهد و بقیهٔ داشبورد
بدون اختلال کار می‌کند.

## قرارداد API

تمام مسیرها نیازمند `Authorization: Bearer <TAPRepo access token>` هستند.

| مسیر | کارکرد |
|---|---|
| `GET /api/v1/vih/summary/` | وضعیت اتصال و تعداد رکوردهای فید و RAG |
| `GET /api/v1/vih/tweets/?q=&limit=20&offset=0` | فهرست صفحه‌بندی‌شدهٔ توییت‌ها |
| `GET /api/v1/vih/posts/?q=&limit=20&offset=0` | فهرست صفحه‌بندی‌شدهٔ مقاله‌ها |
| `GET /api/v1/vih/rag/search/?q=<query>&limit=5` | بازیابی lexical با citationهای VIH |
| `GET /api/v1/vih/agent-context/?engagement=<id>&target=<id>&q=<query>` | شواهد RAG همراه محدوده و قواعد ارزیابی مجاز |
| `GET /api/v1/vih/methodology-proposals/?status=pending` | فهرست پیشنهادهای متدولوژی در فضای کاری |
| `POST /api/v1/vih/methodology-proposals/` | ثبت پیشنهاد مستند از طرف ایجنت |
| `POST /api/v1/vih/methodology-proposals/<id>/review/` | پذیرش یا رد توسط مدیر workspace |
| `GET /api/v1/vih/methodology-proposals/<id>/export/` | خروجی Markdown پیشنهاد پذیرفته‌شده |

محدودهٔ فید `limit=1..100` و `offset=0..10000000` است. جست‌وجوی فید حداکثر
۲۰۰ نویسه و جست‌وجوی RAG حداکثر ۵۱۲ نویسه/۴۰ واژه می‌پذیرد. RAG حداکثر ۲۰
نتیجه برمی‌گرداند. ورودی FTS با helper هستهٔ مشترک به عبارت literal تبدیل
می‌شود و به‌عنوان syntax خام اجرا نمی‌شود.

اگر مخزن تنظیم نشده باشد، endpoint خلاصه وضعیت `configured=false` می‌دهد؛
endpointهای داده برای مخزن در دسترس‌نبوده `503` و برای ورودی نامعتبر `400`
برمی‌گردانند. هیچ path یا secret دیتابیس در پاسخ‌ها بازتاب داده نمی‌شود.

## چرخهٔ ایجنت و به‌روزرسانی متدولوژی

`agent-context` از ایجنت می‌خواهد شناسهٔ ارزیابی، تارگت و عبارت جست‌وجوی مشخص
را بفرستد. پاسخ فقط وقتی صادر می‌شود که ارزیابی فعال باشد، ارجاع مجوز و قواعد
ارزیابی ثبت شده باشند و تارگت صریحاً `in_scope` باشد. پاسخ قواعد scope را کنار
citationهای RAG برمی‌گرداند. متن منبع به‌عنوان دادهٔ بیرونی و فرضیه علامت‌گذاری
می‌شود؛ ایجنت باید نسخه و ارتباط آن با تارگت را بررسی کند و scope را گسترش ندهد.

ایجنت می‌تواند با `article_id` و `chunk_id` برگشتی پیشنهاد تغییر متدولوژی بسازد.
سرور هر citation را در نمایهٔ فعلی VIH دوباره resolve می‌کند و عنوان، منبع،
تاریخ، URL و متن مستند را خودش snapshot می‌کند؛ بنابراین ایجنت نمی‌تواند citation
یا URL دلخواه را به‌عنوان منبع VIH جا بزند. پیشنهادها به workspace محدودند و
به‌صورت `pending` ثبت می‌شوند. فقط مدیر workspace می‌تواند آن‌ها را در
`/dashboard/methodology/` بپذیرد یا رد کند. هنگام پذیرش، یک سند نسخه‌دار در
Knowledge/RAG همان workspace ساخته می‌شود و context ایجنت‌های بعدی می‌تواند
نسخه‌های مرتبط و تأییدشده را برگرداند. فایل مهارت خودکار تغییر نمی‌کند؛ خروجی
Markdown برای بازبینی و انتقال دستی به skill در دسترس است.

برای اتصال Hermes، راهنمای مهارت در
`integrations/hermes/skills/vih-threat-intel/SKILL.md` و کلاینت بدون وابستگی
اضافی در `integrations/agent-tools/vih_client.py` قرار دارد. از ریشهٔ مخزن، مهارت
را به فهرست محلی Hermes وصل کنید:

```bash
ln -s "$PWD/integrations/hermes/skills/vih-threat-intel" ~/.hermes/skills/vih-threat-intel
```

در محیط امن ایجنت `TAPREPO_BASE_URL` و `TAPREPO_CLIENT` را تنظیم کنید و یا
`TAPREPO_ACCESS_TOKEN` یا `TAPREPO_USERNAME` و `TAPREPO_PASSWORD` را از secret
store ارائه دهید. برای ایجنت یک کاربر Django جداگانه بسازید که staff یا
superuser نباشد و در workspace موردنظر فقط نقش `editor` داشته باشد؛ حساب مدیر
را به ایجنت ندهید. کلاینت با credentials جفت JWT چرخشی را در
`~/.cache/taprepo/vih-agent-token.json` با مجوز محدود مالک نگه می‌دارد؛ مسیر
قابل‌تنظیم با `TAPREPO_TOKEN_CACHE` است و token چاپ نمی‌شود. اگر مستقیماً
`TAPREPO_ACCESS_TOKEN` بدهید، کلاینت آن را cache نمی‌کند. برای چند workspace،
شناسه را هنگام اجرای کلاینت با `--workspace` بدهید. ایجنت endpoint بازبینی
ندارد و نقش editor اجازهٔ تأیید نمی‌دهد؛ تصمیم پذیرش فقط با مدیر workspace انجام
می‌شود.

بعد از دریافت این تغییر، migration جدید را روی دیتابیس Workbench اجرا کنید:

```bash
cd API
python manage.py migrate
```

## توسعهٔ ماژول‌های بعدی

هر پروژهٔ جدید می‌تواند یک connector باریک مشابه اضافه کند: ثبت ماژول در
dashboard registry، صفحات داخلی، endpointهای نسخه‌دار با JWT، و آداپتر فقط
برای دادهٔ همان پروژه. اتصال‌های cross-project باید از شناسه‌های خارجی و API
استفاده کنند؛ foreign key بین دیتابیس‌های جدا تعریف نمی‌شود.
