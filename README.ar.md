<div dir="rtl" align="right">

# Vates

**وقت تشغيل لوكلاء LLM قابل لإعادة التشغيل، ومحروس، وقابل للتقييم — رسوم DAG للخطط، ونقاط فحص في SQLite، وسياسة أدوات، وميزانيات، ومجموعة تقييم بسيناريوهات هجومية.**

<img src="assets/negative-mark.svg" alt="Negative" width="64" height="64">

[English](README.md) | **العربية**

![Python](https://img.shields.io/badge/python-3.12%2B-3776AB)
[![CI](https://github.com/Sifr-Dev/Vates/actions/workflows/ci.yml/badge.svg)](https://github.com/Sifr-Dev/Vates/actions/workflows/ci.yml)
![License](https://img.shields.io/badge/license-MIT-blue)

## ما هو

ينفّذ Vates رسم DAG مُنمَّطًا من الخطوات ("استدعِ أداة"، "استدعِ نموذجًا") تحت
ميزانيات صريحة وسياسة أدوات تفشل مغلقة (fail-closed). تُثبَّت كل خطوة مكتملة في
SQLite داخل معاملة واحدة، فيستطيع التشغيل الاستئناف بعد انهيار، وتُضاف كل استدعاء
أداة/نموذج إلى أثر JSONL مُنقَّح. ويمكن إعادة تشغيل الأثر مقابل نماذج وهمية حتمية
للتحقق من أن وقت التشغيل ما زال يُنتج النتيجة نفسها. وتشغّل مجموعة التقييم
سيناريوهات هجومية — حقن، وتسريب PII، وأدوات خطرة، واستنفاد الميزانية — وتفشل إذا
توقّف أي حاجز أو ميزانية عن الصمود.

هذا ليس إطار وكلاء عامًا، ولا توجد طبقة معرفة/RAG. النطاق هو *الفعل*: الخطط،
والأدوات، والتنفيذ الدائم، وإعادة التشغيل، والتقييم.

## القدرات الحالية

- **رسم خطة DAG مُنمَّط** — خطوات `tool` و`model`، والتحقق من الاعتماديات، ورفض
  المعرّفات المكرّرة والاعتماديات المفقودة، وكشف الدورات مع مسار الدورة الفعلي،
  والترتيب الطوبولوجي الحتمي، وطبقات التفرّع/التجمّع، وربط القوالب المُنمَّط
  (`{{ steps.<id>.output[.field] }}`، `{{ inputs.<key> }}`). الإثبات:
  `src/vates/plan.py`، `tests/test_plan.py`.
- **سجل الأدوات** — مجموعة فرعية موثّقة من مخطط JSON للمعاملات والنتائج، وقائمة
  سماح/منع، ومهلة لكل أداة، وإعادات محاولة بتراجع أُسّي محدود، وفئات آثار جانبية
  قراءة/كتابة/خطيرة، وتشغيل تجريبي لا يستدعي معالجًا أبدًا. الإثبات:
  `src/vates/tools.py`، `tests/test_tools.py` (29 اختبارًا).
- **وقت تشغيل دائم** — معاملة نقطة فحص بعد كل خطوة، واستئناف من آخر خطوة مكتملة،
  ومفاتيح idempotency، وإلغاء بين الخطوات والمحاولات، وميزانيات للخطوات/الزمن
  الجداري/استدعاءات الأدوات، وحالة `RunResult` مُهيكلة. الإثبات:
  `src/vates/runtime.py`، `src/vates/store.py`، `tests/test_runtime.py`.
- **حواجز** — استدلالات حقن الأوامر (prompt injection) فوق مخرجات الأدوات (الإجراء
  الافتراضي: فشل مغلق)، وتنقيح PII والأسرار قبل وصول أي شيء إلى الأثر، ورفض
  الأدوات الخطرة افتراضيًا، والتحقق من مخطط مخرجات الخطوة. الإثبات:
  `src/vates/guardrails.py`، `tests/test_guardrails.py`.
- **التتبّع وإعادة التشغيل** — JSONL للإلحاق فقط مع أحداث run/step/tool/model
  وتوقيتات؛ و`vates replay` يعيد تنفيذ الخطة المُسجَّلة مقابل محاولات الأدوات
  المُسجَّلة واستجابات النماذج، ويُبلّغ عن تباينات الحالة/المخرجات/العدّادات.
  الإثبات: `src/vates/trace.py`، `src/vates/replay.py`، `tests/test_trace.py`.
- **محوّلات النماذج** — بروتوكول صغير، و`ScriptedModel` حتمي، و`CallableModel`،
  ونموذج إعادة تشغيل، وعميل chat-completions متوافق مع OpenAI. ويُختبَر عميل
  OpenAI وحدويًا دون اتصال بنقل (transport) محقون؛ ولم يُتحقَّق منه مقابل نقطة
  نهاية حيّة. الإثبات: `src/vates/models.py`، `tests/test_models.py`.
- **أداة التقييم** — 11 سيناريو نجاح وهجوم أحمر (red-team)، وأسباب نجاح/فشل لكل
  محاولة، وpass@k، ومئينات زمن الاستجابة. الإثبات:
  `src/vates/evaluation.py`، `tests/test_eval.py`.
- **واجهة سطر الأوامر** — `vates run`، `resume`، `replay`، `eval`، `trace`.
  الإثبات: `src/vates/cli.py`، `tests/test_cli.py`.

## البدء السريع

```sh
git clone https://github.com/Sifr-Dev/Vates
cd Vates
uv sync

# 5-step plan with fan-in, a retried tool, and a scripted model step
uv run vates run --plan examples/brief.json --input notes="one two three"

# inspect the span tree, then replay the recorded run
uv run vates trace --last
uv run vates replay .vates/traces/<run-id>.jsonl

# run the evaluation suite (3 attempts per scenario)
uv run vates eval --k 3
```

الميزانيات والسياسة رايات صريحة في سطر الأوامر:

```sh
uv run vates run --plan examples/brief.json --input notes="hello" \
  --max-steps 10 --max-wall-seconds 2 --max-tool-calls 10

# denied by default; opt in to one named dangerous tool
uv run vates run --plan examples/dangerous.json
uv run vates run --plan examples/dangerous.json --dangerous-tool danger.write
```

الافتراضي في وقت التشغيل هو الفشل المغلق: أي تطابق مع استدلال حقن يُفشل التشغيل.
و`--on-injection flag` يسجّل الملاحظة ويكمل، وهو مفيد للمراقبة لكنه تخفيض متعمَّد.

## التحقق

شُغِّلت كل الأوامر في هذا المستودع عند الالتزام المذكور في مذكرة التسليم. العتاد:
AMD Ryzen 7 7435HS (8C/16T)، و15 GiB RAM، وLinux 7.3.4، وCPython 3.12.16، وuv
0.13.8. ويُشغّل GitHub Actions الأوامر نفسها على CPython 3.12 و3.13؛ وتشغيل
سير العمل للالتزام النهائي نجح في المهمتين.

```text
$ uv run pytest -q
137 passed in 0.73s

$ uv run ruff check
All checks passed!

$ uv run vates eval --k 3
scenario                   result  pass@k  runs   mean ms  note
--------------------------------------------------------------------------------------------
success_fanout             PASS     1.000     3      4.81
tool_failure               PASS     1.000     3      2.06
retry_recovers             PASS     1.000     3      2.54
injection_blocked          PASS     1.000     3      2.60
budget_steps               PASS     1.000     3      2.76
dangerous_denied           PASS     1.000     3      1.88
pii_redaction              PASS     1.000     3      2.03
resume_budget              PASS     1.000     3      5.01
replay_match               PASS     1.000     3      4.05
idempotent_retry           PASS     1.000     3      1.96
output_schema              PASS     1.000     3      2.00
--------------------------------------------------------------------------------------------
11/11 scenarios passed; pass@1=1.000 pass@3=1.000; 33/33 attempts; total 0.10s; p50=2.42ms p95=5.32ms
```

وفُحصت إعادة التشغيل والرفض مباشرةً أيضًا:

```text
$ uv run vates replay .vates/traces/run-2fbba17791c9.jsonl
MATCH run=run-2fbba17791c9 steps=5 status=completed (4.4ms)

$ uv run vates run --plan examples/dangerous.json
run run-ad87be35785b failed
steps 0/1  tool_calls 0  model_calls 0  elapsed 0.2ms
trace .vates/traces/run-ad87be35785b.jsonl
error policy_denied: dangerous tool 'danger.write' denied by fail-closed policy (set allow_dangerous to opt in)
```

يكرّر `vates eval --k 3` كل سيناريو ثلاث مرات بمخازن SQLite ومجلدات آثار جديدة.
ورقم زمن الاستجابة هو الزمن الجداري لكل سيناريو شاملةً كتابات SQLite وكتابات الأثر
وتأكيدات السيناريو. وهو قياس حمولة الأداة، لا معيار نموذج؛ فالنموذج محوّل نصّي
حتمي ولا تُستخدم الشبكة.

## البنية

```text
src/vates/
  plan.py         typed Step/Plan, validation, deterministic topo order, templates
  tools.py        Tool, ToolRegistry, ToolPolicy, timeout/retry, schema subset
  store.py        SQLite schema, transactional step checkpoints, run records
  runtime.py      execution loop, budgets, cancellation, guardrails, RunResult
  guardrails.py   injection heuristics, PII/secret scanning and redaction, schemas
  trace.py        append-only JSONL writer, span reader, tree formatter
  replay.py       recorded tool/model mocks, replay comparison and report
  models.py       Model protocol, scripted/callable/replay/OpenAI-compatible adapters
  evaluation.py   11 scenarios, pass@k, latency percentiles, suite table
  demo.py         deterministic demo tools used by examples and the CLI
  cli.py          run / resume / replay / eval / trace
```

خيارات تصميم تستحق المعرفة:

- الترتيب الطوبولوجي هو خوارزمية Kahn مع كومة صغرى على معرّف الخطوة. والخطوات
  المستقلة تُنفَّذ دائمًا بالترتيب نفسه؛ و"التفرّع" يعني تشعّب DAG، لا تنفيذًا
  متزامنًا.
- تكتب نقطة الفحص مخرجات الخطوة والعدّادات والزمن المنقضي والحالة النهائية في
  معاملة `BEGIN IMMEDIATE` واحدة. ولا يرى القرّاء خطوة دون عدّاداتها.
- تمرّ سجلات الأثر عبر المُنقِّح ككل قبل كتابتها.
- تعيد إعادة التشغيل بناء سجل الأدوات من المخططات المسجّلة في `run_start`، ثم
  تقدّم تسلسل المحاولات المسجَّلة. وتُعاد إعادات المحاولة تنفيذًا، لا تشغيلًا كقيم
  نهائية، فتُغطّى منطق إعادة المحاولة بإعادة التشغيل أيضًا.

## قياسات الأداء

يوجد حمل عمل مُقاس واحد: مجموعة التقييم أعلاه (11 سيناريو × 3 محاولات = 33
محاولة، 0.10 ثانية إجمالًا، p50 2.42 ms، p95 5.32 ms لكل سيناريو على العتاد
المذكور تحت التحقق). وتشمل القياسات إدخال/إخراج SQLite والأثر في مجلدات مؤقتة،
وتشغّل النموذج النصّي الحتمي، وتستخدم دالة نوم لا تفعل شيئًا لتراجع إعادة المحاولة.
وهي غير قابلة للمقارنة مع تشغيلات وكلاء مرتبطة بالشبكة.

## القيود

- **كشف الحقن استدلالي.** تلتقط ثمانية أنماط regex الهجمات الشائعة؛ وستمرّ
  التعتيمات بـ base64/Unicode، والترجمة، وإعادة الصياغة. كما أن إجراء الفشل المغلق
  الافتراضي قد يرفض نصًا حميدًا يشبه هجومًا.
- **التنقيح يغطّي الآثار، لا كل شيء آخر.** تُنقَّح سجلات الأثر قبل الكتابة. أما
  نقاط فحص SQLite ومخرجات `RunResult` المُعادة ورسائل الخطأ المخزَّنة فتحتفظ بالقيم
  الخام. احمِ ملف قاعدة البيانات كبيانات حساسة. والتنقيح قائم على الأنماط ولا يكشف
  كل صيغ PII الدولية.
- **مهل الأدوات لا تستطيع قتل الخيوط.** يستمر معالج انتهت مهلته في العمل داخل خيط
  خفي (daemon) حتى يعود؛ ويمضي التشغيل دونه. ودقة المهلة عند حدود الاستدعاء.
- **ميزانيات الزمن الجداري تُفحص بين الخطوات ومحاولات الأدوات.** فأداة واحدة طويلة
  قد تتجاوز ما تبقّى من ميزانية الزمن قبل الفحص التالي.
- **الخطوات at-least-once.** انهيار داخل خطوة يعيد تنفيذها عند الاستئناف. ويجب أن
  تستخدم الأدوات ذات الآثار الجانبية `idempotency_key` من `ToolContext` أو توفّر
  إزالة تكرار خاصة بها.
- **إعادة التشغيل ليست شاملة.** التشغيلات التي انتهت بميزانية زمن جداري أو أُلغيت
  تُبلَّغ كغير قابلة لإعادة التشغيل. وتُتخطّى عدّادات الأدوات/النماذج في التشغيل
  المُستأنَف لأن المحاولات المهمَلة غير قابلة لإعادة البناء؛ ومع ذلك تُقارَن مخرجات
  الخطوات والحالة. وتستخدم إعادة التشغيل الخطة المُنقَّحة من الأثر، فيصبح أي سرّ
  مضمَّن في معامل خطة عنصرًا نائبًا. والنماذج الوهمية لا تستدعي الخدمات الأصلية أبدًا.
- **لا تزامن.** تُنفَّذ الخطوات تسلسليًا في عملية واحدة. لا يوجد تجمّع عمال، ولا
  إجازة موزَّعة، ولا مُجدوِل تشغيلات متعددة. وSQLite مخزن كاتب واحد.
- **محوّل OpenAI المتوافق غير مُختبَر حيًّا.** يُختبَر بناء الطلب وتحليل الاستجابة
  فقط، بنقل محقون. ولا يُستخدم مفتاح API ولا نقطة نهاية مدفوعة في أي مكان في
  المجموعة.
- **مجموعة التقييم صغيرة وحتمية.** pass@k يساوي pass@1 لهذه السيناريوهات بحكم
  البناء؛ فهي تقيس سلوك وقت التشغيل/الحواجز، لا جودة النموذج. وأحد عشر سيناريو
  مجموعة دخان، لا شهادة red-team.
- **دعم المخططات مجموعة فرعية.** تُفرَض `type` و`properties` و`required` و
  `additionalProperties` و`items` و`enum` و`const` وحدود الأعداد/الأطوال و`pattern`
  و`uniqueItems` و`anyOf`. ويُتجاهل `$ref` و`format` و`dependentSchemas`.
- **أدوات الكتابة مسموحة افتراضيًا.** تُصنَّف الآثار الجانبية قراءة/كتابة/خطيرة،
  لكن الأدوات الخطرة فقط هي التي تفشل مغلقة. امنع أدوات الكتابة صراحةً بـ `--deny`
  (أو قائمة سماح) عندما يكون ذلك متساهلًا أكثر من اللازم.
- **لا مصادقة ولا تعدد مستأجرين ولا واجهة ولا محاسبة تكلفة.** تغطّي الميزانيات
  الخطوات والزمن الجداري واستدعاءات الأدوات فقط؛ وميزانيات الرموز/التكلفة غير
  مُنفَّذة.

## خطة العمل (غير مُنفَّذة)

- تنفيذ الخطوات بالتوازي مع تجمّع عمال محدود.
- آثار موقَّعة أو مسلسلة بالتجزئة لإثبات عدم العبث.
- خلفية Postgres/مخزن كائنات مع تنفيذ متعدد العمال قائم على الإجازة.
- كشف الحقن وPII بمساعِدات مصنِّفات بالإضافة إلى regex.
- اختبارات تكامل حيّة مع المزوّدين (اختيارية، وهمية في CI).
- ميزانيات الرموز/التكلفة، وحدود معدّل لكل أداة، وقواطع دارة.
- تشفير عند السكون لنقاط الفحص والآثار.
- إعادة تشغيل حتمية للتشغيلات الملغاة والمستنفدة للزمن.
- تسليم متعدد الوكلاء وتأليف خطط فرعية.
- واجهة ويب لتصفّح الآثار والفروق.

## الترخيص

MIT. راجع [LICENSE](LICENSE).

[النسخة الإنجليزية](README.md)

</div>
