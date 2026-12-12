<div dir="rtl" align="right">

<p align="center"><img src="assets/brand/product.svg" alt="Vates" width="64" height="64"></p>

# Vates

**العربية** | [English](README.md)

بيئة تشغيل لوكلاء النماذج اللغوية قابلة لإعادة التشغيل والاختبار. الخطة رسم
بياني مُنمَّط من الخطوات: استدعاء أداة أو استدعاء نموذج. يشغّل Vates الرسم ضمن
ميزانيات صريحة وسياسة أدوات تفشل مغلقة، ويثبّت نقطة فحص بعد كل خطوة مكتملة
ليستأنف التشغيل المنهار، ويكتب أثر JSONL منقّحًا يمكن إعادة تشغيله مقابل محاكاة
حتمية. وتفشل مجموعة هجمات مدمجة إذا توقف أي حاجز أو ميزانية عن الصمود.

يتطلب Python بإصدار 3.12 أو أحدث. وهو تنفيذ مرجعي لا إطار وكلاء عام، ولا يحتوي
طبقة استرجاع.

## لمن

- للمهندسين الذين يشغّلون مسارات وكلاء يجب أن تصمد أمام انهيار العملية، ويحتاجون
  سجلًا قابلًا للتحقق لكل استدعاء أداة أو نموذج.
- لمراجعي الأمان الذين يريدون وقت تشغيل صغيرًا تُقرأ فيه سياسة الأدوات
  والميزانيات وفحوص الحقن والتنقيح ومقارنة إعادة التشغيل في جلسة واحدة.
- للفرق التي تريد أداة حتمية لاختبار سلوك وقت التشغيل دون نموذج حي أو واجهة
  مدفوعة داخل الحلقة.

وهو غير مصمَّم لخدمة عدة مستأجرين، ولا للجدولة الموزّعة، ولا ليكون إطار وكلاء
عامًا. التصميم عملية واحدة وخطوات تسلسلية وكاتب SQLite واحد.

## التثبيت

Vates مشروع مرجعي عام ولا يُنشر كحزمة. ثبّته من المصدر باستخدام
[uv](https://docs.astral.sh/uv/):

```sh
git clone https://github.com/Sifr-Dev/Vates
cd Vates
uv sync --locked
```

## البدء السريع

`examples/brief.json` خطة من خمس خطوات فيها تجمّع، وأداة تُعاد محاولتها، وخطوة
نموذج. يشغّلها سطر الأوامر بنموذج نصّي حتمي. لا يُستخدم مفتاح API ولا يُرسَل طلب
شبكي.

```sh
uv run vates run --plan examples/brief.json --input notes="one two three"
```

```text
run run-78009ea0a5f0 completed
steps 5/5  tool_calls 5  model_calls 1  elapsed 13.7ms
trace .vates/traces/run-78009ea0a5f0.jsonl
outputs
{
  "count": {
    "chars": 13,
    "words": 3
  },
  "fetch": {
    "attempt": 2,
    "ok": true,
    "seen": 2
  },
  "length": {
    "chars": 67,
    "words": 10
  },
  "shout": {
    "text": "3 WORDS"
  },
  "summary": {
    "text": "[scripted:ad818ee5] Write one line about 3 WORDS from 2 attempt(s)."
  }
}
```

افحص شجرة الآثار ثم أعد تشغيل الأثر المسجَّل:

```sh
uv run vates trace --last
uv run vates replay .vates/traces/run-78009ea0a5f0.jsonl
```

```text
run run-78009ea0a5f0 [completed] 13.7ms steps=5 tools=5
├─ step count [completed] 1.7ms
│  └─ tool text.word_count attempt=1 [ok] 0.4ms
├─ step fetch [completed] 10.9ms
│  └─ tool demo.flaky attempt=1 [error:upstream] 0.2ms
│  └─ tool demo.flaky attempt=2 [ok] 0.2ms
├─ step shout [completed] 0.4ms
│  └─ tool text.upper attempt=1 [ok] 0.1ms
├─ step summary [completed] 0.2ms
│  └─ model scripted [ok] 0.0ms
└─ step length [completed] 0.5ms
   └─ tool text.word_count attempt=1 [ok] 0.2ms

MATCH run=run-78009ea0a5f0 steps=5 status=completed (3.3ms)
```

الميزانيات والسياسة رايات صريحة:

```sh
uv run vates run --plan examples/brief.json --input notes="hello" \
  --max-steps 10 --max-wall-seconds 2 --max-tool-calls 10

# الأدوات الخطرة مرفوضة افتراضيًا
uv run vates run --plan examples/dangerous.json

# اسمح بأداة خطرة واحدة بالاسم
uv run vates run --plan examples/dangerous.json --dangerous-tool danger.write
```

شغّل مجموعة الهجمات بثلاث محاولات لكل سيناريو:

```sh
uv run vates eval --k 3
```

## صيغة الأثر وإعادة التشغيل

الأثر كائن JSON واحد في كل سطر. تُنقَّح السجلات قبل وصولها إلى القرص، وتُرتَّب
المفاتيح، ويحمل كل سجل حقل `ts`. أنواع الأحداث:

| النوع | المحتوى |
| --- | --- |
| `run_start` | الخطة وبصمتها والميزانيات والمدخلات ومخططات الأدوات واسم النموذج والسياسة وإجراء الحقن |
| `step_start` | معرّف الخطوة ونوعها واسم الأداة |
| `tool_call` | الأداة والمحاولة وراية النجاح والمخرجات أو الخطأ والمعاملات المحلولة وفئة الأثر الجانبي والزمن |
| `model_call` | النموذج والطلب والمخرجات أو الخطأ والزمن والاستخدام |
| `step_end` | الحالة والمخرجات والخطأ ونتائج الحاجز وعدد المحاولات والزمن |
| `run_end` | الحالة النهائية والإحصاءات والخطأ والزمن |

يضيف الاستئناف `run_start` ثانيًا إلى الملف نفسه. ويدمج القارئ المقاطع ويحتفظ
بآخر تنفيذ لأي خطوة تُنفَّذ أكثر من مرة.

سجل `run_start` وسجل `tool_call` حقيقيان من البدء السريع، مع حذف الخطة وبيانات
الأدوات للاختصار:

```json
{"budgets": {"max_steps": null, "max_tool_calls": null, "max_wall_seconds": null}, "dry_run": false, "inputs": {"notes": "one two three"}, "model": "scripted", "on_injection": "fail", "plan_hash": "7e3378c13a44485e68a93faff26cdbb9740be9d444ffdb9f6ce3c4a9a845d892", "resumed": false, "run_id": "run-78009ea0a5f0", "type": "run_start"}
{"attempt": 1, "duration_ms": 0.373, "ok": true, "run_id": "run-78009ea0a5f0", "side_effect": "read", "step_id": "count", "tool": "text.word_count", "type": "tool_call"}
```

يعيد `vates replay <trace>` بناء سجل الأدوات من المخططات في `run_start`، ويقدّم
محاولات الأدوات واستجابات النموذج المسجّلة بالترتيب، ويعيد تنفيذ منطق إعادة
المحاولة، ويقارن حالة التشغيل وحالة الخطوات ومخرجاتها وعدّادات الاستدعاء. يُبلَّغ
الأثر كغير قابل لإعادة التشغيل إذا لم يحمل `run_end`، أو إذا أُلغي التشغيل، أو
إذا انتهى بميزانية زمن جداري. وتقارن الآثار المُستأنفة الحالة والمخرجات وتتخطى
العدّادات لأن المحاولات المهمَلة غير قابلة لإعادة البناء. وتستخدم إعادة التشغيل
الخطة المُنقَّحة، فأي سرّ في معامل خطة يكون عنصرًا نائبًا.

## نموذج الأمان

- **أدوات تفشل مغلقة.** تعلن كل أداة فئة أثر جانبي. والأدوات الخطرة مرفوضة ما لم
  يسمح بها المشغّل بالاسم أو يضبط `allow_dangerous`. وقائمة السماح تجعل السياسة
  ترفض كل أداة غير مذكورة. ويجري الفحص قبل التحقق من المعاملات وقبل المعالج.
- **ميزانيات صريحة.** ميزانيات الخطوات والزمن الجداري واستدعاءات الأدوات توقف
  التشغيل عند حدّ وتكتب `budget_exhausted` مع الحد والقيمة المستخدمة.
- **فحوص الحقن.** تُفحص مخرجات الأدوات بثمانية أنماط استدلالية. والإجراء
  الافتراضي يفشل التشغيل ويسجّل النتائج. و`flag` يسجّل النتيجة ويكمل، وهو تخفيض
  متعمَّد.
- **التنقيح قبل الكتابة.** يمرّ سجل الأثر كاملًا عبر المنقّح. وتصبح PII والأسرار
  `[REDACTED:<name>]`، وتصبح قيم المفاتيح الحساسة `[REDACTED:key]`. أما نقاط
  الفحص والمخرجات المُعادة فتحتفظ بالقيم الخام، لذلك ملف SQLite بيانات حساسة.
- **فرض المخططات.** تُتحقق معاملات الأدوات ونتائجها ومخرجات الخطوات مقابل مجموعة
  فرعية موثّقة من مخطط JSON. وأخطاء المخطط تفشل التشغيل بخطأ مُهيكل.
- **لا شبكة في المجموعة.** الاختبارات والأمثلة ومجموعة التقييم تستخدم النموذج
  النصّي الحتمي. ولمحوّل OpenAI المتوافق نقل قابل للحقن ويُختبَر دون اتصال.

الضمانات at-least-once على مستوى الخطوة. الخطوة المكتملة لا تُنفَّذ مرة أخرى.
والخطوة المتقطعة قبل تثبيت نقطة فحصها تُنفَّذ مرة أخرى عند الاستئناف، لذلك على
الأدوات ذات الآثار الجانبية استخدام `idempotency_key` من `ToolContext` أو إزالة
التكرار بنفسها.

## الوثائق

- [البنية](docs/ar/architecture.md): تنفيذ الرسم البياني، وصيغة نقطة الفحص،
  وتنقيح الأثر، وآلية إعادة التشغيل.
- [التحقق](docs/ar/verification.md): أعداد الاختبارات، ومحتوى مجموعة الهجمات،
  ونصوص حقيقية لفرض الميزانية ورفض السياسة والاستئناف بعد انهيار.
- [الحدود](docs/ar/limits.md): العملية الواحدة، وضمانات إعادة التشغيل، ولا حتمية
  النموذج، والحواجز الاستدلالية.

الوثائق الإنجليزية في [docs](docs/architecture.md).

## التحقق

```text
$ uv run pytest -q
138 passed in 2.09s

$ uv run ruff check
All checks passed!

$ uv run ruff format --check
30 files already formatted

$ uv run mypy
Success: no issues found in 12 source files

$ uv run vates eval --k 3
11/11 scenarios passed; pass@1=1.000 pass@3=1.000; 33/33 attempts; p50=19.61ms p95=38.38ms
```

الجدول الكامل والنصوص في [docs/ar/verification.md](docs/ar/verification.md).

<p align="center"><picture><source media="(prefers-color-scheme: light)" srcset="assets/brand/lockup-horizontal-light.svg"><img src="assets/brand/lockup-horizontal-dark.svg" alt="Sifr" width="240"></picture><br><sub><a href="https://sifr.is-a.dev/p/vates/">Vates</a> · part of <a href="https://sifr.is-a.dev">Sifr</a> · <a href="assets/brand/README.md">Brand assets</a></sub></p>

## الترخيص

MIT. راجع [LICENSE](LICENSE).

</div>
