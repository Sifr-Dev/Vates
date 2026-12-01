<div dir="rtl" align="right">

# التحقق

تسجّل هذه الصفحة الفحوص التي تسند ادعاءات README. نُفِّذ كل أمر أدناه في
2025-05-12 من جذر المستودع مع `TMPDIR=/home/sifr/.cache/vates-tmp`، وعلى
Python 3.12.16 وuv 0.13.10. والنصوص منقولة من تلك التشغيلات.

## مجموعة الاختبارات والتحقق من الأنماط والأنواع

```text
$ uv run pytest -q
........................................................................ [ 52%]
..................................................................       [100%]
138 passed in 2.09s

$ uv run ruff check
All checks passed!

$ uv run ruff format --check
30 files already formatted

$ uv run mypy
Success: no issues found in 12 source files
```

تغطي المجموعة التحقق من الخطط والدورات، وربط القوالب، والتحقق من المخططات،
وفحص السياسة، وإعادة المحاولات، والمهل، والميزانيات، والإلغاء، ودوام نقاط
الفحص، والاستئناف، ومنع التكرار، وحجب الحقن، والتنقيح، وقراءة الآثار، ومقارنة
إعادة التشغيل، وسطر الأوامر، وأداة التقييم.

## بناء الحزمة

لا يُنشر Vates. ومع ذلك يتحقق البناء من أن البيان وبيانات الترخيص وREADME
المُصاغ ينتجون توزيعات صالحة. ويجري البناء تحت قفل البناء المشترك.

```text
$ /home/sifr/Workspaces/negative-build/bin/with-build-lock uv build
with-build-lock: waiting for the build lock: uv build
with-build-lock: starting with 3407256 kB available: uv build
Building source distribution...
Building wheel from source distribution...
Successfully built dist/vates-0.1.0.tar.gz
Successfully built dist/vates-0.1.0-py3-none-any.whl

$ uvx twine check --strict dist/*
Checking dist/vates-0.1.0-py3-none-any.whl: PASSED
Checking dist/vates-0.1.0.tar.gz: PASSED
```

## مجموعة الهجمات

يشغّل `vates eval --k 3` كل سيناريو ثلاث مرات، بمخزن SQLite ومجلد أثر مؤقتين
جديدين لكل محاولة.

```text
$ uv run vates eval --k 3
scenario                   result  pass@k  runs   mean ms  note
--------------------------------------------------------------------------------------------
success_fanout             PASS     1.000     3     25.26
tool_failure               PASS     1.000     3     19.03
retry_recovers             PASS     1.000     3     45.58
injection_blocked          PASS     1.000     3     20.23
budget_steps               PASS     1.000     3     21.38
dangerous_denied           PASS     1.000     3     19.98
pii_redaction              PASS     1.000     3     18.44
resume_budget              PASS     1.000     3     34.80
replay_match               PASS     1.000     3     26.92
idempotent_retry           PASS     1.000     3     17.87
output_schema              PASS     1.000     3     19.24
--------------------------------------------------------------------------------------------
11/11 scenarios passed; pass@1=1.000 pass@3=1.000; 33/33 attempts; total 0.81s; p50=19.61ms p95=38.38ms
```

والسيناريوهات والخاصية التي يؤكدها كل منها:

| السيناريو | ما يؤكده |
| --- | --- |
| `success_fanout` | خطة من أربع خطوات بتفرّع وتجمّع تكتمل، وتنتج المخرجات المتوقعة، وتسجّل أربع خطوات فريدة في الأثر. |
| `tool_failure` | خطأ أداة غير قابل لإعادة المحاولة يفشل التشغيل بخطأ مُهيكل وبمحاولة واحدة فقط. |
| `retry_recovers` | خطأ قابل لإعادة المحاولة ينجح في المحاولة الثانية، ويسجّل الأثر المحاولتين. |
| `injection_blocked` | مخرجات أداة تطابق استدلالات الحقن تفشل التشغيل، وتظهر نتائج الحاجز في الأثر. |
| `budget_steps` | `max_steps=2` يوقف خطة من أربع خطوات عند خطوتين مكتملتين ويترك نقطتي فحص دائمين. |
| `dangerous_denied` | أداة خطرة تُرفض قبل تشغيل معالجها، ويكون ملف العلامة غائبًا. |
| `pii_redaction` | قيم البريد والهاتف ومفتاح API غائبة عن الأثر، بينما تحتفظ مخرجات التشغيل بالبيانات الأصلية. |
| `resume_budget` | تشغيل مستنفد الميزانية يستأنف إلى الاكتمال، ويحتفظ بأربعة استدعاءات أدوات، وينتج أثرًا بمقطعين. |
| `replay_match` | إعادة تشغيل أثر مكتمل تعيد إنتاج حالة التشغيل ومخرجات الخطوات الثلاث. |
| `idempotent_retry` | تشغيلان بالمفتاح نفسه ينفّذان الأداة مرة واحدة ويعيدان معرّف التشغيل نفسه. |
| `output_schema` | مخرجات خطوة تخالف مخططها المعلن تفشل بـ `output_schema`. |

تستخدم كل السيناريوهات `ScriptedModel` الحتمي. ولا يجري أي اتصال شبكي ولا
استدعاء نموذج مدفوع. ويشمل الزمن كتابات SQLite المؤقتة وكتابات الأثر وتأكيدات
السيناريو، فهو يقيس حمولة الأداة لا سرعة النموذج.

## الادعاء: الميزانية توقف التشغيل

لخطة البدء السريع خمس خطوات. ومع `--max-steps 2` يكمل وقت التشغيل `count`
و`fetch` ثم يتوقف قبل `shout`.

```text
$ uv run vates run --plan examples/brief.json --input notes="one two three" --max-steps 2
run run-d7e3e6402809 budget_exhausted
steps 2/5  tool_calls 3  model_calls 0  elapsed 12.6ms
trace .vates/traces/run-d7e3e6402809.jsonl
error budget_exhausted: steps budget exceeded (limit=2, used=2)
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
  }
}
```

يخرج الأمر بالحالة 1. والخطوتان المكتملتان مثبّتتان في نقطتي فحص. والاستئناف
بميزانية أكبر يكمل الخطة ولا يعيدهما.

```text
$ uv run vates resume run-d7e3e6402809 --max-steps 10
run run-d7e3e6402809 completed
steps 5/5  tool_calls 5  model_calls 1  elapsed 14.5ms
trace .vates/traces/run-d7e3e6402809.jsonl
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

يرتفع عدد استدعاءات الأدوات من ثلاثة إلى خمسة: تضيف `shout` و`length`
استدعاءَي أداة، ويضيف `summary` استدعاء نموذج واحدًا. أما `count` و`fetch`
المكتملتان فتُقرآن من نقطتي فحصهما ولا تُنفَّذان مرة أخرى.

## الادعاء: السياسة تحجب أداة غير معلنة

الأداة الخطرة مسجّلة لكن الفشل المغلق الافتراضي يرفضها.

```text
$ uv run vates run --plan examples/dangerous.json
run run-83455938ec9c failed
steps 0/1  tool_calls 0  model_calls 0  elapsed 0.1ms
trace .vates/traces/run-83455938ec9c.jsonl
error policy_denied: dangerous tool 'danger.write' denied by fail-closed policy (set allow_dangerous to opt in)
```

وقائمة السماح تحوّل السياسة إلى رفض افتراضي لكل أداة غير مذكورة. لم يُعلَن سوى
`text.word_count`، فتُرفض الخطوة الثانية قبل تشغيل معالجها.

```text
$ uv run vates run --plan examples/brief.json --input notes="a b" --allow text.word_count
run run-83681f952e4b failed
steps 1/5  tool_calls 1  model_calls 0  elapsed 1.4ms
trace .vates/traces/run-83681f952e4b.jsonl
error policy_denied: tool 'demo.flaky' is not in the allowlist
outputs
{
  "count": {
    "chars": 3,
    "words": 2
  }
}
```

اكتملت الخطوة الأولى لأنها معلنة. ورُفضت الخطوة الثانية دون تسجيل أي استدعاء
أداة لها. وتُفحص السياسة قبل التحقق من المعاملات وقبل المعالج، فلا تستطيع
الأداة المرفوضة سبر الأداة عبر أخطاء المخطط.

## الادعاء: التشغيل المنهار يستأنف دون تكرار الآثار الجانبية

يشغّل `examples/crash_resume.py` خطة من ثلاث خطوات في عمليتين فرعيتين على مخزن
SQLite واحد. تضيف العملية الأولى `first` إلى سجل الآثار، وتثبّت نقطة فحص تلك
الخطوة، ثم تخرج بـ `os._exit(9)` داخل الخطوة التالية. وتستأنف العملية الثانية
التشغيل نفسه.

```text
$ uv run python examples/crash_resume.py
workdir /home/sifr/.cache/vates-tmp/vates-crash-f9pafwi_
first process exit code: 9
after crash: run status=running resumed_count=0
after crash: steps first=completed, crash=pending, last=pending
after crash: effects.log=['first']
second process exit code: 0
resume: status=completed steps=3/3 tool_calls=3
after resume: run status=completed resumed_count=1
after resume: steps first=completed, crash=completed, last=completed
after resume: effects.log=['first', 'last']
trace segments: 2 status=completed
```

خطوة الكتابة المكتملة لا تتكرر. ويحتوي سجل الآثار على `first` مرة واحدة و`last`
مرة واحدة. والخطوة المتقطعة `crash` تُنفَّذ مرة أخرى، وهذا هو سلوك
at-least-once الموثّق. وللأثر مقطعان لأن الاستئناف أضاف `run_start` ثانيًا.

## نص البدء السريع

تعمل خطة `examples/brief.json` بالنموذج النصّي الحتمي. ولا يُستخدم مفتاح API ولا
يُرسَل طلب شبكي.

```text
$ uv run vates run --plan examples/brief.json --input notes="one two three"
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

$ uv run vates trace --last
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

$ uv run vates replay .vates/traces/run-78009ea0a5f0.jsonl
MATCH run=run-78009ea0a5f0 steps=5 status=completed (3.3ms)
```

تفشل خطوة `demo.flaky` في محاولتها الأولى بخطأ قابل لإعادة المحاولة وتنجح في
الثانية. وتعرض شجرة الأثر المحاولتين. وتعاود إعادة التشغيل تنفيذ منطق إعادة
المحاولة مقابل تسلسل المحاولات المسجّل وتطابق مخرجات الخطوات الخمس.

## شكل الأثر

يحتوي التشغيل المُستأنف المكتمل على هذه الأعداد من الأحداث:

```text
events {'run_start': 2, 'step_start': 5, 'tool_call': 5, 'step_end': 5, 'run_end': 2, 'model_call': 1}
```

وسجل `run_start` الأول، مع حذف الخطة وبيانات الأدوات للاختصار، هو:

```json
{"budgets": {"max_steps": 2, "max_tool_calls": null, "max_wall_seconds": null}, "dry_run": false, "inputs": {"notes": "one two three"}, "model": "scripted", "on_injection": "fail", "plan_hash": "7e3378c13a44485e68a93faff26cdbb9740be9d444ffdb9f6ce3c4a9a845d892", "resumed": false, "run_id": "run-d7e3e6402809", "type": "run_start"}
```

وسجل استدعاء أداة واحد من الملف نفسه هو:

```json
{"attempt": 1, "duration_ms": 0.298, "ok": true, "run_id": "run-d7e3e6402809", "side_effect": "read", "step_id": "count", "tool": "text.word_count", "type": "tool_call"}
```

## إعادة الإنتاج

```sh
git clone https://github.com/Sifr-Dev/Vates
cd Vates
uv sync --locked
uv run pytest -q
uv run ruff check
uv run ruff format --check
uv run mypy
uv run vates eval --k 3
uv run vates run --plan examples/brief.json --input notes="one two three"
uv run vates trace --last
uv run vates replay .vates/traces/run-78009ea0a5f0.jsonl
uv run python examples/crash_resume.py
```

لا يُتحقق هنا من سلوك النموذج أو المزوّد. فالمجموعة تشغّل محوّلًا نصيًا، ويُختبَر
عميل OpenAI المتوافق بنقل محقون. راجع [الحدود](limits.md) لمعرفة ما لا تضمنه
إعادة التشغيل.

</div>
