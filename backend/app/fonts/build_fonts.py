"""从 Noto Sans SC 可变字体生成 PDF 导出用的两个子集字体(常规、粗体)。平时不用跑,字体已经提交在本目录。

    <travel-agent 解释器> -m app.fonts.build_fonts <NotoSansSC 可变字体 .ttf> (在 backend/ 下运行)

字体来源和许可见同目录 README.md。需要 fonttools(已记在 environment.yml)。
"""

import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

OUT = Path(__file__).resolve().parent
FAMILY = "Voyage Sans SC"  # OFL:原字体声明了保留字体名,改过的版本(子集)不能沿用原名,所以改名


def charset() -> set[int]:
    """GB2312 的全部字符(6763 个常用汉字、全角标点)+ 常用的西文、标点、符号。
    不含 GB2312 以外的生僻字:生成 PDF 时遇到这类字会换成「?」(见 pdf_export.py),不会出现方块字。
    想覆盖更多字,把下面的 gb2312 改成 gbk 重新生成即可,代价是每个字体文件从约 2MB 变成约 7.5MB。"""
    chars: set[int] = set(range(0x20, 0x7F))
    for hi in range(0xA1, 0xF8):
        for lo in range(0xA1, 0xFF):
            try:
                chars.add(ord(bytes([hi, lo]).decode("gb2312")))
            except UnicodeDecodeError:
                pass
    for lo, hi in [(0xA0, 0xFF), (0x2000, 0x206F), (0x2100, 0x214F), (0x2190, 0x21FF), (0x25A0, 0x25FF),
                   (0x3000, 0x303F), (0xFF00, 0xFFEF)]:
        chars.update(range(lo, hi + 1))
    return chars


def build(source: Path, weight: int, style: str) -> Path:
    opts = subset.Options()
    opts.layout_features = ["kern"]
    opts.hinting = False
    opts.notdef_outline = True
    opts.name_IDs = ["*"]
    font = TTFont(source)
    sub = subset.Subsetter(opts)
    sub.populate(unicodes=charset())
    sub.subset(font)
    font = instancer.instantiateVariableFont(font, {"wght": weight})
    name = font["name"]
    full = f"{FAMILY} {style}"
    for rec in list(name.names):
        if rec.nameID in (1, 16):
            rec.string = FAMILY
        elif rec.nameID in (2, 17):
            rec.string = style
        elif rec.nameID == 4:
            rec.string = full
        elif rec.nameID == 6:
            rec.string = full.replace(" ", "-")
        elif rec.nameID == 3:
            rec.string = f"{full.replace(' ', '-')};subset"
        elif rec.nameID in (21, 22, 25):
            name.names.remove(rec)
    path = OUT / f"VoyageSansSC-{style}.ttf"
    font.save(path)
    return path


if __name__ == "__main__":
    src = Path(sys.argv[1])
    for weight, style in [(400, "Regular"), (700, "Bold")]:
        p = build(src, weight, style)
        print(p, p.stat().st_size)
