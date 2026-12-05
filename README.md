# 册子扫描拆分

这是一个 Python / Tkinter 桌面工具，用于拆分从中间装订的册子扫描件。每个扫描面从中线分成左右两页，按阅读顺序编号。奇数宽度时，中间多出的 1 列像素归右页。

## 系统依赖

需要 **Python 3.12 或更高版本**、该解释器的 **Tkinter（Tcl/Tk）** 和 **venv / pip**。推荐 Python 3.13。程序需要桌面图形会话，可用所选解释器运行 `python -m tkinter`（或 `python3 -m tkinter`）确认 Tk 能打开窗口。[Python Tkinter 文档](https://docs.python.org/3.13/library/tkinter.html)

| 系统 | 安装要求 | 「打开输出文件夹」用到的系统功能 |
| --- | --- | --- |
| Windows | 安装包含 Tcl/Tk 的 Python，确保终端可以运行 `python` | 通过 Python 的 `os.startfile` 调用系统文件管理器 |
| macOS | 使用包含 Tkinter 的 Python，例如 python.org 的安装包 | macOS 自带的 `open` 命令 |
| Linux | 安装与所选 Python 版本匹配的 Tkinter 和 venv。使用 X11 桌面或有 XWayland 的 Wayland 桌面 | `xdg-open`，由 `xdg-utils` 提供。仅此按钮需要该命令 |

图像编解码、PDF 读写和拖放依赖均通过 [requirements.txt](requirements.txt) 安装到虚拟环境。拆分与导出无需安装 FFmpeg、ImageMagick、Ghostscript、Poppler 或 `jbig2` 命令。

## 安装与运行

在项目目录中执行以下命令。

### Windows（PowerShell）

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

如需隐藏控制台，可用 `.\.venv\Scripts\pythonw.exe app.py` 启动。

### macOS / Linux

如果 Debian 或 Ubuntu 的系统 `python3` 已达到 3.12，可通过以下命令补齐模块。使用另行安装的 Python 时，请选用与该解释器匹配的 Tcl/Tk 和 venv。

```bash
sudo apt install python3-tk python3-venv
# 如需在 Linux 界面打开输出文件夹，且系统没有 xdg-open
sudo apt install xdg-utils
```

安装 Python 和 Tkinter 后，在 macOS 或 Linux 上创建虚拟环境并运行。

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python app.py
```

## 使用方法

1. 点击「添加文件」，或从资源管理器把扫描文件拖入左侧列表。每批文件按自然文件名顺序加入（例如 `scan2` 排在 `scan10` 前）。在列表中拖动行，或用「上移」「下移」，排成「第 1 张正面、第 1 张背面、第 2 张正面、第 2 张背面……」。多页文件按内部页序读取。
2. 确认扫描面横向放置。若扫描仪把背面倒着保存，勾选「背面扫描先旋转 180°」。正反面编号贯穿整份列表。
3. 设置保存位置、格式和压缩参数。合并为多页 PDF 或 TIFF 时，填写结果文件名，后缀会显示在输入框右侧。程序将文件直接保存到所选目录，遇到同名文件会先询问是否覆盖。逐页保存时，填写新文件夹名称。
4. 点击「开始拆分」。逐页保存的文件名为 `001`、`002`……。处理完成后可直接打开输出文件夹。

例如 4 个扫描面共 8 页：

| 扫描面 | 左页 | 右页 |
| --- | --- | --- |
| 第 1 张正面 | 8 | 1 |
| 第 1 张背面 | 2 | 7 |
| 第 2 张正面 | 6 | 3 |
| 第 2 张背面 | 4 | 5 |

## 格式与参数

| 格式 | 导出选项 |
| --- | --- |
| JPEG | 有损或无损（SOF3）。有损模式支持质量、色度抽样、直接存储 RGB、渐进式和重启标记间隔。无损模式支持预测器 1–7。两种模式均可优化 Huffman 表 |
| PNG | 无损压缩等级、压缩优化、原色彩模式、灰度、黑白阈值、索引调色板大小 |
| TIFF | 单页或多页，LZW、Deflate、PackBits、LZMA、JPEG、CCITT RLE / Group 3 / Group 4、不压缩，按压缩方式提供质量、阈值或水平差分预测；不压缩时可启用 BigTIFF |
| PDF | 单页或多页、输出页面 DPI，图像压缩选项见下表 |
| AVIF | 有损或无损、质量、色度抽样、编码速度、分块设置 |
| HEIF | 有损或无损、质量、色度抽样、x265 速度预设，导出为 `.heic` |
| JP2 | 有损或无损、压缩倍率或 dB、渐进顺序、分辨率层数、分块、颜色变换、PLT |
| JXL | 有损或无损、质量或 Butteraugli 距离、编码强度、解码速度档位、容器开关 |
| BMP | 自动保留灰阶和双色位深，也可指定 24 位 RGB、8 位灰度、8 位索引色或 1 位黑白，以不压缩方式保存 |

PDF 输入会按设定的 DPI 渲染为像素，默认为 600 DPI。输出 PDF 的尺寸按输入 DPI 计算，可在导出设置中覆盖。图片没有可用 DPI 时按 600 DPI 处理。

### 灰阶与双色扫描

「扫描色彩」默认使用「自动识别灰阶」。它保留原生灰度和黑白页，也会把各像素 RGB 三通道完全相同且无 ICC 配置的页转为单通道。可以选择保留原色彩模式，或将整批扫描统一为 8 位灰阶。后者会让 PDF 直接以灰度渲染。

- 灰阶页走单通道编码。BMP、PNG、TIFF 的保留或自动模式可保存完整 256 级灰度，也能保留 1 位黑白和有两个调色板条目的 1 位双色图。BMP 和 TIFF 的 1 位双色导出适用于不透明图片与相应的无损模式。
- 无损 JXL 可保存 1 位黑白。PDF 的 Deflate、LZW、RunLength、不压缩、CCITT 和 JBIG2 可嵌入 1 位黑白图像。JPEG、AVIF、HEIF 和本工具的 JP2 导出使用 8 位灰度表示黑白页。
- TIFF 的 LZW、Deflate、LZMA 和 PDF 的 Deflate、LZW 可按灰阶样本自动选择预测滤波，以减少文件大小。手动选项仍可使用。CCITT 和 JBIG2 会按阈值将 256 级灰阶转为 1 位黑白，原生 1 位黑白页会直接编码。

### PDF 图像压缩

| 编码 | 可调参数 |
| --- | --- |
| JPEG（有损） | 质量、色度抽样、直接存储 RGB、Huffman 表优化、渐进式、重启标记间隔 |
| JP2（有损 / 无损） | 渐进顺序、分辨率层数、分块、颜色变换、PLT。有损模式还可用压缩倍率或 dB 指定质量 |
| Deflate / LZW（无损） | 可选 TIFF 水平差分或 PNG 预测滤波。Deflate 另有 0–9 级压缩 |
| RunLength（无损）/ 不压缩 | 无额外参数 |
| CCITT Group 3 / Group 4、JBIG2 | 黑白阈值。JBIG2 对阈值转换后的黑白像素采用无损 MMR 编码 |

无损 JP2、Deflate、LZW、RunLength 和不压缩模式可保留 16 位灰度。传统的无损 JPEG（SOF3）可导出为独立的 `.jpg`，PDF 的 JPEG 图像流使用有损 DCT。PNG、TIFF、BMP 等文件容器在导入后解码，再以所选 PDF 图像编码嵌入。参见 [Adobe PDF Reference](https://opensource.adobe.com/dc-acrobat-sdk-docs/pdfstandards/pdfreference1.7old.pdf)。

「无损」指对送入编码器的像素使用无损压缩。选择灰度、黑白或索引色时会先转换像素。AVIF 与 HEIF 输入和输出走 8 位图像流程，高位深彩色 JXL 也会转换为 8 位。JPEG、PDF 和 BMP 的透明区域会铺白底。拆分结果保留编码器支持的 DPI 和颜色信息，原文件的文字层、EXIF 元数据和 HDR 信息可能无法带入结果。

编码参数参考 [Pillow 格式文档](https://pillow.readthedocs.io/en/stable/handbook/image-file-formats.html)、[pillow-heif 保存文档](https://pillow-heif.readthedocs.io/en/stable/saving-images.html)、[imagecodecs JPEG XL 接口](https://github.com/cgohlke/imagecodecs/blob/master/imagecodecs/_jpegxl.pyx) 和 [PyMuPDF 页面接口](https://pymupdf.readthedocs.io/en/latest/page.html)。
