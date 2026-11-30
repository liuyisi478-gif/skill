# 工具使用说明

Python 3.11+，依赖 PyMuPDF。配置和命令由 AI 按需操作，不要求用户填表。

```powershell
python -m pip install -r "<skill目录>\requirements.txt"
python "<skill目录>\scripts\toc_check.py" extract "rules.json"
python "<skill目录>\scripts\toc_check.py" check "rules.json"
python "<skill目录>\scripts\toc_check.py" compare "rules.json"
```

这是工具阶段，不是三个用户审批点。默认 AI 连续执行，完成中间的页面检查与补录；分步模式才暂停。compare 仅返回内部疑似差异，AI 回原页复核后在聊天报告。

## 数据与配置

复制 assets/rules.example.json 按本次版式修改。路径相对配置文件。work_dir 是内部工作目录，不再有 output_dir、Markdown 路径、定位链接或单独 review 文件。

每 PDF 一份 `<id>.json`：包含来源/本文件规则哈希、总页数、应处理页码、排除原因及 pages。每页有 status、size、printed_page、records、reviewed 和 evidence；记录含 raw、normalized、type、heading_label、number、parent、level、toc_page、printed_page、body_page、bbox、source、doubt。raw 是内容名称原文，heading_label 是其实际栏目标签，type 是记录种类，三者不混用。normalized 只供匹配，源文件不改写。

## 本次核对项目与完成检查

AI 在配置或内存配置的顶层写 requirements，独立记录用户本次要求，不从已提取到什么倒推应检查什么。例如：

```json
[
  {"relation":"目录-正文题名","types":["文章标题"],"checks":["text","number","order","page"]},
  {"relation":"目录-正文栏目","types":["栏目内容"],"checks":["text","label"]},
  {"relation":"正文-答案","types":["篇号"],"checks":["number","parent","order"]},
  {"file":"body","types":["文章标题"],"checks":["topic_pattern"]},
  {"file":"body","types":["栏目内容"],"checks":["label_distribution"]}
]
```

relation 值对应 relations 中的 id；file 值对应 files 中的 id。示例只展示清单语法，须同步配置实际核对关系和类型。多个 types 会逐类检查，避免已提取文章标题却没提取栏目内容仍算通过。文件内结构检查要与 structure_checks 的类型设置一致。

compare_books 返回 checklist。checked 表示已执行，可以存在 differences；not_checked 表示项目未启用或类型未纳入对应检查，not_extracted 表示目标类型未提取，unidentified 表示必需字段仍未知，partially_checked 表示存在尚未配对条目，needs_review 表示歧义/编排疑问待判断。没有 requirements 时 complete=false，不能证明需求覆盖。它不增加用户审批点，不写额外报告；AI 在最终聊天说明缺项并回查疑点，而不是把无差异当作全部通过。

## 逐页复核记录

页面检查后直接更新该文件的 pages[物理页码]：实际检查过才写 reviewed=true 和简短 evidence，不能按提取成功自动批量签认。普通文本页检查字体/坐标及同版式候选，疑难页看原图。图像存在不等于标题为图片；文本成功也不证明图片没有目标标题。没有标题写 records=[]。视觉补录扫描/失败页后，把 status 改为 reviewed；无法认清的文字保留“未知”和 doubt。

每条记录例（不是实际内容）：

```json
{"raw":"大数的的应用与计算","type":"知识点","number":"6","parent":"专题二 一亿有多大","level":1,"toc_page":"12","printed_page":"1","body_page":"不适用","bbox":[250,300,380,320],"source":"本文件PDF文字及原页复核","doubt":""}
```

records 整体替换时须保留本页全部目标。可调用模块 save_json()，它会重算 normalized 并保留 raw；refresh_records() 在内存中补唯一编号、层级、顺序、物理页码。原始片段/栏目标签可保存在 source 或扩展字段，不能为消除差异而改写题名。

check 每次直接检查当前 JSON、来源/本文件规则和页面覆盖，不再写通过标志和报告。compare 再次检查后比较，源PDF/提取规则变化会拒用旧数据。只改核对关系、范围或获准差异，不要求重提未变的 PDF。旧版 TOML/Markdown 工作数据不迁移，按新 JSON 示例重新提取；不删除用户历史结果。

## 规则与匹配

- pattern、font_pattern、字号上下限、比例坐标 region 联合识别，先命中的规则生效；exclude 排除栏目，不将例题名作为唯一模式。
- reading_order 支持 row/column，column_split 为分栏比例，拼接不跨指定栏界。merge_fragments 默认开启，按同基线、字体/字号和近距离重组分开的编号与标题；max_horizontal_gap_em 默认1.5，确认版式后可调整。先按区域、字号、字体缩小候选，避免反复处理整页普通文字。
- merge_wrapped 默认为关闭；确认跨行版式后开启，只有 number_pattern 提供篇号依据或 continuation_pattern 明确匹配续行时才自动重组。max_vertical_gap_em 默认0.8，max_wrap_indent_em 默认2.5，max_wrap_lines 默认3。下一个篇号不被吞掉，两个相近续行或无可靠依据时保留原块并标 layout_doubt，AI 再看原页。不要为减少疑问随意放宽距离。
- 每条提取记录保留 fragments（原文字、字体、字号、位置和 source_bbox）；raw 是按版面重组的内容，不能改字，规范化另存。可见字形位置用于判断邻接，字号不同的空白占位不会改变标题字形位置。页脚数字也先按基线与相邻位置组合，再解析印刷页码；相距过远的两个数字仍标多候选，不猜页码。
- toc_page_pattern 含命名组 title、page；printed_page_pattern 含 page，只读本文件页脚，多候选或缺失标未知。body_page_pattern 用 page 提取答案所指正文页，可选 title 组。不要用物理页直接推印刷页。
- number_pattern 含 number；number 与 raw 分开保存。不同编号的“综合练习”不会仅因同名误报重复。专题/题名/知识点可分条，用 type、parent、number 定位其类型、专题和篇次。
- label_pattern 可含命名组 label，在文本中识别实际栏目标签；分开的标签由本文件位置补录 heading_label，可加 heading_label_source、heading_label_bbox。文本无标签不等于页面无标签，转曲/图像/矢量标签需视觉补录，不能按多数或另一文件推断。无此栏目则标“不适用”，尚未看清则“未知”。目录图标须按目录自己的图例映射，保留图标位置和判断依据。
- checks 可选 text、number、page、missing、extra、duplicate、order、parent、type、label。label 检查 heading_label，内容名称相同也可检出分类标签不同。types 限制标题类型，left_page/right_page 指定比较哪类页码。
- number_range=[1,27] 必须附 scope_reason。范围外单独统计，不判漏稿；未知篇号留作待核验，不静默丢弃。不得自动取现存编号交集来隐藏缺篇。
- aliases、allowed_missing、allowed_extra、allowed_differences 仅用于用户明确允许的差异，仅作用于指定关系。规范化不代表标点/全半角变化获自动豁免；AI 要排除单纯文本块空白与版式差异。

匹配使用全局一对一分配，漏项不会直接造成后续错位。编号相同、类型相同且专题或页码支持时，可定位完全变更的题名；竞争候选接近标 ambiguous。无编号时仍可按文字、层级、页码和顺序匹配。重复编号要结合专题，不能强配。

## 文件内部的编排规律

compare_books 除 relations 外默认返回 within_file：专题出现规律、栏目标签分布与需核实的问题。单独调用 audit_structure(rows, settings) 也可在内存检查。不是增加用户审批阶段，仍沿用原三步流程。

保留每次专题标头为 type="专题"；文章标题 type="文章标题"，parent 是本文件已识别的所属专题，number 为原篇号。合法续页页眉可标 role="running_header"，需有本页依据。专题出现次数不先去重，程序将出现页与各篇位置对应，比较 first_entry_only/every_entry 等策略。单篇专题单列，不能拿总次数比较篇数不同的专题。混用或不规则位置是 needs_review，用户没有明确规则时不自动判错。

栏目内容推荐 type="栏目内容"（也兼容 type="知识点"）并另存 heading_label="知识点"、"方法技巧"、"跨学科拓展" 等原标签。within_file 汇总全部标签和所在篇/页；缺标签返回 label_unread，不假称已经检查。不同标签返回 label_variation，须结合目录图例或分类规则决定是否正常；不能默认少数类型都要改。已明确的单一标签要求可设置 expected_label。

每文件可选 structure_checks：topic_types、entry_types、label_types 指定相应记录类型；topic_policy 默认为 infer，也可按用户要求设置 first_entry_only 或 every_entry；expected_label 仅在用户明确要求统一时设置。默认记录类型不匹配实际数据时要配置对应类型，不能让空统计伪装成已检查。显示策略不一致的疑问与确认的跨文件文字错误分开输出。本文件结构检查规则变化不要求重新提取未变的 PDF，但新增标签若此前没识别，应补查相应原页。

## 按需查页、批量、续跑

```powershell
python "<skill目录>\scripts\toc_check.py" inspect "rules.json" --file body --page 11
python "<skill目录>\scripts\toc_check.py" render "rules.json" --file body --page 11
python "<skill目录>\scripts\toc_check.py" ocr "rules.json" --file body --page 11 --lang chi_sim+eng
python "<skill目录>\scripts\batch.py" extract "书1\rules.json" "书2\rules.json"
```

inspect 即时从原PDF取本页字体、字号、位置和文字；JSON 默认不缓存整书全文。render 只生成必要工作图。OCR 需要本地 Tesseract 语言包，仅对需要的页执行；无 OCR 可用现有视觉工具。

批量支持 extract/check/compare，每套独立 work。单页失败继续其余页，单文件/单套失败继续其他对象并返回失败状态。重跑复用已保存且来源/规则未变的页面，只重试失败页。--force --file body 从此 PDF 重提，跳过旧缓存读取，不解密缓存。处理中断而未保存的本文件页面可能须重新提取，不承诺未落盘进度可恢复；不要在同一 work 并发写入。

JSON 也可能受保护或中断影响；异常如实报告。可使用 extract_document(f)、check_document(book,f)、compare_books(config,books) 全程在内存工作，不依赖落盘。仍须独立来源、逐页覆盖、未知项保留、疑似差异回原页，不以改格式规避保护软件。

最终仅聊天列问题、建议和文件名/印刷页码/PDF物理页码，不附内部JSON，不要求用户点击文件。测试运行：`python -m unittest discover -s "<skill目录>\tests" -v`。扫描误识用模拟数据测试，不代表实际OCR准确率。

tests/fixtures/real_cases.json 是从实际核对问题提炼的脱敏固定样例：保留拆块/跨行结构、专题显示差异、栏目标签分布、题名变更、知识点差异与页码偏差；不包含用户书稿PDF、图像、源路径或正文，故事题名与专题标识已替换。test_enhancements.py 在每次测试时回放这些案例，并检查原片段不丢失、邻栏不误拼及未核对项不被误记为完成。合成测试和脱敏案例回放不代表所有未知版式都已验证。
