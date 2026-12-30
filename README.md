# CypCut Diaa

أداة بتخلي Claude يجهز رسومات القطع بالليزر ويفتحها في CypCut: رسم، Lead، Micro Joint، تعويض، نقط تبريد، ورص على اللوح.

An MCP server that lets Claude draw, nest and prepare DXF files for laser cutting, then open them in CypCut.

> أداة غير رسمية، مش من Friendess ولا معتمدة منها. مفيهاش أي أمر لـ Start أو Frame أو Laser.
> راجع الرسمة في CypCut قبل القطع دايمًا.
>
> Unofficial, not made or endorsed by Friendess. It has no machine commands. Always check the drawing before cutting.

## التركيب / Install

محتاج Windows وClaude Desktop وCypCut، ونت في أول تشغيل. اتجربت على CypCut 6.3.731.

1. [نزّل cypcut.diaa.mcpb / Download](https://github.com/diaamohamedd/cypcut-diaa/raw/main/cypcut.diaa.mcpb) ودوس عليه مرتين، وبعدها Install.
2. اختار الفولدر اللي فيه ملفات DXF بتاعتك.
3. افتح CypCut عادي (مش Run as administrator).
4. افتح رسمتك في CypCut من نفس الفولدر، واكتب لـ Claude:

```
إعدادات 1
```

هياخد الرسمة المفتوحة، ويجهز منها 8 قطع، ويفتح النتيجة في CypCut.

Open your drawing in CypCut from that folder and type `إعدادات 1` or `settings 1`.

الملفات الجديدة بتتحفظ في فولدر `output` جوه نفس الفولدر، والأصلي مابيتغيرش.

## إعدادات 1 / Settings 1

| | |
|---|---|
| Quantity | 8 |
| Lead in | Line, 6 mm, 90° |
| Lead out | None |
| Micro joint | 2 × 3 mm, outer contour, opposite |
| Compensation | 0.25 mm, inner shrinks, outer expands |
| Cooling points | every 100 mm of cut |
| Sheet | 1500 × 3000 mm, from bottom right |
| Sort | Bottom to top |

الأرقام دي بداية، مش مناسبة لكل خامة وتخانة. تقدر تقول `إعدادات 1 بس 20 قطعة` أو `إعدادات 1 بس التعويض 0.1`، أو `احفظ دي باسم إعدادات 2`.

## حدود الأداة / Limits

- الرص بيحسب كل قطعة كمستطيل (nesting uses bounding rectangles).
- إعدادات القطع (سرعة، قدرة، غاز) والـ Ref بيتحددوا في CypCut نفسه.
- كل تعديل بيتفتح كملف جديد، والتعديل اليدوي لازم يتحفظ عشان Claude يشوفه.

## Development

```
uv run --with pytest pytest
npx @anthropic-ai/mcpb pack . cypcut.diaa.mcpb
```

`src/server.py` holds the tools, `src/cypdxf.py` the geometry, nesting and process data, and
`src/cypcut_link.py` the only message sent to CypCut: "open this file".
