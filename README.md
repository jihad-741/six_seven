# أداة اختبار زر الموافقة وتحديد الموقع (`r.py`)

أداة تعمل على Windows 11 بالأمر `py r.py`، وتشغّل Chrome أو Edge أو Firefox في الخلفية (Headless).

## 1. البنية التقنية

| المرحلة | ما يحدث |
|---|---|
| الاكتشاف | البحث في سجل Windows (App Paths) ومجلدات التثبيت. Brave مستبعد، ومسار المتصفح يُمرَّر صراحة لـ Selenium |
| الاختيار | `auto` يختار الأقل عدد عمليات ثم الأقل ذاكرة، وإن فشل تشغيله ينتقل للتالي |
| الملف الشخصي | مجلد مؤقت لكل تشغيل، يُحذف بعد الإغلاق. متصفحك وملفك الشخصي لا يُمسّان |
| محاكاة الموقع | Chrome/Edge عبر CDP، وFirefox عبر WebDriver BiDi. تُفعَّل **قبل** فتح الموقع، وإن فشلت لا يُمنح أي إذن |
| الإذن | `geolocation` فقط، ولأصل (origin) الموقع المحدد فقط. الكاميرا والمايكروفون والإشعارات تبقى مرفوضة |
| التحقق | ثلاث نتائج منفصلة: نقر زر الموقع، ثم حالة الإذن، ثم الإحداثيات |

في تقرير JSON:

- `website_geo_button_clicked`: نُقر زر الموقع الإلكتروني (عنصر HTML).
- `browser_permission_granted`: حالة إذن المتصفح أصبحت `granted`.
- `api_returned_coordinates`: استدعاء الأداة نفسها لواجهة Geolocation أعاد الإحداثيات المحاكاة.
- `website_received_coordinates`: **كود الموقع نفسه** استلم الإحداثيات. يُرصد ذلك داخل الصفحة، ولا يثبت وصولها إلى خادم الموقع.
- القيمة `null` تعني أن الخطوة لم تُجرَّب.

## 2. المتطلبات والتثبيت

- Python 3.10 أو أحدث (مع مشغّل `py`).
- متصفح محدَّث واحد على الأقل من الثلاثة.
- اتصال بالإنترنت في أول تشغيل، لأن Selenium Manager ينزّل الـ driver المناسب.

```bat
py -m pip install --upgrade "selenium>=4.55,<5" psutil
```

## 3. التشغيل من CMD

ضع `r.py` في مجلد، مثلاً `C:\geo-test`، ثم:

```bat
cd /d C:\geo-test
py --version
py -m pip install --upgrade "selenium>=4.55,<5" psutil

rem 1) اختبار ذاتي على صفحة محلية مدمجة (ابدأ به)
py r.py --self-test
py r.py --self-test --browser chrome
py r.py --self-test --browser edge
py r.py --self-test --browser firefox

rem 2) موقعك (بعد تعديل الإعدادات أعلى الملف)
py r.py

rem 3) نقر الأزرار مع إبقاء إذن الموقع مرفوضاً
py r.py --no-grant

rem رمز الخروج: 0 نجاح، 1 فشل خطوة، 2 مشكلة في الإعداد
echo %ERRORLEVEL%
```

التقرير يُطبع على الشاشة ويُحفظ في `report.json` بجانب الملف. رسائل التقدم تظهر على stderr، فيمكنك كتابة `py r.py > out.json`.

> **مهم:** القيمة الافتراضية `URL = "https://example.com"` لا تحتوي زر موافقة، لذا سيعطي `py r.py` الخطأ `consent_button_not_found` إلى أن تضع رابط موقعك.

## 4. الإعدادات وتحديد زر الموقع

كل الإعدادات أعلى `r.py`: ‏`URL` و`CONSENT_BUTTON_SELECTOR` و`GEO_BUTTON_*` و`GEO_LATITUDE` و`GEO_LONGITUDE` و`GEO_ACCURACY` و`PAGE_TIMEOUT` و`ELEMENT_TIMEOUT` و`GEO_TIMEOUT` و`BROWSER_PREFERENCE`.

`WEBSITE_HAS_GEO_BUTTON = False` (الافتراضي): الموقع لا يملك زراً خاصاً ويطلب الإذن من المتصفح مباشرة، فيُمنح الإذن قبل فتح الصفحة. اجعلها `True` إذا كان للموقع زر.

**لمعرفة محدِّد (selector) زر الموقع:**

1. شغّل `py r.py` مرة دون ضبطه. ستجد في التقرير `geo_button_candidates` وفيه HTML للأزرار الظاهرة بعد الموافقة (حتى 25 زراً من الصفحة الرئيسية).
2. أو افتح الموقع في متصفحك، وانقر الزر بالزر الأيمن ← **Inspect** وانسخ عنصره.
3. اختر ما يميّزه، بهذا الترتيب: `id`، ثم سمة `data-*` أو `name`، ثم النص.

الأمثلة التالية **توضيحية فقط**، وليست قيم موقعك:

```python
# <button id="abc">...</button>
GEO_BUTTON_SELECTOR = "#abc"

# <button data-action="xyz">...</button>
GEO_BUTTON_ATTRIBUTES = {"data-action": "xyz"}

# بالنص الظاهر أو الاسم المتاح (مطابقة كاملة). لا تنسَ الفاصلة
GEO_BUTTON_TEXTS = ("النص كما يظهر على الزر",)
```

إذا ضبطت أكثر من خيار فيجب أن تتحقق كلها. وإذا طابق أكثر من عنصر، لا تنقر الأداة شيئاً وتعطي `geo_button_ambiguous`.

## 5. مثال على مخرجات النجاح

تقرير حقيقي من `--self-test --browser chrome` شغّلته على Linux. على جهازك ستختلف قيم `binary` و`version` والمنفذ والوقت.

```json
{
  "status": "success",
  "started_at": "2027-01-01T14:44:35+00:00",
  "url": "http://127.0.0.1:39631/",
  "final_url": "http://127.0.0.1:39631/site?consent=1",
  "http_status": 200,
  "mode": "geolocation_test",
  "self_test": true,
  "browser": {
    "name": "chrome",
    "version": "159.0.8154.112",
    "binary": "/usr/bin/google-chrome",
    "headless": true,
    "preference": "chrome",
    "usage_at_selection": {
      "chrome": {
        "processes": 0,
        "memory_mb": 0.0
      },
      "firefox": {
        "processes": 0,
        "memory_mb": 0.0
      }
    }
  },
  "steps": {
    "browser_started": true,
    "page_loaded": true,
    "consent_button_clicked": true,
    "consent_dismissed": true,
    "geo_button_detected": true,
    "website_geo_button_clicked": true,
    "browser_permission_granted": true,
    "api_returned_coordinates": true,
    "website_received_coordinates": true
  },
  "geolocation": {
    "simulated": true,
    "profile": "SIMULATED-TEST-PROFILE",
    "configured": {
      "latitude": 51.4779,
      "longitude": -0.0015,
      "accuracy": 25.0
    },
    "api_probe": {
      "accuracy": 25,
      "latitude": 51.4779,
      "longitude": -0.0015,
      "ok": true
    },
    "website_api_events": [
      {
        "method": "getCurrentPosition",
        "event": "requested"
      },
      {
        "method": "getCurrentPosition",
        "event": "success",
        "latitude": 51.4779,
        "longitude": -0.0015,
        "accuracy": 25
      }
    ]
  },
  "permissions": {
    "camera": "denied",
    "clipboard-read": "denied",
    "geolocation": "granted",
    "microphone": "denied",
    "notifications": "denied"
  },
  "cleanup": {
    "browser_closed": true,
    "profile_removed": true
  },
  "warnings": [],
  "errors": [],
  "duration_seconds": 4.1
}
```

## 6. استكشاف الأخطاء

| الخطأ أو العَرَض | الحل |
|---|---|
| `Missing dependency` | ثبّت بنفس المشغّل: `py -m pip install ...` |
| `no_browser` / `browser_not_installed` | ثبّت المتصفح من موقعه الرسمي. نسخة Firefox من Microsoft Store لا تُكتشف |
| `browser_start_failed` | حدّث المتصفح، وتأكد أن مضاد الفيروسات أو سياسة المؤسسة لا تمنع الـ driver أو التصحيح عن بُعد |
| تعذّر تنزيل الـ driver | تحقق من الشبكة والـ proxy (`set HTTPS_PROXY=...`)، أو نزّله يدوياً وحدد `SE_CHROMEDRIVER` أو `SE_EDGEDRIVER` أو `SE_GECKODRIVER` بمساره |
| `consent_button_not_found` | تحقق من المحدِّد، أو زد `ELEMENT_TIMEOUT`. قد لا يظهر الزر في منطقتك أو قد تكون الصفحة مختلفة في Headless |
| `geo_button_not_found` | راجع `geo_button_candidates`. انتبه لمطابقة النص الكاملة |
| `geolocation_override_failed` | حدّث المتصفح (خصوصاً Firefox) |
| `unexpected_origin` | الموقع حوّلك إلى نطاق آخر. أضفه إلى `EXTRA_ALLOWED_ORIGINS` إن كنت تثق به |
| `insecure_context` | استخدم HTTPS. واجهة الموقع لا تعمل على HTTP إلا على localhost |
| `website_did_not_receive_coordinates` | راجع `website_api_events`: قد يكون الزر خاطئاً، أو يعتمد الموقع على IP، أو يعمل داخل iframe من نطاق آخر |
| بقي مجلد `geo-automation-*` في `%TEMP%` | أوقف الأداة بـ Ctrl+C لا بإغلاق النافذة، فالإغلاق القسري يمنع التنظيف |

## 7. حدود معروفة

- **ما اختُبر:** Chrome for Testing 159 وFirefox 162 على Linux. **لم يُختبر على Windows 11 ولا على Edge.** شغّل `--self-test` لكل متصفح لديك أولاً.
- **لا يوجد وضع للموقع الحقيقي:** وضع Headless لا يستطيع عرض طلب تأكيد لك، لذلك إما إحداثيات محاكاة أو رفض.
- **Firefox:** المحاكاة تعتمد على WebDriver BiDi. وكاحتياط، مصادر الموقع الحقيقية في Windows معطَّلة في الملف المؤقت.
- **iframe من نطاق آخر:** يمكن نقر الأزرار داخله (مستوى واحد)، لكن قد لا يُرصد استلامه للإحداثيات.
- **النوافذ المنبثقة والتبويبات الجديدة** غير مشمولة.
- **Headless:** بعض المواقع تحجبه أو تغيّر محتواها. الأداة لا تحاول إخفاء كونها آلية.
- **"الأقل استخداماً"** تقدير تقريبي من العمليات الجارية لحظة التشغيل، وليس من سجل الاستخدام.
