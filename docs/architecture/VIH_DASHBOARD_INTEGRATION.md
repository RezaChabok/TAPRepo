# اتصال داشبورد به VIH

داشبورد TAPRepo نقش پوستهٔ مرکزی Pentest Workbench را دارد. GitHub Actions
فید روزانهٔ VIH را با یک API محدود به SQLite مرکزی TAPRepo می‌فرستد؛ داشبورد و
ایجنت‌ها همان داده‌ها را از API نسخه‌دار می‌خوانند. اجرای scraper و زمان‌بندی
فید در GitHub Actions باقی می‌ماند.

## مرز اتصال

- فید و RAG مرکزی در جدول‌های `taprepo_vih_article` و
  `taprepo_vih_article_chunk` در پایگاه‌دادهٔ TAPRepo ذخیره می‌شوند. متن منبع،
  metadata و chunkهای citationدار در همان پایگاه‌داده می‌مانند.
- اجرای scraper، دیتابیس فید VIH و sidecar محلی RAG جدا می‌مانند. روی
  PythonAnywhere نیازی به mount کردن فایل GitHub Actions یا ایجاد اتصال شبکه به
  دیتابیس VIH نیست.
- مسیرهای legacy فقط برای توسعه و سازگاری محلی حفظ شده‌اند؛ SQLite آن‌ها با
  `mode=ro` و PostgreSQL با تراکنش read-only باز می‌شود.
- جست‌وجوی RAG از همان `build_fts5_query` در `shared-rag-core` استفاده می‌کند؛
  خروجی شامل متن chunk، منبع، بازهٔ متن و citation اصلی VIH است.
- خواندن فید، جست‌وجوی RAG و context ایجنت با JWT فعلی Pentest Workbench
  محافظت می‌شوند. تنها writer فید، endpoint همگام‌سازی با توکن جداگانهٔ
  `VIH_INGEST_TOKEN` است؛ این توکن دسترسی JWT یا نقش dashboard ندارد.
- semantic search در یک MCP اختیاری روی دستگاه Hermes اجرا می‌شود. مدل و
  ایندکس برداری روی PythonAnywhere قرار نمی‌گیرند؛ هاست فقط endpoint خروجی
  صفحه‌بندی‌شدهٔ corpus را ارائه می‌کند.

## راه‌اندازی محلی

در میزبان مرکزی، `VIH_DATABASE_URL` و `VIH_RAG_DB_PATH` لازم نیستند. پس از
اجرای migration، GitHub Actions رکوردها را مستقیم به TAPRepo می‌فرستد. برای
توسعهٔ محلی می‌توان adapterهای قدیمی را با این تنظیمات فعال کرد:

```dotenv
VIH_DATABASE_URL=sqlite:////absolute/path/to/VIH/security_feed.db
VIH_RAG_DB_PATH=/absolute/path/to/vih/rag.sqlite3
```

`VIH_DATABASE_URL` محلی می‌تواند به PostgreSQL هم اشاره کند، برای نمونه:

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

در GitHub repository مربوط به VIH این دو Actions Secret را تنظیم کنید:

| Secret | مقدار |
|---|---|
| `TAPREPO_BASE_URL` | origin با HTTPS، برای نمونه `https://taprepo.pythonanywhere.com` |
| `TAPREPO_VIH_INGEST_TOKEN` | همان توکن تصادفی ۳۲ نویسه یا بیشتر که در محیط TAPRepo با نام `VIH_INGEST_TOKEN` تنظیم شده است |

workflow داده‌های تازه/تغییرکرده را در batchهای حداکثر ۴تایی و ۱ MiB می‌فرستد.
فایل sync state فقط بعد از موفقیت همهٔ batchها در Actions cache ذخیره می‌شود؛
اگر ارتباط وسط کار قطع شود، اجرای بعدی همان داده‌ها را دوباره می‌فرستد و TAPRepo
با شناسهٔ پایدار و hash آن‌ها را upsert می‌کند. متن هر رکورد حداکثر ۲۵۶ KiB
است. workflow همچنان artifact JSON و خروجی Telegram موجود را می‌سازد.

## قرارداد API

مسیرهای خواندن و agent نیازمند `Authorization: Bearer <TAPRepo access token>`
هستند؛ endpoint ingest استثناست و فقط `X-VIH-Ingest-Token` اختصاصی را می‌پذیرد.

| مسیر | کارکرد |
|---|---|
| `POST /api/v1/vih/ingest/` | همگام‌سازی فید با `X-VIH-Ingest-Token`؛ مخصوص GitHub Actions |
| `GET /api/v1/vih/summary/` | تعداد رکوردهای فید و RAG مرکزی |
| `GET /api/v1/vih/tweets/?q=&limit=20&offset=0` | فهرست صفحه‌بندی‌شدهٔ توییت‌ها |
| `GET /api/v1/vih/posts/?q=&limit=20&offset=0` | فهرست صفحه‌بندی‌شدهٔ مقاله‌ها |
| `GET /api/v1/vih/rag/search/?q=<query>&limit=5` | بازیابی lexical با citationهای VIH |
| `GET /api/v1/vih/rag/export/?limit=2&after=...&updated_since=...` | خروجی محدود article/chunk برای ساخت یا به‌روزرسانی ایندکس معنایی محلی |
| `GET /api/v1/vih/agent-context/?engagement=<id>&target=<id>&q=<query>` | شواهد RAG همراه محدوده و قواعد ارزیابی مجاز |
| `GET /api/v1/vih/methodology-proposals/?status=pending` | فهرست پیشنهادهای متدولوژی در فضای کاری |
| `POST /api/v1/vih/methodology-proposals/` | ثبت پیشنهاد مستند از طرف ایجنت |
| `POST /api/v1/vih/methodology-proposals/<id>/review/` | پذیرش یا رد توسط مدیر workspace |
| `GET /api/v1/vih/methodology-proposals/<id>/export/` | خروجی Markdown پیشنهاد پذیرفته‌شده |

محدودهٔ فید `limit=1..100` و `offset=0..10000000` است. جست‌وجوی فید حداکثر
۲۰۰ نویسه و جست‌وجوی RAG حداکثر ۵۱۲ نویسه/۴۰ واژه می‌پذیرد. RAG حداکثر ۲۰
نتیجه برمی‌گرداند. ورودی FTS با helper هستهٔ مشترک به عبارت literal تبدیل
می‌شود و به‌عنوان syntax خام اجرا نمی‌شود.

## بازیابی معنایی محلی

Hermes می‌تواند با optional dependency در
`integrations/mcp-server/requirements-semantic.txt` مدل چندزبانهٔ FastEmbed را
فقط روی لپ‌تاپ دانلود و اجرا کند. ابزار `sync_vih_semantic_index` با JWT عادی
حداکثر دو مقاله در هر درخواست از `rag/export/` می‌گیرد و قطعه‌های تغییرکرده را
در SQLite محلی با دسترسی مالک ذخیره می‌کند. پیمایش با cursor ثابت article ID
انجام می‌شود؛ sync افزایشی از `updated_at` و هم‌پوشانی زمانی استفاده می‌کند تا
به‌روزرسانی هم‌زمان در اجرای بعدی دوباره دیده شود و watermark را از ساعت سرور
می‌گیرد. full scan موفق، رکوردهایی را که دیگر در مبدأ نیستند از ایندکس محلی
حذف می‌کند. هر chunk منبع به پنجره‌های tokenizer-checked با سقف ۱۱۲ token
تقسیم می‌شود تا انتهای متن بی‌صدا حذف نشود؛ citation همان chunk اصلی می‌ماند و
بازهٔ متن بازیابی‌شده هم برمی‌گردد. `search_vih_semantic` رتبهٔ برداری محلی و
نتایج دقیق FTS5 سرور را با RRF ادغام می‌کند و citationهای canonical را نگه
می‌دارد. مسیر مدل، cache مدل و دیتابیس برداری روی هاست مرکزی استفاده نمی‌شوند.
این جست‌وجو هنوز با query set برچسب‌خورده ارزیابی نشده و ابزار اصلی FTS5 برای
CVEهای دقیق در دسترس می‌ماند.

endpoint همگام‌سازی بدون توکن معتبر `403` و برای ورودی نامعتبر `400` می‌دهد؛
فید و RAG داده‌نشده خالی برمی‌گردند. هیچ path یا secret دیتابیس در پاسخ‌ها
بازتاب داده نمی‌شود.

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

در استقرار تازه، migrationها را فقط روی مسیر دیتابیس خصوصی و خالی اجرا کنید؛
فایل قدیمی `API/db.sqlite3` را مستقیم migrate نکنید:

```bash
cd API
python manage.py migrate
```

## توسعهٔ ماژول‌های بعدی

هر پروژهٔ جدید می‌تواند یک connector باریک مشابه اضافه کند: ثبت ماژول در
dashboard registry، صفحات داخلی، endpointهای نسخه‌دار با JWT، و آداپتر فقط
برای دادهٔ همان پروژه. اتصال‌های cross-project باید از شناسه‌های خارجی و API
استفاده کنند؛ foreign key بین دیتابیس‌های جدا تعریف نمی‌شود.

برای ثبت Targetهای Pentest، ارزیابی‌های مجاز، یافته‌های تأییدشده، Knowledge و جست‌وجوی scoped،
مهارت جداگانهٔ
`integrations/hermes/skills/taprepo-agent/SKILL.md` و کلاینت
`integrations/agent-tools/taprepo_agent.py` را استفاده کنید. این مهارت
یافته‌ها را خودکار به متدولوژی منتشر نمی‌کند؛ تغییر متدولوژی از مسیر proposal
مستند VIH و بازبینی انسانی می‌گذرد. قرارداد و رفتار retry در
`docs/architecture/AGENT_DATA_SYNC.md` توضیح داده شده است.
