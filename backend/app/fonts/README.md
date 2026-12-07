# PDF 导出用的中文字体

导出 PDF 时把这里的字体嵌进文件,不依赖用户电脑上装了什么字体。

| 文件 | 说明 |
| --- | --- |
| `VoyageSansSC-Regular.ttf` | 常规(wght 400),约 2.3MB |
| `VoyageSansSC-Bold.ttf` | 粗体(wght 700),约 2.3MB |
| `build_fonts.py` | 生成上面两个文件的脚本 |

## 来源

[Noto Sans SC](https://fonts.google.com/noto/specimen/Noto+Sans+SC)(Google 与 Adobe 的思源黑体简体中文版)可变字体,版本 2.04。
上面两个文件是它按 wght 400 / 700 取出的实例,并裁成子集:GB2312 的全部字符(6763 个常用汉字和全角标点),
加上常用的西文、标点、符号。子集之外的生僻字,PDF 里会显示成「?」,不会出现方块字。
想覆盖更多字,把 `build_fonts.py` 里的 `gb2312` 改成 `gbk` 重新生成,每个文件会从约 2MB 变成约 7.5MB。

## 许可

SIL Open Font License, Version 1.1(<https://openfontlicense.org>),允许随软件一起分发、嵌入文档、修改。
原字体声明版权:`© 2014-2021 Adobe (http://www.adobe.com/), with Reserved Font Name 'Source'`。

按 OFL 的要求:

- 这两个文件是修改过的版本(子集),所以改了名字,叫「Voyage Sans SC」,没有沿用原字体的名字。
- 字体不单独出售。
- 字体文件里的版权和许可说明(name 表)原样保留。
- 许可全文见本目录的 [OFL.txt](OFL.txt),随字体一起分发。
