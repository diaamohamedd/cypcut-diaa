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
4. اكتب لـ Claude كلمة `cypcut` عشان يديك القايمة، أو انسخها من هنا.

## القايمة / The list

حط أي قيمة مكان `--`. السطر اللي يفضل `--` أو تمسحه مابيتغيرش. مفيش أرقام جاهزة، كل القيم منك.

Copy the list and replace `--` with any value. Lines left as `--`, or removed, change nothing.

```
CypCut
Lead in: --
Lead out: --
Lead Pos: --
Micro Joint: --
Gap / Over / Seal: --
Compensate: --
Cooling Point: --
Ring Cut: --
Fillet: --
Scale: --
Ref: --
Sort: --
Array: --
Quantity: --
Sheet: --
Layer: --
```

مثال (الأرقام للتوضيح بس / example values only):

```
CypCut
Lead in: 3 mm
Lead out: no
Micro Joint: 2 mm, 2
Compensate: 0.2
Ref: bottom right
Sort: bottom to top
Array: 4 x 2
```

الأداة بتشتغل على الرسمة المفتوحة في CypCut وتفتح النتيجة كملف جديد، والأصلي مابيتغيرش.

| السطر | تكتب إيه |
|---|---|
| Lead in / Lead out | الطول بالمم، أو `no`. ممكن تزود الزاوية والنوع: `3 mm, 90, line` أو `arc` |
| Lead Pos | `corner` أو `middle` |
| Micro Joint | الطول والعدد: `2 mm, 2`. على الإطار الخارجي إلا لو كتبت `inner` أو `all` |
| Gap / Over / Seal | `no` أو `gap 1` أو `over 1` أو `seal` |
| Compensate | القيمة بالمم. الفتحات تصغر والإطار يكبر، إلا لو كتبت `inner` أو `outer` |
| Cooling Point | نقطة كل كام مم |
| Ring Cut / Fillet | المقاس بالمم |
| Scale | `2` يعني الضعف |
| Ref | زي `bottom right` |
| Sort | زي `bottom to top` |
| Array | أعمدة × صفوف، وممكن المسافة: `4 x 2, 10 mm` |
| Quantity / Sheet | العدد، ومقاس اللوح: `1500 x 3000`. بدل Array |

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
