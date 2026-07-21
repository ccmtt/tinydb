## Why

WP01 已经把 `INT`、`FLOAT`、`TEXT`、`BOOL` 与 `PRIMARY KEY`、`NOT NULL`、`UNIQUE` 表达为语法节点,但 parser 把"是否重复声明主键"、"列与值数量是否匹配"、"类型是否合法"等语义问题一律推迟到 Catalog。现在数据库既没有 schema 存储也没有名称解析,任何 DDL/DML 都没有可消费的目录层;同时 WP03 即将加入文件存储,WP04 会引入查询与排序,这些层都需要一个稳定、可校验、能表达约束语义的 schema 元数据模型,否则写入路径无法决定该建什么表、该怎么拒绝不合法行。

本 change 在 `tinydb` 包内新增一个内部 catalog 边界,负责持有表、列、类型、约束等元数据,并提供名称解析、约束冲突检测与 INSERT/UPDATE 列值兼容性检查。Catalog 只接受由 parser 暴露的 AST 节点(以及后续 executor 调用方)输入,不解析 SQL 文本,也不读取或写入存储或索引,事务和持久化仍留给后续 change。

## What Changes

- 新增内部 `tinydb.catalog` 模块,定义表、列、类型、约束等不可变 metadata 值对象,以及 catalog 自身的可变容器。
- 新增 Catalog 验证规则:重复主键声明、互斥约束(`PRIMARY KEY` 隐含 `NOT NULL`)、`DROP TABLE`/`SELECT`/`INSERT`/`UPDATE`/`DELETE` 的目标表存在性、列存在性、类型与约束兼容性。
- 新增 catalog 内部 API:创建/删除表、按名称解析表与列、读取列定义、对外提供 catalog 状态的纯查询能力;不导出到包根。
- `CREATE TABLE` / `DROP TABLE` 的纯 catalog 注册与移除路径(在内存中);`INSERT` / `UPDATE` 的列值类型与约束检查入口(由后续 executor 调用,本 change 不内嵌执行 SQL)。
- 增加 catalog 测试,覆盖 schema 创建、约束校验、未知表/列的错误路径以及 catalog 状态查询;parser 既有行为保持不变。
- 更新架构文档,把 catalog 边界的职责与禁止项落到内部模块说明。
- 本 change 不解析 SQL 文本,不读取或修改任何数据库文件,不接入 `Database.execute(sql)` 成功路径,不实现 B-tree 索引,不实现事务,不实现 CLI。

## Capabilities

### New Capabilities

- `catalog-schema-types`: 定义内部 catalog 的表/列/类型/约束 metadata 模型、名称解析与约束校验,以及纯 catalog 状态的查询能力;提供与 parser AST 和后续 executor 共享的 schema 输入协议。

### Modified Capabilities

无。`database-api-contract`、`python-project-foundation` 与 `sql-parser-ast` 的需求层定义未改变;`Database.execute(sql)` 仍然按既有契约返回 `UnsupportedOperationError`。

## Impact

- 影响 `tinydb.catalog` 内部边界、对应测试与 `docs/architecture.md`;后续 storage/executor/transaction change 将消费本 change 定义的 metadata 模型。
- parser 不修改;它继续只输出语法节点,由后续执行层或专门的 catalog 应用层负责把 AST 投影到 catalog。
- `Database` 公共面保持当前契约;新 catalog 类型与函数不进入包根导出。
- 约束违反通过后续 executor change 映射为公共 `ConstraintError` / `InputError`,本 change 只定义内部错误形态,不引入新的公共错误类。