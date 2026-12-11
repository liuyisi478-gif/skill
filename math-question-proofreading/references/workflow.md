# 工作流与 JSON

## 文件与题目准备

本地脚本用 Python 3.10+、`pypdfium2`、`python-docx`、`Pillow`。当前 Codex 已有合用的 Python 时直接复用。需要安装时在获准的环境执行 `python -m pip install -r <Skill目录>/requirements.txt`。默认不联网。

```text
python -B -X utf8 <Skill>/scripts/extract.py prepare <正文提取目录> <正文文件>
python -B -X utf8 <Skill>/scripts/extract.py plan <正文提取目录>
python -B -X utf8 <Skill>/scripts/extract.py render <正文提取目录> F01 3 <工作目录>/p3.png
python -B -X utf8 <Skill>/scripts/questions.py suggest <正文提取目录> --set "甲卷" --section "一、选择题"
python -B -X utf8 <Skill>/scripts/questions.py crop <工作目录>/p3.png <工作目录>/figures/Q3.png 120 250 480 470
```

- 有文字层的 PDF 保留物理页、文字及坐标。原页能确认时另记印刷页。上下标、根号、分数、符号、阴影、角标、图例和刻度以原页为准。没有可靠文字层时按页渲染，用可用 OCR 或 Codex 图像识别人工补录，当前脚本不内置公式 OCR。
- Word 提取结构标题、段落、表格、已定义页眉页脚。OMML 公式、自动编号、图像、脚注及扩展内容从 Word 视图或可读的同版 PDF 补核。无可靠页码使用栏目、块号、行列；旧版 `.doc` 通过获准的 Word 视图或按单位规定另存副本。文本及 Markdown 保留行号，粘贴内容可原样保存为 UTF-8。无法访问或识别的文件与区域单列，遵守加密和访问权限。
- `suggest` 只从相对规整且已分离答案的正文识别候选题号，报告重复键与未归属区域。粗定位中的“提取行”指当前提取单元内的行。手动核对每个边界、跨页续段、共享材料、小问、选项、表格以及图像。未知布局、混排或单题无题号时直接据原页建立人工记录。
- 裁图参数为左、上、右、下像素边界，保存对应物理页及区域。只裁题目需要的图，避免画面含答案；需要同一图的多题可复用该局部。预处理采用 JSON，资料的读取权限仍由环境管理。

在工作目录建立 `body.json`。以下题目为示意。卷源、栏目和题号按可核实的标识填写；不同卷或单元同题号必须有不同组合，无印刷题号时使用自定义标识并明确说明。按原稿顺序登记。

```json
{
  "mode": "standard",
  "scope": "甲卷正文及随附配套答案解析",
  "sources": ["甲卷.pdf", "甲卷答案与解析.pdf"],
  "protected_files": ["D:/稿件/甲卷.pdf", "D:/稿件/甲卷答案与解析.pdf"],
  "materials": {"answer": true, "solution": true},
  "gaps": [],
  "shared": {"reading1": "（只保存共用题干，不含提示答案。）"},
  "questions": [
    {
      "set": "甲卷", "section": "一、计算", "number": "1",
      "location": "甲卷.pdf · PDF物理第3页 · 印刷第1页 · 一、计算 · 第1题",
      "kind": "计算", "stem": "求 3×5。", "recognition": "verified",
      "batch_size": 20
    }
  ]
}
```

可选 `options`、`parts` 为标签到原文的映射，`table` 为带行列的原文，`shared` 为本题对应共用材料键的数组，`figures` 为含 `path` 和 `location` 的数组。裁图路径相对 `body.json` 所在目录。正文知识段用 `kind: "知识点"`。有明确图表但未识别、公式仍有疑点时用 `recognition: "unclear"` 和 `note`。无法登记完整题目时在 `gaps` 记 `location`、`reason`。不要将原文件的答案或解析放入题包正文、选项、共用材料和裁图。

## 纯题包与封存

```text
python -B -X utf8 <Skill>/scripts/questions.py register <任务目录> <工作目录>/body.json
python -B -X utf8 <Skill>/scripts/questions.py status <任务目录>
python -B -X utf8 <Skill>/scripts/questions.py pack <任务目录> --ids Q00001 Q00002
python -B -X utf8 <Skill>/scripts/questions.py seal <任务目录> <工作目录>/独立结果.json
```

解题端只接收 pack 本批 JSON 和其中引用的 `<任务目录>/blind/figures` 下题图文件。盲包引用的路径相对 `blind` 目录。使用独立上下文时只传这一子集，结合 [独立验证规则](independent-solving-rules.md) 选择实际可用的方式。保留原题包中的 `id` 和 `input_sha256`。结果是一个对象数组，每项例如：

```text
{"id":"Q00001","input_sha256":"填写实际题包摘要","isolation":"staged",
 "stem_check":"题干成立，所求明确","graph":"none","outcome":"unique",
 "result":"15","basis":"3组各5，共15。"}
```

`graph` 为 `checked`、`none` 或 `unclear`。`outcome` 可为 `unique`、`multiple`、`no_solution`、`insufficient`、`ambiguous`、`open`、`knowledge`、`unclear`。不能独立求解时明确写入 `unclear` 及原因，报告保留未完成。深度模式除无法判定和单独知识段外另写 `verification`。标准模式难题、极值、分类及冲突也应保存必要的额外验证依据。封存后如原稿或识别发生变化，保留旧记录，用新任务目录重做受影响的题。

## 先核原答案，再审原解析

本批答卷独立记录完成后才读取已分离的原答案。答案核验完成并记录状态后再读取同批原解析。题答原文件混排时用干净上下文方法或记录 `exposed`。只提供正文时跳过后两步，报告记“未提供”。快速模式只核答案，不逐步审核原解析。

```text
python -B -X utf8 <Skill>/scripts/questions.py match <任务目录> <工作目录>/answers.json --role answer --ids Q00001
python -B -X utf8 <Skill>/scripts/questions.py match <任务目录> <工作目录>/solutions.json --role solution --ids Q00001
```

两份材料 JSON 均为对象数组，每项填写 `set`、`section`、`number`（与题目真实对应）、`location`、`text`，有小问时在 `text` 内保留标签和次序，配套图和跨页证据另注明位置。如来源实际不匹配，保留真实键和原位置，避免以独立答案反推对应关系。脚本同键单一候选仍须回原材料核对。并列候选、缺失和未归属单独处理。

批次答后将状态写入 `<任务目录>/review.json`，按题目内部 ID 索引。例如原答案已核：

```text
{"Q00001":{"answer":"checked","answer_sha256":"填写本题 match 的 match_sha256",
           "linkage":"pending","findings":[]}}
```

再匹配、审核原解析，填写 `solution:"checked"` 和 `solution_sha256`，关联结束再写 `linkage:"checked"`。只有确实核验原材料并确认对应时才能用 `checked`。材料缺失、难以识别、对应不确定或知识段不适用时分别用 `missing`、`unreadable`、`uncertain`、`not_applicable`，并在 `answer_note` 或 `solution_note` 说明。没有提供或快速跳过由程序记录，无需虚构配对。尚未做的环节保持 `pending`。配对材料改变后重核同题的答案、解析和关联。冲突中如需修订自己的结论，在工作记录中追加后验复核，保留封存原判断。

最后按 [报告规范](report-format.md) 写入 `findings`，并执行：

```text
python -B -X utf8 <Skill>/scripts/report.py <任务目录> <输出目录>/原稿文件名-题目校对报告.docx
```
