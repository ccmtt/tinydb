## Why

tinydb 目前只有稳定的公共 API 和模块边界，尚不能把 SQL 文本转换为后续规划与执行层可消费的结构。现在需要先建立与执行、Catalog 和 Storage 解耦的 SQL 前端契约，为后续 DDL、DML 和事务能力提供可扩展且可诊断的 AST 输入。

## What Changes

- 新增 tokenizer，将受支持 SQL 文本拆分为带源码位置信息的 token。
- 新增手写 parser，将 token 转换为可扩展 AST，并保持 parser 不依赖 executor、Catalog、Storage、Index 或事务执行组件。
- 定义 `CREATE TABLE`、`DROP TABLE`、`INSERT`、`SELECT`、`UPDATE` 和 `DELETE` 语句的 AST。
- 定义 `BEGIN`、`COMMIT` 和 `ROLLBACK` 的语句 AST，但不执行事务。
- 对非法字符和畸形字面量提供 `lexical` 诊断，对缺失或意外 token 及不完整语句提供 `syntax` 诊断；两类诊断都包含源码位置和可理解信息。
- 增加至少 20 个 parser 测试，覆盖受支持语句、AST 结构和代表性错误路径。
- 更新项目能力状态文档，明确内部 SQL parsing 已可用，但 SQL 执行、持久化和其他数据库行为仍不可用。
- 本 change 只解析 SQL；不执行语句，不读取或修改 Catalog，不访问 Storage 或 Index，不实现事务生命周期，也不提供 CLI。

## Capabilities

### New Capabilities

- `sql-parser-ast`: 定义受支持 SQL 子集的 tokenization、手写解析、可扩展 AST、事务语句 AST、带源码位置的 lexical/syntax 诊断以及 parser 测试契约。

### Modified Capabilities

无。

## Impact

- 影响 `tinydb` 内部 parser 边界、对应测试及能力状态文档；后续 planner/executor 将消费本 change 定义的 AST。
- 解析错误在本 change 中保持为带位置的内部诊断；未来将其接入 `Database` 的 change 必须按既有 API 契约映射为 `InputError` 并保留异常链。
- 不改变数据库文件格式、Catalog、Storage、Index、事务执行或 CLI，也不使 `Database.execute(sql)` 成功执行任何语句。
