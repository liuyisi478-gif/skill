# 运行与工作目录

先调用当前环境的工作区依赖查询（如 Codex 桌面端的 workspace dependencies）。选择能运行 `style_check.py doctor` 的 Python 3.10+。此版提取 PDF 用 pypdfium2，生成和提取 DOCX 用 python-docx，图片用 Pillow。无可用依赖时，提示受影响的文件类型。可在已授权的环境安装依赖或使用受支持的本机渲染。脚本自身不下载依赖、不调用远程 OCR 或其他 API。模型视觉仅在文件与工作场景获准使用该能力时执行。

命令中的 `PY` 代表当前 Python，`SC` 代表 Skill 下 `scripts/style_check.py` 的绝对路径。Windows PowerShell 用 `& $py -B -X utf8 $sc ...`。JSON 由 Codex 写入 UTF-8，带 `"schema_version": 1`。用户直接提供自然语言和原始资料。

| 操作 | 命令参数 |
|---|---|
| 环境 | `doctor` |
| 原件盘点 | `inspect 文件1 文件2` |
| 按原件提取 | `extract 文件 --units 1 2 --output 路径.json` |
| 原页视觉回查 | `crop 文件 --unit 2 --output 局部.png`，可选 `--bbox 左 上 右 下` |
| 图书清单 | `--root 数据目录 books` |
| 建项目 | `--root 数据目录 init 图书ID "图书名称"` |
| 查看基准 | `--root 数据目录 show 图书ID [--revision 版本]` |
| 学习 | `--root 数据目录 learn 图书ID 文件1 文件2 --draft 学习.json --expect-revision 0` |
| 发起核对 | `--root 数据目录 start 图书ID 任务ID 正式稿 --day YYYY-MM-DD [--revision 版本] [--batch-size 15] [--plan 范围.json] [--checks C01 T04]` |
| 准备或续跑 | `--root 数据目录 prepare 图书ID 任务ID [--batch b-0001]` |
| 提取批次 | `--root 数据目录 extract-batch 图书ID 任务ID b-0001` |
| 批次检查点 | `--root 数据目录 check-batch 图书ID 任务ID b-0001 --draft 批次.json`；明确重做时加 `--replace` |
| 查看覆盖 | `--root 数据目录 status 图书ID 任务ID [--compact]` |
| 候选与批次指纹 | `--root 数据目录 candidates 图书ID 任务ID [--output 快照.json]` |
| 二次复核 | `--root 数据目录 review 图书ID 任务ID --draft 复核.json` |
| 生成或重生成报告 | `--root 数据目录 report 图书ID 任务ID [--output 输出目录]` |

`start` 采用当天用户本地日期。按页限定时先 `inspect` 取得 source_id，使用范围 JSON 的 `range: {source_id: [20, …, 40]}`。没有指定范围的来源采用全部可读单元。可再提供 `groups: [[[source_id, 20], …], …]` 按完整结构分批。多份稿件按输入次序，组内按原顺序覆盖所有选定单元。Word 结构块组沿用正文表格与段落顶层顺序，每 40 块一组，页码范围任务应先拿到可定位的原页 PDF。需要换稿时创建新的任务，旧任务仍供追踪。项目切换时指定另一图书 ID。

`books/<book_id>/project.json` 保存项目信息。`reference/00000001.json` 等不可变文件保存来源、证据、覆盖、规则和修订说明。任务用 `task.json` 固定来源和基准。`extraction/` 存客观提取，`batches/` 存语义结构、映射、差异候选及检查点，`verification.json` 存二次复核与覆盖快照。状态从已提交批次重算。同一批次相同提交幂等，异常退出后由 OS 释放写锁。JSON 损坏时用错误指出的原节点或路径定位，保留旧数据。提取检查点重做后需要重查该批，更新复核后才生成本次报告。

`prepare` 默认准备尚无检查点或其中仍有待处理项的批次，复用已有原文提取。工作单与预填页码的草稿保存在 `prepared/`。按工作单回查并填写草稿，已填写的草稿在续跑时保留。`--batch` 可多次指定以重看工作单。扫描稿、截图、提取失败页在工作单中有状态提示。遇到失败提取需重试时，先执行该批的 `extract-batch`，再重新 `prepare --batch`。工作单不会修改已提交的核对结果。

按 `prepare` 返回的下一步处理。显示 `check-batch` 时提交待核对批次，有待处理项目的已提交批次可回查后加 `--replace`。显示 `review` 时读取随附的复核草稿，保留批次指纹，填写逐条回查事实。显示 `report` 时可以生成 Word。显示 `done` 时返回与现有复核记录对应的报告路径，具体覆盖范围以报告为准。有确切阻塞需要部分交付时，用 `candidates` 取得当前批次指纹和候选，在复核草稿中填写具体的 `partial_reason`。

来源仅登记绝对路径与指纹。报告重导出使用现有 JSON，原始图片仅在需要嵌图时回源。原件改动或无权回读时采用文字定位，并在报告说明限制。公司稿件及工作数据留在授权目录；临时页面渲染或裁剪仅在授权位置保存。
