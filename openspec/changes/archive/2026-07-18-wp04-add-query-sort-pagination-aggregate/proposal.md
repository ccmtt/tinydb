## Why

WP03 已经把 `CREATE TABLE` / `DROP TABLE` / `INSERT` / `UPDATE` / `DELETE`(无 `WHERE`)真正落到 `Database.execute(sql)` 并持久化到 `.db` 文件,但 `Database` 仍然是"只写不读":`SELECT` 在 executor 一律抛 `UnsupportedOperationError`,`UPDATE` / `DELETE` 不接受 `WHERE`、无法过滤目标行,`ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` / 聚合函数在 parser grammar 之外被解析层直接拒为 `InputError`。这意味着 `tinydb` 至今没有任何"读"的能力,既不能查出行、不能排序、不能分页、也不能做基础聚合,后续 WP05(B-tree 索引)、WP06(事务)、WP07(CLI/REPL)都以"已能查出过滤后的有序行集"为前提。因此 WP04 必须一次性补齐 WHERE 谓词评估、SELECT 投影、ORDER BY、LIMIT/OFFSET、GROUP BY 与 COUNT/SUM/AVG 聚合,把 `Database.execute(sql)` 从"只写"变成完整的"读 + 写"通道,但仍不引入索引加速、不引入事务、不引入 CLI。

本 change 在 parser 中识别 `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` 与聚合函数表达式,在 catalog 中加入必要的表达式类型信息,在 executor 中引入一个独立的 row-evaluation / projection / ordering / pagination / aggregation 子层,把 SELECT/UPDATE/DELETE 的 `WHERE` 过滤与新子句统一通过该子层落地,并把 `SELECT` 的结果以 `QueryResult(columns, rows)` 形式经既有 `_map_internal_errors` 通道返回。WHERE 评估失败、类型不匹配、聚合空集等场景统一翻译为公共 `TinyDBError`,并保留内部异常作为 `__cause__`。

## What Changes

- 扩展 `tinydb.parser`,使其识别 `SELECT [WHERE ...] [GROUP BY ...] [ORDER BY ...] [LIMIT N] [OFFSET N]`、`UPDATE ... WHERE ...`、`DELETE ... WHERE ...`,以及聚合表达式 `COUNT(*)` / `COUNT(<expr>)` / `SUM(<expr>)` / `AVG(<expr>)`;`ORDER BY` 项只接受列名（不接受别名或聚合表达式,后者在语法层由 `SQLDiagnostic` 拒绝）,`GROUP BY` 项只接受列名,`LIMIT` / `OFFSET` 接受非负整型字面量。原有 SELECT/UPDATE/DELETE 不带子句的形式行为不变。
- 在 `tinydb.executor` 中引入一个纯 Python 的"行求值"子层:对一条 row image + 目标表 schema,把 `WHERE` 表达式投影成对 Python 原生值的布尔求值,把聚合函数表达式投影为聚合运算;不允许该子层访问 parser 内部类型、不允许访问 storage page、不允许抛 parser 异常。
- `SELECT` 执行:解析投影表达式(列名 / `*` / 聚合),按需对目标表做全表扫描 + WHERE 过滤 + GROUP BY 分组 + 聚合,可选地按 ORDER BY 排序,再按 LIMIT/OFFSET 截断,把结果投影成 `QueryResult(columns=<names>, rows=<tuple rows>, affected_rows=0)`,空结果仍然返回合法的 `QueryResult`。
- `UPDATE` 执行:接受 `WHERE`,先对目标表每行用 WHERE 求值过滤;`catalog.validate_update` 在所有赋值列上一次性校验,然后用 storage 的逐行 update 写回;返回的 `affected_rows` 等于被实际改写的行数。无 `WHERE` 的 UPDATE 行为维持 WP03 既定契约(全表改写)。
- `DELETE` 执行:接受 `WHERE`,对每行用 WHERE 求值过滤后调用 `storage.delete_row`;返回的 `affected_rows` 等于被实际删除的行数。无 `WHERE` 的 DELETE 行为维持 WP03 既定契约(全表删除)。
- 新增一组内部异常类型(`tinydb.executor` / `tinydb.catalog` 内部),分别覆盖 WHERE 表达式求值失败、聚合输入类型不兼容、聚合对空集合的语义错误、`LIMIT` / `OFFSET` 越界等失败模式,均不进入包根公共导出,均不继承公共 `TinyDBError`。
- `Database.execute(sql)` 走既有 `_map_internal_errors` 通道翻译新内部异常:`WHERE` 求值/聚合类型不兼容/聚合空集合 → 公共 `ConstraintError`;`LIMIT`/`OFFSET` 解析或求值错误 → 公共 `InputError`;`UnknownTableError` 仍走 `StateError`;`__cause__` 始终保留。`SELECT` 不再触发 `UnsupportedOperationError`,但成功路径仍然不修改数据库文件。
- 新增 parser / executor / 数据库集成测试,覆盖 WHERE 在 SELECT/UPDATE/DELETE 上的正负路径、ORDER BY 升降序、LIMIT/OFFSET 边界、COUNT/SUM/AVG 与 GROUP BY 的组合、`QueryResult.columns` 与 `rows` 的形状、`affected_rows` 行为、错误翻译与 `__cause__` 保留。
- 扩展 `tests/test_module_boundaries.py`,断言 `tinydb.executor` 仍不导入 `cli` / `index` / `transaction` / `database` / 包根,新增的 row-evaluation 子层不引入 parser / storage / index / transaction;`tinydb.parser` 仍不导入 `executor` / `catalog` / `storage` / `index` / `transaction` / `cli` / `Database`。
- 扩展 `tests/test_api_contract.py` 与 `tests/test_documentation.py`,断言 `Database.execute("SELECT ...")` 现在返回 `QueryResult`,且 README / architecture 描述新增的读路径、排序分页、聚合能力,并保持"无 B-tree 索引、无事务、无 CLI"的现状声明。
- 更新 `docs/architecture.md` 与 `README.md`,描述 executor 内部的 row-evaluation 子层、parser 新子句、当前可达与仍不可达的能力(SELECT/WHERE/ORDER BY/LIMIT/OFFSET/GROUP BY/聚合可达;B-tree 索引、`BEGIN`/`COMMIT`/`ROLLBACK` 执行、CLI/REPL、并发仍不可达)。
- 公共 `Database` / `QueryResult` / `TinyDBError` 层级与 zero-runtime-dependency 不变;`SELECT` 不进入 package-root 的导出面;新内部异常不进入 package-root 的导出面。

## Capabilities

### New Capabilities

- `query-execution`: 定义 `tinydb.executor` 内部的 row-evaluation 边界(parser AST → Python 原生值 → 布尔 / 聚合)、SELECT 投影 + WHERE 过滤 + GROUP BY/聚合 + ORDER BY + LIMIT/OFFSET 的执行顺序、SELECT 在 `Database.execute(sql)` 上的 `QueryResult(columns, rows)` 成功路径与失败路径,以及与既有 `_map_internal_errors` 通道一致的内部到公共错误翻译;不暴露任何 executor / parser 内部类型到包根,不接触 storage page,不依赖索引。
- `query-parser-extensions`: 定义 `tinydb.parser` 对 `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` 子句、`COUNT` / `SUM` / `AVG` 聚合函数表达式、`SELECT` / `UPDATE` / `DELETE` 上 `WHERE` 子句的语法增量;聚合与排序表达式本身仍是纯语法节点,parser 不进行名称解析、类型检查、聚合求值或行访问,且不进入包根公共导出。

### Modified Capabilities

- `sql-parser-ast`: 现有 `Single-statement parsing contract` 中的"Trailing unsupported clause is rejected" Scenario 与 `SELECT statement AST` / `UPDATE and DELETE statement ASTs` 三条 Requirement 在 WP04 阶段被部分放宽:parser 不再把 `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` / 聚合函数作为"unsupported clause"在语法层拒绝,而是把它们识别为该 change 内部的扩展语法节点;WHERE 子句的解析行为由该 change 的 delta spec 进一步声明。
- `basic-dml-execution`: 现有 `Supported DDL and DML statement set` / `UPDATE execution (no WHERE)` / `DELETE execution (no WHERE)` / `Database.execute rejects unsupported statements` / `Database.execute translates internal catalog errors` 等 Requirement 在 WP04 阶段被改写:UPDATE/DELETE 现支持 `WHERE` 过滤,SELECT 不再一律抛 `UnsupportedOperationError`,聚合相关的内部错误类别(`ConstraintError` / `InputError`)也纳入既有翻译表。
- `database-api-contract`: 现有 `Database execution entry point` / `API contract does not imply database capability` 两条 Requirement 在 WP04 阶段被改写:`execute(sql)` 对合法 SELECT 返回 `QueryResult(columns, rows, affected_rows=0)`;`SELECT` 不再归类为 `UnsupportedOperationError`;`WHERE` / `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` 现已被支持,故从"未支持能力"清单中移出,但 B-tree 索引、事务、CLI、并发仍明确不可达。

## Impact

- 影响 `tinydb.parser` 的 grammar / AST 节点、`tinydb.executor` 的 row-evaluation 子层与 SELECT/UPDATE/DELETE 处理器、`tinydb.database` 的错误翻译表、对应测试、`docs/architecture.md` 与 `README.md`。
- parser 既有 AST 节点类型保持向后兼容(`WHERE` 由 `None` 改为可空保持原状,新增 `order_by` / `limit` / `offset` / `group_by` / `aggregates` 等可选字段,旧字段语义不变);catalog 既有 schema / 验证路径不动,仅在表达式求值路径被复用。
- 公共 `Database` / `QueryResult` / `TinyDBError` 层级、`Database.open(path)` 生命周期与 zero-runtime-dependency 不变;`SELECT` 成功路径返回 `QueryResult`,不修改数据库文件。
- 新增 parser AST 节点与 executor 子层类型不进入 package-root 公共导出;新增内部异常不进入 package-root 公共导出。
- B-tree 索引、`BEGIN` / `COMMIT` / `ROLLBACK` 的执行、ACID 事务与 WAL/影子分页、CLI/REPL、并发控制、JOIN、ALTER TABLE、视图、触发器、外键、多文件 / 网络服务在本 change 内明确不可达,各自留给后续 change。