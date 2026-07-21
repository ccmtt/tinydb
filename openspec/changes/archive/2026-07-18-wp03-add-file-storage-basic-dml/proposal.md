## Why

WP01 已经把 SQL 文本解析为带源位置的不可变 AST,WP02 把 schema 与列值约束落到内部 catalog,但当前 `tinydb` 没有任何持久化路径,`Database.execute(sql)` 对任何语句仍抛 `UnsupportedOperationError`,DDL/DML 既不能在内存中真正生效也不能落盘。下游 WP04 的 SELECT 需要从持久化的表中读出行,WP05 的 B-tree 索引需要先有 page/record 结构,WP06 的事务与 WAL 也依赖一个稳定的 page-based storage 才能挂接落盘日志与回滚。因此 WP03 必须同时引入文件存储层并接通最基本的 DDL 与写 DML 执行路径,首次把"创建表 → 写入行 → 持久化 → 重新打开 → 修改/删除行"这条链路真正打通。

本 change 在 `tinydb.storage` 内建立单文件数据库的页式持久化原语,在 `tinydb.executor` 内建立最小执行协调器,把 parser AST 翻译为 catalog 与 storage 的原子操作,并通过 `Database.execute(sql)` 让 `CREATE TABLE`、`DROP TABLE`、`INSERT`、`UPDATE`、`DELETE` 真正生效。WHERE、ORDER BY、LIMIT、OFFSET、GROUP BY、聚合、B-tree 索引、事务(`BEGIN`/`COMMIT`/`ROLLBACK` 仍只生成 AST)、CLI/REPL 与并发控制明确推迟到后续 change。

## What Changes

- 新增 `tinydb.storage` 内部模块,定义固定大小 page、固定大小 slot 的 record 布局、page header、free space 管理、单文件 magic/header、增量与全量刷新策略、buffer pool / page cache,以及打开/关闭/落盘文件句柄;不解析 SQL,不依赖 parser AST。
- `tinydb.storage` 在首次写入或显式 flush 时创建并打开 `.db` 文件,持久化 catalog snapshot 与所有用户行;`Database(path)` 重新打开同一文件后必须能恢复所有已注册表的 schema 与所有已写入行。
- 新增 `tinydb.executor` 内部模块,负责把 parser AST 投影到 catalog 与 storage:`CREATE TABLE` → `catalog.create_table` + storage 写 schema 页;`DROP TABLE` → `catalog.drop_table` + storage 清理该表行数据;`INSERT` → `catalog.validate_insert` + storage 追加行并返回新 rowid;`UPDATE` → `catalog.validate_update` + storage 修改匹配行并返回受影响行数;`DELETE` → storage 删除匹配行并返回受影响行数。本 change 不执行 `SELECT`、不解析 `WHERE`/`ORDER BY`/`LIMIT`/`OFFSET`/`GROUP BY`。
- 把上述 DDL/DML 接入 `Database.execute(sql)`:成功路径返回 `QueryResult`,其中 `INSERT`/`UPDATE`/`DELETE` 的 `affected_rows` 反映受影响行数,`CREATE TABLE`/`DROP TABLE` 返回空 columns/rows 与 `affected_rows = 0`;失败路径按 WP00 既有的 `_map_internal_errors` 把 catalog 错误映射为公共 `InputError` / `StateError` / `ConstraintError`、把 storage `StorageIOError` / `CorruptDatabaseError` / 其它 I/O 类 storage 错误映射为公共 `StorageError`、把 storage `RowTooLargeError` 映射为公共 `ConstraintError`,并保留原始内部异常作为 `__cause__`。
- `SELECT`、含 `WHERE` 的 `UPDATE` / `DELETE` / `SELECT` 语句,在 WP03 经 executor dispatcher 抛内部 `UnsupportedStatementError`,由 `Database` 翻译为公共 `UnsupportedOperationError`;parser 当前尚不识别的 `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` 子句在解析阶段被拒绝并被翻译为 `InputError`,两类均不返回 fabricated `QueryResult`、不修改数据库文件;`BEGIN` / `COMMIT` / `ROLLBACK`、`ALTER TABLE` 等暂不支持的语句在 WP03 仍按现有契约抛 `UnsupportedOperationError`。
- 新增 storage 内部测试,覆盖 page 布局、record 序列化、文件 magic、增量和全量刷新、buffer pool eviction、关闭后重新打开 schema 与行数据一致、损坏文件的可观察错误;新增 executor 内部测试,覆盖每条 DDL/DML 语句的成功路径与失败路径(含 catalog 错误翻译、未知表、类型不匹配、`NOT NULL` 违反、列数不匹配、storage I/O 错误)。
- 扩展 `tests/test_module_boundaries.py`,断言 `tinydb.storage` 不导入 `parser` / `executor` / `index` / `transaction` / `cli` / `Database`,`tinydb.executor` 不导入 `cli`,并继续维持 WP00 / WP01 / WP02 已确立的依赖方向。
- 扩展 `tests/test_api_contract.py` 与 `tests/test_documentation.py`,断言 `Database.execute(sql)` 对支持的 DDL/DML 返回 `QueryResult` 且不影响零运行时三方依赖,并更新 README / architecture 对当前能力状态的描述。
- 更新 `docs/architecture.md` 与 `README.md`,描述 storage 边界职责、executor 协调职责、当前可达的 DDL/DML 与仍不可达的子句。
- parser、catalog、错误分类、结果对象结构与 Python 包的零运行时三方依赖保持不变。

## Capabilities

### New Capabilities

- `storage-engine`: 定义 `tinydb.storage` 内部边界的固定大小 page 布局、record 序列化、文件头、增量和全量刷新、buffer pool / page cache、单文件 `.db` 的创建与重新打开契约;不解析 SQL、不依赖 parser AST、不进入包根公共导出。
- `basic-dml-execution`: 定义 `tinydb.executor` 内部边界的 parser AST → catalog + storage 投影、`CREATE TABLE` / `DROP TABLE` / `INSERT` / `UPDATE` / `DELETE` 在 `Database.execute(sql)` 上的成功路径与失败路径、按 `_map_internal_errors` 翻译内部错误并保留 `__cause__` 的契约;不暴露 executor 类型到包根。

### Modified Capabilities

- `database-api-contract`: 现有 "Database execution entry point" 与 "API contract does not imply database capability" 两条 requirement 是 WP00 阶段对所有 `execute(sql)` 调用抛 `UnsupportedOperationError` 的历史陈述;本 change 通过 delta spec 引入新 requirement,明确 `CREATE TABLE` / `DROP TABLE` / `INSERT` / `UPDATE` / `DELETE` 在该边界返回 `QueryResult` 且按 `_map_internal_errors` 翻译错误,同时维持对 `SELECT` 等未支持语句抛 `UnsupportedOperationError` 的契约。

## Impact

- 影响 `tinydb.storage`、`tinydb.executor`、`tinydb.database`、对应测试、`docs/architecture.md` 与 `README.md`。
- parser、catalog、错误分类、`QueryResult` 结构与 Python 包的零运行时三方依赖保持不变;`Database` 公共面新增 "DDL/DML 成功返回 `QueryResult`" 的行为,但 `execute(sql)` 的语义层级(接受 SQL 字符串、返回 `QueryResult` 或抛 `TinyDBError` 子类)未改变。
- 新增 storage 与 executor 类型不进入包根公共导出;文件存储使用单文件 `.db` 路径,首次写入或显式落盘时创建。
- `SELECT`、`WHERE` / `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY`、聚合、B-tree 索引、`BEGIN` / `COMMIT` / `ROLLBACK` 的执行、CLI / REPL、并发控制与多文件 / 网络服务在本 change 内明确不可达,各自留给后续 change。