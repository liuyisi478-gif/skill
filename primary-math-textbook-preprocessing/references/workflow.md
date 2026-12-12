# 本地处理与中断续接

依赖 Python 3.11+、pypdf 和 Poppler 的 pdftoppm。pypdf 用于读页和提取文字层。pdftoppm 用于本地页面渲染。另需 Codex 的本地图片查看能力。若桌面自带 Python 与 Poppler，优先使用现有工具；Windows 可从 `Get-Command node` 的路径向上定位同一 Codex 运行时的 `dependencies/python/python.exe`，应先检查路径和模块。普通环境可用 `python -m pip install pypdf` 补齐 Python 依赖。Poppler 由系统包管理器安装或使用单位认可的发行包，pdftoppm 加入 PATH 或在 prepare 中使用 `--renderer` 指定。整个转换可在本地完成。

将示例中的 python 换成实际解释器，脚本用本技能目录下的 `scripts/textbook.py`。以不同缓存目录区分教材源文件。对同一个 cache 依次执行写操作，避免两个进程同时提交状态。

~~~sh
python -B scripts/textbook.py --job work/book init "/path/to/book.pdf"
python -B scripts/textbook.py --job work/book prepare 1-3
python -B scripts/textbook.py --job work/book prepare 3 --dpi 300
python -B scripts/textbook.py --job work/book status 1-3
~~~

Prepare 会渲染页面（默认 170 DPI），保存 `p0001/source-170.png`、`p0001/text.txt` 和状态。文字层即使有输出也要看图判定是否可靠。复杂内容可通过较高 DPI 或从图上按实际位置裁切，原图保留用于归属核对。遇到缺页、加密、乱码、缺失渲染器或视觉不可用，保留进度和异常，按可见程度处理。

为每页写入 `pNNNN/transcription.md`，UTF-8。每个区块以独立行 `@@ block-id` 开头，ID 用小写英文字母开头，后接字母、数字或连字符。同页 ID 唯一。区块中用真实 Markdown 转录教材文字并注明图像信息，与成品结构兼容。必要时单独划分同一题的正文、图、表或跨页续文。脚本只机械插入区块，不做 OCR 或 AI 识别。

~~~sh
python -B scripts/textbook.py --job work/book checkpoint 1 --printed 8
python -B scripts/textbook.py --job work/book checkpoint 1 --printed 8 --reviewed --issue "例1右下图的第二个分数分母无法辨识"
~~~

页码不明时可填“未核实”。不加 `--reviewed` 表示待核验。核验后修改页面需重新检查并提交，旧核验指纹会失效。每次 checkpoint 的异常列表应完整传入。脚本通过 SHA-256 核对输入变化。被更换的 PDF 应建立新缓存。

第二阶段创建独立组稿计划（例如 `work/book/unit-1-plan.md`），含完整标题、索引、AI 标注和异常标题。每个核验区块在需要的位置放一个独立占位，如 `{{p1.example-1}}`。组稿占位符中的物理页序用 1 开始的数字，不补零。成品基本信息、索引、教材来源和异常记录仅显示教材印刷页码。异常标题下放独立一行 `{{issues}}`，可另写文件级异常。人教版例号按各教学标题的原标记；其他版本用实际主题。逐条核对计划是否保留重复例号、图和练习小问的归属。

~~~sh
python -B scripts/textbook.py --job work/book assemble 1-15 work/book/unit-1-plan.md "outputs/小学数学_人教版_六年级上册_第一单元_确定位置.md" --check-only
python -B scripts/textbook.py --job work/book assemble 1-15 work/book/unit-1-plan.md "outputs/小学数学_人教版_六年级上册_第一单元_确定位置.md"
~~~

assemble 检查核验状态、区块覆盖和唯一性、标题、命名和异常章节，拒绝覆盖既有成品。执行 `--check-only` 后可先核对计划，再发布单元。重新启动工作时读取 `status`、实际计划、源页问题和局部裁切。保留支持续接和核验所需的缓存，可清理确认无需保留的重复渲染。语义完整性由比对实际页面确认。