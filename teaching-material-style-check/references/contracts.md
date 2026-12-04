# JSON 数据契约

所有草稿是 UTF-8 JSON 对象，根键含 `"schema_version": 1`。CLI 使用等效运行校验，校验标识、关联、类型、枚举、适用范围、页范围、来源指纹、级别、审校结论和批次版本。图书、任务、元素等 ID 用小写字母、数字、短横线或下划线，单项目稳定使用，不把书名直接当 ID。源 ID 由绝对路径和 SHA-256 派生，先用 inspect 获取。程序产物保留在工作区，下面的草稿由 Codex 创建。

## 公共定位和元素

`loc = {"source_id":"实际ID","unit":1,"detail":"第2栏标题","printed_page":"2","bbox":[0.10,0.12,0.35,0.22]}`

unit 是 1 起的 PDF 物理页、图片单元或 Word 块组。Word 须加正文顶层 `block` 序号。印刷页未知时省略。同页不同栏或非首行必须具体说明。bbox 可选，以展示页左上角为原点，用占整页宽高比例的 [左、上、右、下]。文字原样保留。

`element = {"element_id":"ref-list-01","kind":"column_title","parent_id":null,"order":2,"raw":"原标题","scope":{"page_type":"普通课时","function":"例题精讲","level":2},"loc":定位,"method":"pdf_text_and_visual","confidence":"high"}`

kind 可用书稿实际结构。order 为实际阅读顺序；跨页同一父 ID，子元素可有祖先和相邻叶。scope 可用 `page_type, chapter_type, column_role, function, level, question_type, number_scope, visual_type, part, context`。匹配采用具体维度的精确值和范围包含关系。confidence 为 high、medium、low；方法可用 pdf_text、word_structure、image_visual 或经过两种方法的复核记录。非规范化的 raw 与观察 value 分开，固定格式允许 value 保留原标点。

## 学习草稿

`sample_intent` 为 standard_sample 或 user_rule_confirmation，`note` 是本次学习与修改原因。`elements` 是结构树新增或经确认的更新，`rules` 是增量规则，`coverage` 为逐原页的定位对象，另加 `state`（observed、partial、failed）和 `note`。缺席的页表示尚无观测记录。若仅修订已授权规则，无须重复附原文件，但证据仍应回查原样。`retire_sources` 是已明确停用的来源 ID 列表，用于处理同路径文件更新。避免将其他来源的旧定位带入新规则。

一条规则含以下字段。

- `check` 项目代码，`field` 同一检查项目内的属性名，`scope` 适用对象，`description` 供报告引用的标准说明。相同 check + field + scope 生成稳定规则 ID。命名格式和排版角色不要混用 field。
- `type` 固定 fixed、条件 conditional、可变 variable、未知 unknown。条件规则提供文字版 `condition`，并把条件编码为 scope。需要时记录 `dynamic`、`level`、`order`。
- `status` 为 confirmed、inferred、uncovered、conflicting。`strength` 为 high、medium、low、unknown。由样稿确立的 confirmed 还须填 `confirmation_basis` 并提供至少两条独立定位，且 strength 为 high。该最低门槛仍须结合真实样稿覆盖判断证据能否支持结论。
- `authority` 为 sample 或 user。用户确认另给 `authority_note`。每个 `evidence` 项为定位并附 `excerpt`、可附 `element_id`。程序按原始定位计算 observed，知道适用总数时填 `applicable_observations`。
- `exceptions` 为数组，每项有 `scope`、`reason`，可有 `value` 描述已准许的具体变化。仅按 scope 允许变化时 scope 须具体。请输入 [] 表示无已知例外。
- `op` 与 `expected` 见下表。样稿证据不足时可存 uncovered，并把未知 expected 设 null（equals）。文字视觉属性若使用准确字体名、字号或 RGB，设 `property_class:"exact"`。采用视觉相对描述时使用独立的视觉体例字段。
- `series` 可选，逐项 `{"book_id":"series-reference","revision":2,"checks":["C01"],"scope":{"page_type":"普通课时"}}`，并填 `series_authorization`。空数组表示按用户要求取消系列引用。系列只复用指定书的本书规则，避免传递引用扩张范围。

| op | expected | 正式稿观察 value |
|---|---|---|
| equals | 原文或可比较结构值 | 同类型的原文或结构值 |
| one_of | 明确可选的数组 | 本次实际值 |
| pattern | 正则完整匹配表达式 | 保留标点空格的字符串 |
| relative_order | 受约束的相对顺序数组 | 一组同类元素的阅读顺序数组 |
| required | 已明确必备项数组 | 一个完整范围内实际观察到的项数组 |
| unexpected | 标准样稿中观察到的项数组 | 一个完整范围内实际观察到的项数组 |
| unique | null | 已归并续排的实际项数组 |
| tolerance | 实测基准数值 | 单位一致的实际数值，同时给规则写 tolerance 和 calibration |
| number_step | 正整数步长 | [前一个编号, 当前编号]，位于相同序列 |
| number_start | 确定的整数起点 | 已验证重置点后首个编号 |

## 简式批次工作单

`prepare` 提供页码、原文、提取状态及可回查的栏目定位。栏目定位通过文字检索得到，回查时确认它确实是同类栏目，并检查是否还有名称不同、未被检索命中的对象。正文提到某个栏目名不算栏目。填入下列简式草稿交给 `check-batch --draft`，程序由此生成观察、定位和覆盖记录。

```json
{
  "schema_version": 1,
  "extraction_hash": "取自该批工作单",
  "context": "页型、篇章边界和续排情况",
  "pages": [
    {
      "source_id": "实际来源ID",
      "unit": 1,
      "printed_page": "2",
      "state": "reviewed",
      "method": "pdf_text_and_visual",
      "reading_order_checked": true,
      "visual_checked": true,
      "note": "回查标题区和正文，核对适用栏目及其读序",
      "accept": ["h-原页回查后采纳的定位ID"],
      "checked": ["C01"]
    }
  ]
}
```

- 每个计划页填一条。无法核对的页用 `pending` 或 `failed` 并注明原因。确实回查的空白页可用 `blank`。只有检查过真实原页图像才填 `visual_checked: true`。
- `accept` 中的 ID 只接受同页定位。工作单中的 `literal_match:false` 表示检索命中有字符宽度或间隔等差别，回查后填 `{"id":"h-…","actual":"实见标题"}`。可额外填写 `scope` 以准确限定适用对象。保留实见标点、大小写和字符宽度。
- 把名称改动、顺序或其他工作单无法自动定位的观察写入该页面的 `observations`。每项填 `check, field, scope, detail, actual, value, basis`。可按需添 `confidence, ambiguous, bbox, block, related, complete_scope` 等完整观察所用字段。省略 `confidence` 时使用 medium。确认差异需要两侧明确证据及高置信度，填写时依据实际回查。
- `checked` 只列本页已核对且有适用观察的项目。复杂覆盖可直接用 `checks` 填完整状态和理由。其余项目保留待处理，已回查且样稿无可用规则时记为未覆盖。回查确认无该类对象时，显式填 `not_applicable` 和原因。

## 完整批次草稿

`context` 说明对象分组、读序、范围是否完整、跨页续排和失败重试。`elements` 是本批对象及必要的锚点上下文，`observations` 为实际观察记录，`audit` 是独立的原件覆盖清点。为某页的结构成员编制观察时，先根据意图和位置匹配功能，然后呈报差异，例如将误写的栏目识别为同一功能类别。

每个 observation 含 `observation_id, element_id, check, field, value, actual, confidence, basis, ambiguous`。actual 用原文或具体可观察描述，basis 说明同类匹配理由。组内结构 C02/C03/C04/C05/C07/Q12 及 number_start 须先证实 `complete_scope:true`。跨页或相邻编号使用 `related` 数组定位前一编号，给 `adjacent_same_scope:true` 和 `continuity_basis`。重置时补 `reset_basis`。精确的字体名、字号、颜色字段需要 `property_basis:"document"` 或 verified_render_attributes，视觉可另建相对样式字段。比较 value 不能从猜测的精确数值填入。

每个选定原页都须有一条 audit，含 `loc, page_state, page_note, method, reading_order_checked, visual_checked, checks`。page_state 可为 reviewed、blank、pending、failed。checks 的键必须恰为本任务选中的检查代码。值为 `{"state":"checked","reason":"实际回页证据"}` 等。在无相应可判定观察时，checked 还须写 `manual_scopes:[{"scope":实际范围,"field":"属性名","evidence":"回查对象与事实"}]`，程序复核适用规则。若观察有待定位或条件未满足而通过补查解决，另写 resolved_observations，并列出补查对象。只有看过无可靠文字层页面的真实图像才可提交 reviewed 和 visual_checked。先补全遗漏，再提交检查点。

## 二次复核草稿

`prepare` 提供复核草稿，包含当前批次指纹、候选和待填记录。也可从 `candidates` 取得指纹并自行组织草稿。若存在确实无法完成的批次、页面或项目，写具体 `partial_reason`。`decisions` 一条对应一个候选，字段 `candidate_id, outcome, reason, sample_reopened, manuscript_reopened, checks_note`。视觉问题有成对的原页证据时，添 `crops: {"sample":定位,"manuscript":定位}`。记录真实裁剪框和对应差异，未验证时采用文字说明。报告按正式稿位置排序，并在覆盖章节说明限制。
