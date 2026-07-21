## Context

WP00 已建立 `parser` 的内部模块边界、公共错误分类和零运行时外部依赖约束，但尚未提供任何 SQL 解析行为。后续 Catalog、planner/executor 和事务 change 需要一个稳定的语法表示；如果这些模块各自解释 SQL 文本，会造成语法规则、错误位置和语句结构不一致。

本 change 只负责从一条 SQL 字符串生成语法 AST。它不查询名称是否存在，不判断类型或约束是否合法，不规划或执行语句，也不触发文件、索引或事务副作用。AST 是后续层的输入协议，而不是已经解析完成的 Catalog 对象或可执行计划。运行时仍只使用 Python 标准库。

## Goals / Non-Goals

**Goals:**

- 将受支持 SQL 文本按“tokenizer → parser → AST”的单向流水线转换为结构化语法树。
- 使用手写 parser 支持 `CREATE TABLE`、`DROP TABLE`、`INSERT`、`SELECT`、`UPDATE`、`DELETE`、`BEGIN`、`COMMIT` 和 `ROLLBACK`。
- 让 AST 可以通过新增节点或可选子结构扩展，而无需让 parser 依赖 executor、Catalog、Storage、Index 或 transaction 模块。
- 为 token、AST 节点和解析错误保留源码位置，使非法字符、意外或缺失 token、未完成语句能够给出明确诊断。
- 以至少 20 个 parser 测试覆盖所有受支持语句、关键结构和代表性失败路径。

**Non-Goals:**

- 不执行 SQL，不生成查询计划或 `QueryResult`，也不把 parser 接入一条成功的 `Database.execute(sql)` 路径。
- 不读取或修改 Catalog，不解析名称绑定、数据类型合法性、列约束语义或对象是否存在。
- 不读写 Storage 或 Index，不定义数据库文件、记录或索引格式。
- 不开始、提交或回滚事务；`BEGIN`、`COMMIT` 和 `ROLLBACK` 仅产生 AST。
- 不提供 CLI 或多语句脚本处理。
- 不在本 change 支持 JOIN、`ALTER TABLE`、视图、触发器、外键、`ORDER BY`、`LIMIT`、`OFFSET`、`GROUP BY` 或聚合语法；AST 和 parser 只为这些后续扩展保留边界。

## Decisions

### 1. Tokenizer 与 parser 分层，并维持 parser 的纯内部边界

SQL 前端分为 tokenizer、parser 和 AST 三个职责明确的部分。Tokenizer 只读取字符串并产生 token；parser 只消费 token 并产生 AST；AST 只包含语法数据。三者均位于既有 `parser` 内部边界，不导入 `Database`、executor、Catalog、Storage、Index、transaction 或 CLI。

这种分层允许词法错误和语法错误分别测试，并让后续 executor 只消费 AST。另一方案是 parser 直接按字符扫描并同时构造执行对象；它会混合词法、语法和执行职责，也会违反 WP00 的依赖方向，因此不采用。

本 change 提供内部的单语句解析入口供测试和后续组合层调用，但不从包根导出 parser 类型，也不改变 `Database.execute(sql)` 当前对未实现执行能力的失败契约。

### 2. 使用带 source span 的确定性 token 流

每个 token 记录 token 类别、原始或解码后的值以及半开区间 source span。偏移从 0 起算，行和列从 1 起算；EOF 的位置是最后一个输入字符之后，从而能定位输入末尾缺失的语法元素。Tokenizer 识别关键字、标识符、字符串与数值字面量、运算符、标点和 EOF，并跳过不具语义的空白。

词法边界固定为：未引用标识符为 ASCII `[A-Za-z_][A-Za-z0-9_]*`；整数为 `[0-9]+`；小数为 `[0-9]+\.[0-9]+`；字符串使用单引号，两个连续单引号表示一个引号字符。关键字按不区分大小写匹配，并且只包括本 change 的语句、布尔、约束和四个类型关键字；标点为 `(`、`)`、`,`、`;`、`*`，运算符为 `+`、`-`、`=`、`!=`、`<>`、`<`、`<=`、`>`、`>=`。不支持引用标识符、注释、其他字面量形式或不完整数值；非法字符、畸形数值和未闭合字面量在 tokenizer 边界以 lexical 诊断失败，不产生可被误用的部分 token 流。数字扫描后若紧邻标识符字符、下划线或额外小数点，tokenizer 必须把整个 digit-started 序列判为畸形数值，不能把 `1e2`、`0x10`、`1_000` 或 `1.2.3` 拆成多个合法 token。

另一方案是只记录 token 文本并在报错时重新扫描源码计算位置；这会使多行输入和 EOF 错误的定位逻辑分散，因此不采用。Span 属于诊断元数据，不承担 Catalog 名称解析或存储位置语义。

### 3. 采用单 token 前瞻的手写递归下降 parser

Parser 使用明确的语句分派和递归下降规则，并对表达式优先级使用分层解析函数。单 token 前瞻足以区分本 change 的语句入口，控制流与语法规则可以直接对应，便于教学、测试和以后按语法点扩展。

表达式层在本 change 只覆盖标识符、整数/小数/字符串/布尔字面量、括号、一元 `+`/`-`、比较 `=`/`!=`/`<>`/`<`/`<=`/`>`/`>=` 与 `AND`/`OR` 组合；它不做类型推断、名称绑定或常量求值。一元运算高于比较，比较高于 `AND`，`AND` 高于 `OR`，括号覆盖该优先级。新增 `ORDER BY`、`GROUP BY`、聚合等后续语法时，应增加独立 clause 或 expression 节点，而不是在现有节点中保存未解析字符串。

解析入口接受恰好一条语句，可接受一个可选的末尾分号，并要求随后到达 EOF。这样会拒绝尾随垃圾和多语句输入，避免在未设计脚本级错误恢复前产生部分成功结果。

曾考虑 parser generator，但它会引入运行时依赖或生成步骤，并削弱小型教学项目对解析控制流的可读性；也考虑 Pratt parser 统一所有表达式扩展，但当前表达式层级有限，分层递归下降更直接。若未来表达式语法显著增长，可在保持 AST 契约的前提下单独替换表达式解析策略。

### 4. AST 使用语句、子句和表达式的显式不可变值节点

AST 以一个语句基类型和各语句专用节点表达结构：建表与删表、插入、查询、更新、删除，以及开始、提交、回滚事务。列定义、赋值、投影、表引用和表达式使用独立的组合节点；有序输入使用有序的不可变序列，缺省子句使用明确的可选值，而不是无结构字典或原始 SQL 片段。

节点携带覆盖自身语法范围的 source span，叶节点保留精确 token span。这既支持错误和测试定位，也让后续 planner 在需要时关联原始位置。AST 只表达用户写下的语法：例如类型名和约束是语法节点或标识符，不是 Catalog 类型或已验证约束；事务节点也不包含事务对象或状态。

采用显式节点而不是通用键值树，可以让后续消费者穷举已知语句并通过类型和结构发现变化。采用不可变值节点则避免 planner/executor 在消费期间改写 parser 输出。AST 仍是内部协议，不加入 WP00 定义的包根公共导出面。

### 5. 明确各语句的最小语法边界

本 change 的语句结构限定如下：

- `CREATE TABLE <identifier> (<column-definition> [, ...])` 表达表名和一个或多个列定义。列定义为 `<identifier> <type>` 后跟零个或多个 `PRIMARY KEY`、`NOT NULL` 或 `UNIQUE`，其中 `<type>` 只能是 `INT`、`FLOAT`、`TEXT` 或 `BOOL`；重复或冲突约束、名称存在性和类型/约束语义仍由后续 Catalog change 判断。
- `DROP TABLE <identifier>` 表达目标表名。
- `INSERT INTO <identifier> [(<identifier> [, ...])] VALUES (<expression> [, ...])` 表达目标表、可选列名列表和恰好一组值表达式；不执行行写入或约束检查。
- `SELECT (* | <expression> [, ...]) FROM <identifier> [WHERE <expression>]` 表达投影列表、单表来源和可选过滤表达式；不支持投影或表别名、JOIN、排序、分页、分组或聚合专用语法。
- `UPDATE <identifier> SET <identifier> = <expression> [, ...] [WHERE <expression>]` 表达目标表、一个或多个列赋值和可选过滤表达式。
- `DELETE FROM <identifier> [WHERE <expression>]` 表达目标表和可选过滤表达式。
- `BEGIN`、`COMMIT`、`ROLLBACK` 分别映射到独立事务语句节点，不接受或产生事务运行时状态。

这些边界为后续 delta specs 提供同一能力 `sql-parser-ast` 下的行为分组，并与 proposal 列出的语句集合一致。未列出的语法不会以“尽量解析”方式进入通用节点；它应作为不支持或意外 token 被明确拒绝，直到独立 change 扩展契约。

### 6. 解析失败使用一个带结构化诊断的 parser 错误模型

Tokenizer 和 parser 的预期失败共享内部结构化诊断模型。词法失败的类别为 `lexical`，parser 失败的类别为 `syntax`；诊断至少包含非空消息、出错 span、实际 token 或字符（若存在）以及 syntax 失败的期望信息。错误消息面向调用者描述当前位置发生了什么，不输出 parser 调用栈，测试断言类别、位置和关键期望信息而不依赖整段易变文案。

Parser 在单语句入口遇到第一个确定错误时停止；本 change 不做错误恢复或返回部分 AST。未来将 parser 接入 `Database` 的 change 必须遵守 WP00 的公共 `InputError` 映射与异常链契约；本 change 不实现该接入，也不启用 SQL 执行路径。

另一方案是直接抛出 `ValueError` 或只返回空值；它无法稳定区分用户输入错误，也不能满足源码定位要求，因此不采用。

### 7. 测试围绕语法契约与模块隔离组织

测试直接覆盖内部 tokenizer/parser 边界，不借助 executor、Catalog、Storage、Index、transaction 或 CLI。每个 spec Scenario 必须映射到至少一个直接自动化测试：成功用例断言 AST 节点类型、字段顺序、各相关子节点的精确 span、表达式结合关系和固定语法边界；失败用例断言 lexical/syntax 类别、actual token/character、精确位置、syntax expected 信息以及不返回部分 AST，并包含大小写、空白、转义字符串、可选或重复分号、EOF、非法字符、畸形数值、未闭合字面量及不支持的顶层或子句语法等边界。事务语句测试还必须直接验证解析不会产生文件或事务状态副作用。运行时依赖检查同时验证包元数据和 SQL 前端模块只使用标准库。

至少 20 个 parser 测试必须覆盖九类语句入口，其中事务语句分别验证；DDL/DML 同时覆盖代表性的有效结构和失败路径。测试不通过 mock 构造数据库行为，也不把“能解析”表述为“能执行”。这保持 proposal 中测试数量、能力范围和零副作用约束一致。

项目 README 与架构说明必须同步当前能力状态：内部 tokenizer/parser/AST 已由本 change 提供，但 `Database.execute(sql)`、Catalog、Storage、Index、事务执行和 CLI 仍不可用。文档测试必须防止再次把“内部解析可用”误写成“SQL parsing 完全不可用”，同时不得展示 SQL 已能通过公共数据库 API 执行。

## Risks / Trade-offs

- [最小语法在后续加入排序、分页、分组或聚合时可能需要扩展节点] → 使用独立 clause、表达式和语句节点以及不可变组合结构，新增可选节点而不保存未解析文本。
- [关键字与标识符边界会随语法增长变化] → 将关键字识别集中在 tokenizer，并用大小写与标识符回归测试固定当前行为；新增保留字由后续 change 显式评估兼容性。
- [手写 parser 容易出现优先级或错误位置偏差] → 将表达式优先级分层，所有 token 和节点携带 span，并用成功与失败测试覆盖每一层。
- [AST 被后续模块当作 Catalog 或执行模型使用] → 节点只保存语法值，禁止导入下游模块；名称解析、类型校验和计划生成保持在后续边界。
- [单错误、单语句策略不适合未来 CLI 脚本体验] → 当前 API 明确拒绝多语句且在首个错误停止；脚本解析和错误恢复在有对应需求时另行设计。
- [proposal 提及公共输入错误，而本 change 不接入成功执行路径] → 内部错误保留结构化诊断并设计为未来可映射到 `InputError`；本 change 不破坏 `Database.execute(sql)` 的既有不支持行为。

## Migration Plan

这是新增的内部 SQL 前端能力，没有既有 AST、数据库文件或用户数据需要迁移。交付时先建立 token/span 和错误协议，再建立 AST 节点与 parser 规则，最后补齐不少于 20 个隔离测试；全过程不连接执行或持久化模块。

若该能力需要回滚，移除 parser 新增行为及对应测试即可；由于本 change 不修改 Catalog、Storage、Index、事务状态或文件格式，不需要数据回滚。后续 change 若已开始消费 AST，则必须先回退对应消费方或通过新的 OpenSpec change 迁移内部 AST 契约。

## Open Questions

无。`ORDER BY`、`LIMIT`、`OFFSET`、`GROUP BY`、聚合、脚本级多语句与错误恢复均明确留给后续 change；Catalog 语义、执行计划和事务行为也不在本设计中决定。
