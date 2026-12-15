# اتصال TAPRepo به هستهٔ مشترک RAG

TAPRepo از `shared-rag-core` برای نرمال‌سازی متن و فارسی، استخراج عبارت جست‌وجو و ساخت query امن FTS5 استفاده می‌کند. موتور جست‌وجوی فعلی آن SQLite FTS5/BM25 است و داده‌ها را در workspace محدود می‌کند. فرمت و نسخهٔ ایندکس موجود تغییر نکرده، چون منطق نرمال‌سازی قبلی و مشترک معادل‌اند؛ دادهٔ اصلی و تاریخچهٔ revisionها همان‌جا باقی می‌مانند.

پایگاه‌داده و مدل‌های TAPRepo، پایگاه جانبی VIH و namespace پروژه‌های آینده مستقل می‌مانند. هر پروژه adapter خودش را برای storage، فیلتر دسترسی و citations نگه می‌دارد؛ کد مشترک فقط منطق retrieval را ارائه می‌دهد. VIH از همین core برای chunking، normalization و queryسازی استفاده می‌کند.

اندازهٔ واحد بازیابی فعلی در دو adapter یکسان نیست: VIH متن مقاله را به chunkهای دارای offset تقسیم می‌کند؛ TAPRepo هر revision جاری را یک سند نگه می‌دارد و FTS روی کل سند جست‌وجو می‌کند. TAPRepo به‌دلیل citation فعلی در سطح revision و سقف اندازهٔ سند، همین مدل سبک را حفظ می‌کند. پروژهٔ تازه می‌تواند از chunker مشترک استفاده کند؛ یکسان‌سازی chunk-level در TAPRepo نیازمند تغییر مدل citation و بازسازی ایندکس آن است.

## نصب در محیط توسعه

در clone مخزن TAPRepo، نصب پروژه هستهٔ مشترک را از نسخهٔ tagشدهٔ GitHub دریافت می‌کند:

```bash
python -m pip install -e .
```

VIH نیز همین نسخهٔ ثابت را از `requirements.txt` می‌گیرد. پروژهٔ جدید هم dependency هسته را از GitHub نصب و `hybrid_search` را با adapterهای خودش صدا می‌زند.

## راهبرد بازیابی

- FTS5/BM25 مسیر همیشگی، آفلاین و کم‌هزینه است.
- dense retrieval اختیاری است و با callback به core اضافه می‌شود.
- اگر dense backend فعال شود، core نتایج lexical و dense را با RRF ادغام می‌کند؛ امتیازهای خام دو موتور با هم جمع نمی‌شوند.
- مدل embedding، reranker یا vector DB تا زمانی که روی corpus و پرسش‌های واقعی برتری و هزینه‌اش اندازه‌گیری نشده، وابستگی اجباری نیست.

استثنای فعلی، adapter اختیاری VIH در MCP است: semantic/hybrid روی لپ‌تاپ
اجرا می‌شود و API مرکزی فقط قطعه‌های authenticated و citationدار را صادر
می‌کند. این adapter، انتخاب lexical هسته و مسیر عمومی Knowledge را تغییر
نمی‌دهد؛ جزئیات در [ADR-0004](ADR-0004-local-vih-semantic-retrieval.md) است.

## قرارداد adapter

adapter باید برای هر نتیجه `id` پایدار، `namespace` پروژه، citation به منبع اصلی و رتبهٔ موتور خودش را برگرداند. فیلتر workspace/مجوز باید پیش از بازگشت نتایج اعمال شود. هر پروژه همچنان مالک schema و پایگاه‌دادهٔ خودش است.
