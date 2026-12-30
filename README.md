# CypCut Diaa

أداة بتخلي Claude يرسم ويجهز ويرص ملفات القطع بالليزر ويفتحها في CypCut، بالعربي أو الإنجليزي.

An MCP server that lets Claude draw, edit, nest and prepare laser-cutting files, then open them in CypCut.

> أداة غير رسمية، مش من Friendess ولا معتمدة منها. مفيهاش أي أمر لـ Start أو Frame أو Laser.
> راجع الرسمة وإعدادات الـ Layer في CypCut قبل القطع دايمًا.
>
> Unofficial, not made or endorsed by Friendess. It has no machine commands. Always check the drawing and the
> Layer parameters before cutting.

## التركيب / Install

محتاج Windows وClaude Desktop وCypCut، ونت في أول تشغيل. اتجربت على CypCut 6.3.731.

1. [نزّل cypcut.diaa.mcpb / Download](https://github.com/diaamohamedd/cypcut-diaa/raw/main/cypcut.diaa.mcpb) ودوس عليه مرتين، وبعدها Install.
2. اختار فولدر للرسومات. الملفات الجديدة بتتحفظ في `output` جواه.
3. افتح CypCut عادي (مش Run as administrator)، وافتح فيه أي رسمة DXF أو LXD من أي فولدر.
4. اكتب لـ Claude:

```
plan a
```

هياخد الرسمة المفتوحة، ويجهز منها 8 قطع، ويفتح النتيجة. الأصلي مابيتغيرش.
لو Claude مافهمش، اكتب `cypcut plan a`. If Claude does not recognise it, type `cypcut plan a`.

## plan a

| | |
|---|---|
| Quantity | 8 |
| Lead in | Line, 6 mm, 90° |
| Lead out | None |
| Micro joint | 2 × 3 mm, outer contour, opposite |
| Compensation | 0.25 mm, inner shrinks, outer expands |
| Cooling points | every 100 mm of cut |
| Ref | Bottom right |
| Sort | Bottom to top |
| Sheet | 1500 × 3000 mm |

كل رقم بيتغير بالكلام: `plan a بس lead 10 والتعويض 0.3 و20 قطعة`، أو `احفظ دي باسم plan b` (وبعد ما تقفل Claude وتفتحه تكفي كلمة `plan b`).
الأرقام دي بداية، مش مناسبة لكل خامة وتخانة.

## الأوامر / Commands

| CypCut | مثال |
|---|---|
| Lead, Lead Pos, Compensate, Outer, Inner | `lead 8 مم من الركن، والتعويض 0.2` |
| Ring Cut, Micro Joint, Seal, Gap, Over, Multi-turn, Cooling Point | `ring cut 5 مم على الإطار` |
| Clear, Reverse, Release, Fillet | `دوّر الأركان 5 مم` |
| Scale, Transform, Array, Bridge | `كررها 4×3 ومسافة 10` |
| Sort, Ref, Nest, Coedge, Layer number | `رتب من فوق لتحت والـ Ref فوق شمال` |
| Measure, Optimize | `طول القطع كام؟`، `امسح الخطوط المكررة` |
| Draw | مستطيل، دايرة، مجرى، قوس، خط، مضلع، نجمة، قطع ناقص، كتابة |

## حدود الأداة / Limits

- **Layer:** الملف الجديد بياخد إعدادات القطع الافتراضية (سرعة، قدرة، غاز). ظبطها قبل القطع، أو احفظ من CypCut رسمة بإعداداتك باسم `layers.lxd` في فولدر الرسومات، والأداة هتنسخها منها. New files use CypCut's default layer parameters unless `layers.lxd` is in the drawings folder.
- Flying Cutting وGroup مش موجودين (not available).
- الرص بيحسب كل قطعة كمستطيل (nesting uses bounding rectangles). الـ Coedge للمستطيلات بس.
- كل تعديل بيتفتح كملف جديد، والتعديل اليدوي لازم يتحفظ عشان Claude يشوفه.
- الكتابة العربي مش مدعومة (Arabic lettering is not joined).

## Development

```
uv run --with pytest pytest
npx @anthropic-ai/mcpb pack . cypcut.diaa.mcpb
```

`src/server.py` holds the tools, `src/cypdxf.py` geometry, nesting and cutting data, `src/cypops.py` the geometry
commands, `src/cyplxd.py` CypCut's LXD format, and `src/cypcut_link.py` the only message sent to CypCut: "open this file".
