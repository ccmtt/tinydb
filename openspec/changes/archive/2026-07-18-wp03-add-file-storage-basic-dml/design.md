## Context

WP00 在 `tinydb` 包内划出 `parser`、`catalog`、`storage`、`executor`、`index`、`transaction`、`cli` 七条内部边界,并确立 `Database` 为公共组合根、零运行时三方依赖、公共错误分层与一次性依赖方向。WP01 在 `parser` 内提供 tokenizer、手写递归下降 parser 与不可变定位 AST,把 `CREATE TABLE` 列定义、`PRIMARY KEY`/`NOT NULL`/`UNIQUE` 约束与 `INT`/`FLOAT`/`TEXT`/`BOOL` 类型表达为语法节点,但 parser 明确不做名称解析、类型合法性判定、约束冲突判定、catalog/storage 访问,也不执行事务。WP02 在 `catalog` 内引入 `ColumnType`/`ColumnConstraint` 枚举、不可变 `ColumnDefinition`/`TableSchema` 值对象、`Catalog` 注册表与 `validate_insert`/`validate_update` 入口,但 catalog 是内存状态,所有 schema 元数据与行数据均不落盘。

当前包内 `tinydb.storage` 与 `tinydb.executor` 仅占位,无任何行为;`Database.execute(sql)` 对每条语句仍抛 `UnsupportedOperationError`。下游 WP04 的 SELECT 需要从持久化表中读出行,WP05 的 B-tree 索引需要先有 page/record 结构,WP06 的事务与 WAL 也依赖稳定的 page-based storage 才能挂接落盘日志与回滚。因此 WP03 必须同时引入文件存储层并接通最基本的 DDL/DML 执行路径。

本 change 把"创建表 → 写入行 → 持久化 → 重新打开 → 修改/删除行"链路打通,使 `Database.execute(sql)` 在支持语句上首次拥有真实可观测的副作用(创建/打开 `.db` 文件、写入 schema 与行数据、按错误类别抛出 `TinyDBError` 子类)。

## Goals / Non-Goals

**Goals:**

- 在 `tinydb.storage` 内引入单文件数据库的页式持久化原语:固定大小 page、固定大小 slot 的 record 布局、文件 magic/header、page 目录、buffer pool/page cache、增量与全量刷新策略、显式 `open()` / `close()` / `flush()` 入口。
- 在 `tinydb.executor` 内引入最小执行协调器,把 parser AST 投影到 catalog + storage,负责 `CREATE TABLE` / `DROP TABLE` / `INSERT` / `UPDATE` / `DELETE` 五条语句的成功路径与失败路径。
- 把上述五条语句接入 `Database.execute(sql)`:支持语句返回 `QueryResult`,其中 `INSERT`/`UPDATE`/`DELETE` 暴露真实 `affected_rows`,`CREATE TABLE`/`DROP TABLE` 暴露 `affected_rows = 0` 与空 columns/rows;`SELECT`、含 `WHERE`/`ORDER BY`/`LIMIT`/`OFFSET`/`GROUP BY` 的语句、`BEGIN`/`COMMIT`/`ROLLBACK`、`ALTER TABLE` 等暂不支持的语句按现有契约抛 `UnsupportedOperationError`。
- 严格按 WP00 既定的 `_map_internal_errors` 契约,把 catalog 内部错误映射为公共 `InputError`/`StateError`/`ConstraintError`,把 storage I/O 错误映射为 `StorageError`,保留原始内部异常作为 `__cause__`。
- 新增 storage 与 executor 内部测试,扩展 module-boundary、api-contract、documentation 文档测试,断言行为契约、依赖方向与零运行时三方依赖。
- 更新 `docs/architecture.md` 与 `README.md`,描述 storage/executor 边界职责、当前可达的 DDL/DML 与仍不可达的子句。

**Non-Goals:**

- 不实现 `SELECT` 执行;不解析、不消费、不评估任何 `WHERE`/`ORDER BY`/`LIMIT`/`OFFSET`/`GROUP BY` 子句。本阶段 `UPDATE`/`DELETE` 作用于全表(无 WHERE 语义),不实现行级谓词评估。
- 不实现 B-tree 索引(留给 WP05);不实现事务生命周期执行(留给 WP06;本 change 内 `BEGIN`/`COMMIT`/`ROLLBACK` 仍只生成 AST,Database 收到后仍抛 `UnsupportedOperationError`)。
- 不实现 CLI / REPL(留给 WP07);不实现 `ALTER TABLE`、视图、触发器、外键、`JOIN`、子查询、`INSERT INTO ... SELECT`、参数化语句或多语句批量。
- 不实现并发控制、文件锁、多进程/多线程安全或网络服务。
- 不修改 parser、catalog、错误分类、结果对象结构或 `Database.execute(sql)` 的语义层级(仍接受 SQL 字符串、返回 `QueryResult` 或抛 `TinyDBError` 子类);不引入运行时三方依赖。

## Decisions

### 1. 单文件 page-based 布局,默认 4 KB 页

`tinydb.storage` 把 `.db` 文件组织为 4 KB 的定长 page 序列。第 0 页是 file header(magic `b"TINYDB\x00\x01"`、`version = 1`、`page_size = 4096`、`page_count`、catalog root page id);后续 page 分为三类:

- **Catalog page**:持久化所有表的 schema 快照(每张表一个 entry,记录表名、schema bytes、首个 data page id、行计数)。
- **Data page**:属于某张表,内部按 slot 目录管理定长 slot 的 record;page header 包含 `page_type`、`table_id`、`slot_count`、`free_space_offset`、`next_data_page_id`(用于表内链接)。
- **Free page**:不再使用的 page,链接成 free list 供后续分配。

定长 page 简化 I/O 路径与未来崩溃恢复 hook(每个 page 可独立 checksum,虽然本阶段不要求 atomic-commit);`page_size = 4096` 与操作系统 page 对齐,便于未来直接 mmap(本阶段不直接 mmap)。每个 record 在 page 内占用定长 slot(由 schema 中各列类型的固定序列化大小累加得到),并在 page 末尾维护 slot directory。变长 `TEXT` 采用"行内 inline 长度前缀 + 单 slot 上限"策略;超过 slot 上限的文本拒绝并抛 `ConstraintError`,溢出页机制留给后续 change。

替代方案:变长 record(page 内紧凑堆叠)。它能更省空间但 page 内部 free list 复杂,本阶段教学价值与持久化正确性收益不抵复杂度,故不采用。

### 2. Record 按 ColumnType 严格二进制序列化

record 由 row header + column values 顺序拼接组成:

- `INT`:8 字节 little-endian 有符号整数(`int.to_bytes(8, "little", signed = True)`)。
- `FLOAT`:8 字节 IEEE 754 双精度(`struct.pack("<d", value)`)。
- `BOOL`:1 字节,`0x00` / `0x01`,严格区分,不允许 Python truthy/falsy 转换。
- `TEXT`:长度前缀 `uint32` little-endian + UTF-8 字节序列;空串写为 `0x00000000`。
- `NULL`:由 row header 的 NULL bitmap 表示,值域字节省略。

row header 包含 `rowid`(8 字节)、`column_count`(2 字节)、`null_bitmap`(按 8 字节对齐,每列 1 位)。该格式与 WP02 catalog 的严格类型匹配规则保持一致;序列化前由 catalog `validate_insert` 校验类型与 `NOT NULL`。序列化/反序列化在 `tinydb.storage` 内提供 `serialize_row` / `deserialize_row` 纯函数,不持有 catalog 引用。

替代方案:用 pickle 或 JSON 序列化行。能简化但引入隐式类型风险、跨版本不兼容、教学价值低,故不采用。

### 3. Catalog snapshot 与 data page 分页持久化

文件第 0 页(file header)指向 catalog root page id。Catalog root page 存储一个简单的 catalog 索引:按表名排序的 `[(table_name, schema_bytes, first_data_page_id, row_count)]` 列表;每张表的 schema bytes 是该表 `ColumnType`/`ColumnConstraint`/`ColumnDefinition`/`TableSchema` 的可重建表示(本阶段采用自定义二进制 schema 编码,不引入 msgpack/pickle)。

`Catalog` 在 `Database.open(path)` 时从 catalog root page 反序列化 schema,在 `CREATE TABLE`/`DROP TABLE` 后被标记 dirty,在 `flush()` / `close()` 时写回。`INSERT` 仅追加 row,新 row 进入所属表末尾的 data page(若末尾 page 满则分配新 page 并链接到 `next_data_page_id`);`UPDATE` 在原 slot 内原地写入新 row bytes 并更新 row header;`DELETE` 在原 slot 上标记 tombstone,slot 目录把该 slot 标为 free。`DROP TABLE` 释放该表所有 data page 到 free list,并从 catalog root page 移除 entry。

替代方案:全量快照 + 增量日志(WAL)。属于 WP06 事务层的职责;本阶段采用"catalog 持久化 + row 原地修改"的简化模型,只为后续 WAL 预留 page header 内的 `page_lsn` 占位字段(本阶段不消费)。

### 4. Buffer pool 与全量刷新策略

`tinydb.storage.BufferPool` 维护一个 page-id → page-bytes 的 dict,以"被引用计数 + 简单 FIFO"为驱逐策略(本阶段不实现严格 LRU,因为 page 总数小、I/O 路径短,FIFO 等价;教学价值与正确性收益优先)。Dirty page 在以下时机落盘:

- `Database.close()` 调用 `storage.flush()` 时,所有 dirty page 顺序写回。
- Page 驱逐时:evict 一页若 dirty 则先 flush 再释放(FIFO 策略下仅在缓冲池满时触发)。
- 缓冲池容量 64 pages(256 KB),足以容纳多数小型数据库;WP06 引入 WAL 后会重新评估驱逐策略。

文件写入采用"先写到 `<path>.tmp` + fsync + 原子 rename"模式,以保证 `Database.close()` 异常中断时不破坏已有 `.db` 文件。本阶段不引入 mmap,所有 I/O 通过标准库 `open(path, "r+b")` 完成,保证零三方依赖并使 storage 在 Windows / POSIX 上行为一致。

替代方案:mmap。性能更好但崩溃语义、与 Python 标准库的交互更复杂,本阶段不采用。

### 5. Executor 把 parser AST 投影为 catalog + storage 原子操作

`tinydb.executor` 暴露 `execute(database, statement_ast) -> QueryResult`,按 AST 类型分派到五个 handler。每个 handler 接受 parser 已经生成的不可变 AST,自行从 AST 中提取 Python 原生值:

- `execute_create_table(ast)`:把 `ast.columns` 投影为 `[(name, ColumnType, [ColumnConstraint])]`,调用 `catalog.create_table(name, columns)`,把 schema bytes 写入 storage 并分配首个 data page id,刷新 catalog root page。
- `execute_drop_table(ast)`:调用 `catalog.drop_table(name)`,释放该表所有 data page,刷新 catalog root page。
- `execute_insert(ast)`:把 `ast.values` 求值为 `[bool | int | float | str | None]`;若 `ast.columns` 提供则按显式列顺序投影值,否则按 catalog 表的全部列顺序;调用 `catalog.validate_insert(table, column_names, values)`,调用 `storage.append_row(table_name, row_bytes)` 返回新 rowid。
- `execute_update(ast)`:把 `ast.assignments` 求值为 `[(column_name, value)]`,调用 `catalog.validate_update(table, assignments)`,通过 `storage.iter_rows(table_name)` 遍历所有 live row,对每行反序列化为 Python 原生值后按 assignment 列表改写,再通过 `serialize_row` 生成新行 bytes 并调用 `storage.update_row(table_name, rowid, row_bytes)` 原地写回;返回受影响的 row 数(本阶段无 WHERE,作用于全表)。若 catalog 校验失败则不触碰 storage,反序列化失败抛内部 `StorageError`(由 Database 边界翻译为公共 `StorageError`)。
- `execute_delete(ast)`:先通过 `storage.iter_rows(table_name)` 物化当前所有 `(rowid, row_bytes)` 列表(避免迭代中边删边改引发歧义),然后对每个 `rowid` 调用 `storage.delete_row(table_name, rowid)`;返回被删除的 row 数。若 `delete_row` 抛出内部 `StorageError`,Database 边界翻译为公共 `StorageError` 并保留 `__cause__`。

`execute_update` / `execute_delete` 在本阶段作用于全表,不评估 WHERE 表达式;WHERE 子句留给 WP04。Executor 不解析 SQL,不持有 parser 引用;它消费 parser AST 但只访问 AST 暴露的命名属性(`ast.table_name`、`ast.columns`、`ast.values`、`ast.assignments` 等),由 executor 内部把字面量表达式 AST 求值为 Python 原生值;遇到 `Identifier` 表达式(本阶段不应出现于 INSERT/UPDATE 的 values/assignments 中)抛 `InputError`。

替代方案:把 WHERE 求值下沉到 storage。它会破坏 storage "不依赖 SQL 语法" 的边界,故不采用。

### 6. Database.execute 的分派与错误翻译

`Database.execute(sql)` 的实现改为:

1. 调 `parser.parse(sql)` 得到 AST;若 parser 抛 `ParseError` 或 `LexicalError`,按 `_map_internal_errors(InputError)` 翻译并保留 `__cause__`(本 change 内 catalog/executor 不直接接 parser,parser 错误由 Database 层翻译)。
2. 调 `executor.execute(self, ast)`;executor 按 AST 类型分派:对支持的五条语句返回 `QueryResult`;对不支持的语句(`Select`/`Begin`/`Commit`/`Rollback`/`AlterTable`,以及任何带 `WHERE` 子句的 `Select`/`Update`/`Delete`)抛内部 `UnsupportedStatementError`(新定义的内部异常,继承 `Exception` 而非 `TinyDBError`),Database 层捕获后翻译为 `UnsupportedOperationError`。`ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` 在 WP03 不被 parser 接受(parser 词法/语法层不识别这些子句,会在解析阶段抛 `SQLDiagnostic`);该路径在 Database 层被翻译为 `InputError` 而非 `UnsupportedOperationError`,两类均不返回 fabricated `QueryResult`、不修改数据库文件。
3. executor 抛出的 catalog 错误用 `_map_internal_errors` 按以下规则翻译(沿用 WP02 预期的映射):
   - `DuplicateTableError` → `ConstraintError`
   - `UnknownTableError` → `StateError`
   - `UnknownColumnError` → `InputError`
   - `InvalidColumnDefinitionError` → `InputError`
   - `ConstraintConflictError` → `ConstraintError`
   - `TypeMismatchError` → `ConstraintError`
   - `MissingColumnValueError` → `ConstraintError`
4. storage 错误按子类细分:内部 `StorageIOError` / `CorruptDatabaseError` / 其它 I/O 类失败由 storage 层抛出(均继承自内部 `StorageError`,而内部 `StorageError` 继承 `Exception`);Database 层将 I/O 类 storage 错误翻译为公共 `tinydb.errors.StorageError`(继承自 `TinyDBError`);内部 `RowTooLargeError`(行 payload 超过 page slot 上限)按 WP02 既定的 NOT NULL / UNIQUE 错误分类惯例翻译为公共 `ConstraintError`;所有翻译保留原始内部异常作为 `__cause__`。
5. 所有翻译保留原始内部异常作为 `__cause__`。

### 7. Database 用 factory 入口绑定文件路径

为保留 WP00 的"构造 `Database` 实例不创建/修改数据库文件"契约,`Database` 保留无参构造(行为不变)并新增 `Database.open(path)` 工厂入口与 `close()` / `__enter__` / `__exit__`:

- `Database()`:纯内存构造,不打开任何文件,不持有 storage;调用未打开的 `db.execute(sql)` 抛 `StorageError("database not opened")`。
- `Database.open(path)`:若文件不存在,创建空 `.db`(仅 file header + 空 catalog root page)并返回绑定到该路径的 `Database`;若文件存在,读取 magic/version 并加载 catalog 与行数据到内存,返回 `Database`。
- `db.close()`:调用 `storage.flush()` 后释放文件句柄;`Database` 显式支持 `with Database.open(path) as db:`(`__enter__` / `__exit__` 自动调用 `close`)。

本阶段不引入 `Database.__init__(path = ...)`,以保留 WP00 的零副作用构造契约。`Database.open(path)` 语义固定为"路径不存在则创建,存在则加载";绝对路径与相对路径都按 `pathlib.Path` 解析。

替代方案:把 `path` 作为 `__init__` 参数。会破坏 WP00 的 `Database()` 零副作用契约,故采用 factory。

### 8. 边界与依赖方向

- `tinydb.storage` 只依赖 Python 标准库;不导入 `parser`/`executor`/`index`/`transaction`/`cli`/`Database`/`catalog`。
- `tinydb.executor` 只导入 `parser`(AST 类型)、`catalog`(值类型与状态)、`storage`(行/页 API)、`errors`(公共错误类)与 `result`(公共值对象 `QueryResult`),用以构造并返回 `QueryResult`;不导入 `cli`/`Database`/`index`/`transaction`/`package-root`。
- `tinydb.database` 导入 `parser`/`executor`/`storage`/`errors`,保留对 `Database` 公共 API 契约的兼容。
- `tinydb.catalog` 保持 WP02 既定契约:不导入 `parser`/`storage`/`executor`,仅 Python 原生值输入。

新增 `tinydb.storage` 内部异常基类 `StorageError`(继承 `Exception`),子类 `InvalidStoragePathError`、`UnknownTableError`、`UnknownRowError`、`StorageIOError`、`CorruptDatabaseError`、`RowTooLargeError` 均继承自该内部 `StorageError`;新增 `tinydb.executor` 内部异常 `UnsupportedStatementError`(继承 `Exception`)。这些内部异常均不进入包根公共导出;`Database` 边界通过 `_map_internal_errors` 将内部异常翻译为公共 `TinyDBError` 子类并保留 `__cause__`。

## Risks / Trade-offs

- [页大小固定 4 KB + record 定长 slot 在 TEXT 列上限制单行最大长度] → 文档明确 `TEXT` 行内上限(例如 3.9 KB);超过上限的 INSERT/UPDATE 抛 `ConstraintError`;未来若需要更大文本,WP06 引入溢出页机制。
- [定长 slot 在某些表上空间利用率低] → 本阶段以教学与持久化正确性为先,空间利用率留给后续优化;catalog 序列化已记录原始 schema,可未来无损迁移。
- [就地 UPDATE 在原 slot 写入,若 schema 增加列长会导致 slot 不够] → 本阶段 schema 不可变(`CREATE TABLE` 后列定义固化);`ALTER TABLE` 在 WP00 的 Out of Scope 中已声明,本 change 不引入。
- [关闭时一次 flush + 临时文件 rename 在跨进程并发下不保证原子性] → 单进程顺序 flush + 临时文件 rename 在本地保证;跨进程一致性留给 WP06 事务与 WAL。
- [executor 内 AST 求值与 WP04 表达式求值逻辑可能重复] → executor 本阶段只求值 INSERT/UPDATE 的字面量表达式,无 WHERE 求值;WP04 会抽出独立表达式求值器,executor 改为调用它,本阶段占位即可。
- [parser AST 类型字段被 executor 直接访问,耦合较强] → executor 通过 AST 暴露的命名属性访问(`ast.table_name`、`ast.columns`、`ast.values`、`ast.assignments`),不依赖 parser 内部细节;若 parser 后续演进字段名,需在 WP04 同步更新 executor。
- [单文件 `.db` 在并发访问下无锁] → WP00 已声明 Out of Scope,文档明确不支持多进程并发;同一进程内单线程访问由 buffer pool + FIFO 顺序 flush 保证基本安全。

## Migration Plan

本 change 为新增内部能力,没有现存 `.db` 文件或 catalog schema 需要迁移。交付顺序:

1. 引入 `tinydb.storage` 的 page/file/record/buffer pool 原语与对应单元测试(布局、序列化、文件读写、缓冲池驱逐、重新打开一致性、损坏文件错误)。
2. 引入 `tinydb.executor` 的五条 DDL/DML handler 与 executor 单元测试(含 catalog 错误传播、`UnsupportedStatementError`、ast → catalog 值投影)。
3. 修改 `Database` 暴露 `Database.open(path)` 工厂与 `close()` / `__enter__` / `__exit__`;把 `execute(sql)` 改为 parser → executor 流水线;接入 `_map_internal_errors` 翻译。
4. 扩展 `tests/test_module_boundaries.py`、`tests/test_api_contract.py`、`tests/test_documentation.py` 覆盖 storage / executor 边界、零运行时三方依赖、`Database.open(path)` 与 `execute(sql)` 行为契约。
5. 更新 `docs/architecture.md` 与 `README.md`,描述 storage / executor 边界职责、当前可达 DDL/DML 与仍不可达的子句、`Database.open(path)` 用法。

回滚策略:删除 `tinydb.storage` / `tinydb.executor` 新增内容、`Database.open` / `close` 改造及对应测试;`Database.execute` 回到 WP00 的 `UnsupportedOperationError` 行为;parser、catalog、错误分类、`QueryResult` 与公共 API 契约均不修改。后续 change 若已开始消费 storage/executor,必须先回退消费方或通过新 OpenSpec change 迁移契约。

## Open Questions

无。`SELECT`、`WHERE`/`ORDER BY`/`LIMIT`/`OFFSET`/`GROUP BY`、聚合、B-tree 索引、`BEGIN`/`COMMIT`/`ROLLBACK` 执行、CLI/REPL、并发控制、参数化查询、事务日志与 `ALTER TABLE` 在本 change 内明确不可达;`Database.open(path)` 的参数语义(路径不存在则创建、存在则加载)在 storage 与 API 契约测试中固定。