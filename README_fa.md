# TAPRepo - مخزن هدف و پارامتر حمله

یک API شخصی و ایمن برای تست‌نفوذگران. ساخته‌شده با Django REST Framework،
این ابزار اهداف آسیب‌پذیر، پارامترهای مشکوک و آسیب‌پذیری‌های کشف‌شده در
تست‌های امنیتی را ذخیره و دسته‌بندی می‌کند. TAPRepo مانند یک «مغز دوم»
ساختاریافته و قابل جستجو عمل می‌کند و یافته‌های پراکنده را به هوش قابل
استفادهٔ مجدد تبدیل می‌کند.

## 🎯 هدف

در تست‌های نفوذ مکرر وب، بارها با پارامترهای آسیب‌پذیر مشابهی مانند
`id`، `user_id` و `redirect` در اهداف مختلف مواجه می‌شدم. TAPRepo
این مشکل را با این قابلیت‌ها حل می‌کند:

- ثبت اهداف به همراه جزئیات زیرساخت (زیردامنه‌ها، IPها، CIDRها، ASNها)
- ذخیره‌سازی پارامترهای مشکوک بر اساس نوع حمله (SQLi, XSS, IDOR و غیره)
- الصاق رکوردهای دقیق آسیب‌پذیری به هر هدف
- پرس‌وجوی بعدی بر اساس سایت، نوع حمله یا نام پارامتر برای تست‌های
  سریع‌تر و ساختاریافته‌تر

## ⚙️ فناوری‌ها

- **بک‌اند:** Python 3.12+, Django 6.x، Django REST Framework
- **احراز هویت:** JWT با استفاده از `djangorestframework-simplejwt`
  به همراه چرخش توکن و لیست سیاه (Blacklist)
- **محدودیت نرخ:** کلاس‌های Throttling توکار DRF (قابل تنظیم برای هر View)
- **تنظیمات:** `python-decouple` — اطلاعات محرمانه در فایل `.env`
  ذخیره می‌شوند و هرگز در کد قرار نمی‌گیرند
- **پایگاه داده:** SQLite به‌عنوان منبع اصلی دادهٔ محلی
- **مستندات API:** DRF Browsable API

لایهٔ جست‌وجوی دانش از هستهٔ سبک مشترک با VIH استفاده می‌کند. برای قرارداد adapter و اتصال پروژهٔ تازه، [راهنمای هستهٔ مشترک RAG](docs/architecture/SHARED_RAG_CORE.md) را ببینید.

## 🔒 ویژگی‌های امنیتی

- **توکن‌های JWT** پس از **۳۰ دقیقه** منقضی می‌شوند؛ توکن‌های تازه‌سازی
  پس از **۱ روز** با چرخش خودکار و قرارگیری در لیست سیاه.
- **همهٔ endpointها** نیازمند احراز هویت (`IsAuthenticated`) هستند.
- **endpoint دریافت توکن** برای جلوگیری از حملات Brute-force دارای
  محدودیت نرخ است.
- **کلیدهای محرمانه و اطلاعات حساس** از طریق متغیرهای محیطی (`.env`)
  و کتابخانهٔ `python-decouple` مدیریت می‌شوند — هرگز در کنترل نسخه
  ذخیره نمی‌شوند.
- **Throttling** برای کنترل دقیق نرخ درخواست‌ها روی هر ViewSet قابل
  اعمال است.

## 📦 نصب و راه‌اندازی

```bash
git clone https://github.com/RezaChabok/TAPRepo.git
cd TAPRepo
python -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements.txt
python -m pip install .
```

فایل `requirements.txt` وابستگی‌های پایه و API را نصب می‌کند؛ نصب خود TAPRepo از `pyproject.toml` هستهٔ مشترک RAG را هم با نسخهٔ ثابت می‌گیرد. `requests` اختیاری است و فقط برای اسکریپت‌های HTTP قدیمی لازم می‌شود.

### متغیرهای محیطی

برای API، `API/.env.example` را به `API/.env` کپی کنید و `SECRET_KEY` یکتایی بسازید؛ مقدار نمونه را استفاده نکنید. CLI محلی و سرور باید از یک مسیر پایگاه داده استفاده کنند. ابتدا یک مسیر جدید و خالی انتخاب و آن را مقداردهی کنید؛ `taprepo init` پایگاه دادهٔ موجود و ناشناخته را نمی‌پذیرد:

```bash
export TAPREPO_DB_PATH="$HOME/.local/share/taprepo/taprepo.sqlite3"
taprepo init
```

در `API/.env` همین `TAPREPO_DB_PATH` را تنظیم کنید:

```ini
SECRET_KEY='یک-کلید-تصادفی-و-محرمانه'
DEBUG=False
ALLOWED_HOSTS='127.0.0.1,localhost'
TAPREPO_DB_PATH=~/.local/share/taprepo/taprepo.sqlite3
```

سپس ابرکاربر بسازید و سرور را از پوشهٔ `API` اجرا کنید:

```bash
cd API
python manage.py createsuperuser
python manage.py runserver
```

برای پایگاه دادهٔ موجود، `migrate` را روی تنها نسخه اجرا نکنید؛ ابتدا دستورالعمل `docs/architecture/MIGRATION.md` را دنبال کنید.

## 🔐 احراز هویت

TAPRepo فقط از JWT استفاده می‌کند. برای دریافت توکن دسترسی (Access Token):

```
POST /api/token/
{
    "username": "your_username",
    "password": "your_password"
}
```

پاسخ شامل دو توکن خواهد بود:

```json
{
    "access": "eyJ...",
    "refresh": "eyJ..."
}
```

توکن دسترسی را در تمام درخواست‌های بعدی همراه کنید:

```
Authorization: Bearer <access_token>
```

زمانی که توکن دسترسی منقضی شد (۳۰ دقیقه)، از توکن تازه‌سازی استفاده کنید:

```
POST /api/token/refresh/
{
    "refresh": "eyJ..."
}
```

توکن تازه‌سازی قدیمی به طور خودکار **لیست سیاه** می‌شود و یک جفت
توکن جدید صادر می‌گردد.

## 📡 نمای کلی API

### اهداف (Targets)

| متد | مسیر | توضیح |
|--------|----------|-------------|
| GET | `/targets/` | لیست تمام اهداف (فیلتر با `address`) |
| POST | `/targets/` | ایجاد یک هدف به همراه زیردامنه‌ها، IPها، CIDRها، ASNها و آسیب‌پذیری‌ها |
| PUT | `/targets/update_target/` | افزودن زیردامنه، IP و... به یک هدف موجود |
| GET | `/targets/all_subdomains/` | لیست تمام زیردامنه‌ها در تمام اهداف |

**نمونه ایجاد هدف:**

```json
POST /targets/
{
  "address": "example.com",
  "name": "Example Corp",
  "behind_cdn": false,
  "subdomains": ["dev.example.com", "admin.example.com"],
  "ips": ["192.168.1.1"],
  "cidrs": ["192.168.1.0/24"],
  "asns": ["AS15169"],
  "vulnerabilities": [
    {
      "name": "SQLi in /login",
      "attack_vector": "SQL Injection",
      "description": "Blind SQL injection in username parameter",
      "cvss": "8.8",
      "write_up": "Details...",
      "report": "https://example.com/report"
    }
  ]
}
```

### پارامترها (Parameters)

| متد | مسیر | توضیح |
|--------|----------|-------------|
| GET | `/parameters/` | لیست پارامترها (فیلتر با `site`، `type`، `top`) |
| POST | `/parameters/` | ذخیره یک پارامتر تکی یا گروهی (آرایه `params`) |

**نمونه‌های پرس‌وجو:**

```
GET /parameters/?type=SQLi
GET /parameters/?site=example.com&type=XSS
GET /parameters/?top=10
```

**نمونه ایجاد گروهی:**

```json
POST /parameters/
{
  "site": "example.com",
  "type": "IDOR",
  "params": [
    {"name": "user_id"},
    {"name": "order_id"}
  ]
}
```

## 🖥️ رابط محلی و ابزارهای HTTP قدیمی

فرمان `taprepo` مستقیماً با SQLite محلی کار می‌کند و به سرور HTTP، اعتبارنامه یا شبکه نیاز ندارد:

```bash
python -m pip install .
taprepo init
WORKSPACE_ID=$(taprepo workspace create --name client-a --json | python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
taprepo target add --workspace "$WORKSPACE_ID" --address example.com --ip 192.0.2.10
taprepo parameter add --workspace "$WORKSPACE_ID" --name user_id --site example.com --type IDOR
taprepo document add notes.md --workspace "$WORKSPACE_ID"
taprepo search "access control remediation" --workspace "$WORKSPACE_ID" --mode lexical --json
taprepo export --workspace "$WORKSPACE_ID" --format jsonl --output client-a.jsonl
taprepo backup --output client-a-backup.sqlite3
taprepo restore --input client-a-backup.sqlite3 --dry-run
```

پایگاه داده به‌صورت پیش‌فرض در `~/.local/share/taprepo/taprepo.sqlite3` ساخته می‌شود؛ با `TAPREPO_DB_PATH` می‌توان مسیر را تغییر داد. اگر چند workspace دارید، شناسهٔ درست را با `--workspace` مشخص کنید. حالت‌های `semantic` و `hybrid` هنوز provider ندارند و به‌صورت آشکار به جست‌وجوی لغوی برمی‌گردند.

اسکریپت‌های `targets` و `parameters` برای سازگاری حفظ شده‌اند، اما به API احراز هویت‌شده و در حال اجرا درخواست HTTP می‌فرستند. برای آن‌ها بستهٔ اختیاری `requests` را با `python -m pip install '.[legacy-http]'` نصب کنید و اعتبارنامه را صریحاً تنظیم کنید؛ هیچ اعتبارنامهٔ پیش‌فرضی وجود ندارد:

```bash
export TAPREPO_USER="your_user"
export TAPREPO_PASS="your_password"
export TAPREPO_URL="http://127.0.0.1:8000"
./parameters --get --site example.com --type SQLi
./targets --all_subdomains
```

پیش از اجرای migration روی داده‌های موجود، دستورالعمل `docs/architecture/MIGRATION.md` را بخوانید.

## 🧪 نحوهٔ استفاده در فرایند تست نفوذ

۱. **شناسایی:** یک endpoint جذاب مانند `/api/user?id=123` در
   `example.com` پیدا می‌کنم.
۲. **ثبت:** به `/parameters/` درخواست POST می‌زنم با
   `site=example.com`، `type=IDOR` و `params=["id"]`.
۳. **بازیابی:** هفته‌ها بعد، وقتی API مشابهی را تست می‌کنم،
   `GET /parameters/?type=IDOR` می‌گیرم و بلافاصله یک لیست
   مرتب از نام پارامترها برای Fuzzing دارم
   (مثل `id`، `user_id`، `order_id`).
۴. **مدیریت اهداف:** تمام زیردامنه‌ها، IPها، CIDRها، ASNها و
   آسیب‌پذیری‌های یک هدف را به صورت یکجا از طریق
   `/targets/` نگهداری می‌کنم.

## 👤 نویسنده

رضا چابک – [گیت‌هاب](https://github.com/RezaChabok)

## 📄 مجوز

[MIT](https://choosealicense.com/licenses/mit/)
