## Context

WP00 把 `tinydb` 划成 `parser` / `catalog` / `storage` / `executor` / `index` / `transaction` / `cli` 七条内部边界,并把"事务(WAL 或影子分页)"作为 `tinydb.transaction` 的契约;WP01 在 `parser` 内提供 tokenizer / 手写递归下降 parser / 不可变定位 AST;WP02 在 `catalog` 内引入 `ColumnType` / `ColumnConstraint` 枚举、`ColumnDefinition` / `TableSchema` 不可变值对象与 `validate_insert` / `validate_update` 入口;WP03 引入 `tinydb.storage` 的页式持久化(4 KB 固定 page、slot-directory record 布局、`TINYDB\x00\x01` magic + version 1、单文件 `.db`、FIFO buffer pool、原子 flush)以及 `tinydb.executor` 的最小执行协调器,首次把 `CREATE TABLE` / `DROP TABLE` / `INSERT` / `UPDATE`(无 `WHERE`)/ `DELETE`(无 `WHERE`)接入 `Database.execute(sql)` 并持久化;WP04 在 parser 引入 `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` + `COUNT` / `SUM` / `AVG` 语法,在 executor 内加入 row-evaluation 子层(`evaluate_where` / `evaluate_expression` / `aggregate_group` / `compare_values_for_order`),把 `SELECT` 接入 `Database.execute(sql)` 并让 `UPDATE` / `DELETE` 接受 `WHERE`;WP05 在 `tinydb.index` 内落地单列 B-tree(search / range / insert / delete + `Index.build` / `Index.drop` + 单页 split + rebalance/merge)、在 parser 引入 `CREATE INDEX` / `DROP INDEX`、在 catalog 引入 `IndexDefinition` / `IndexRegistry`、在 storage 引入三类 index page(`INDEX_INTERNAL_PAGE` / `INDEX_LEAF_PAGE` / `INDEX_METADATA_PAGE`)与 `allocate_index_pages` / `release_index_pages` 持久化原语、在 executor 加入 access-path 选择子层(SELECT/UPDATE/DELETE 在 WHERE 命中索引列时走索引 + rowid 单点 `read_row` + `evaluate_where` 求剩余 AND 节点)与 INSERT-UPDATE-DELETE 索引维护路径。WP05 已在 proposal 与 design 中明确声明"索引维护的非事务性":在单条 INSERT/UPDATE/DELETE 内失败可回滚 storage,跨语句 / 跨 process crash 时 storage 与 index 的 B-tree 仍可能停留在不一致窗口;`tinydb.database` 至今按条语句(autocommit)执行,既没有 `BEGIN` / `COMMIT` / `ROLLBACK` 三个 top-level 语句入口,也没有跨多条 DML 的原子性与回滚,`tinydb.transaction` 模块本身仍只占位 docstring(整文件 1 行)。

下游 WP07(CLI/REPL)、WP08(端到端 hardening)以"已能读出过滤后的有序行集 + 索引可见性 + 事务性写入"为前提。WP06 必须把 `tinydb.transaction` 从空壳填实,让 `tinydb` 真正具备 ACID 事务:在 parser 内识别 `BEGIN` / `COMMIT` / `ROLLBACK` 三类 top-level 语句,在 `tinydb.transaction` 内定义事务状态机(`Idle` / `Active` / `Committed` / `Aborted`)+ `Transaction` / `TransactionManager` 值对象 + `<db_path>.wal` 单文件 append-only 日志(WAL frame header + 4 KB 帧体 + CRC32),在 `tinydb.storage` 内新增 `wal_append` / `wal_truncate` / `wal_iter_from` 持久化原语与 `_pending_writes` 事务脏缓冲,让 `tinydb.executor` 把 INSERT / UPDATE / DELETE / `CREATE INDEX` / `DROP INDEX` 五个写语句统一走"取得 current_or_begin 事务 → 在 WAL 追加 *Record + fsync → 在事务脏缓冲内 apply 写集 → COMMIT 时 WAL fsync + 落盘 `.db` + WAL truncate / ROLLBACK 时清空脏缓冲 + WAL truncate"路径,把 `BEGIN` / `COMMIT` / `ROLLBACK` 接进 `Database.execute(sql)` 并把 SELECT 落到"读最近已提交视图 + 看自己未提交写入"的 read-your-own-writes 快照,让 `Database.open` 启动时调 `TransactionManager.recover()`(WAL 缺失时跳过;WAL 存在时把未提交事务的 `*Record` 反向 apply + truncate WAL;commit 阶段崩溃的 redo 路径 apply `*Record` + storage flush + truncate)。`Database.execute(sql)` 公共契约、`Database.open(path)` 生命周期(追加 `recover()` 启动钩子)、`QueryResult(columns, rows, affected_rows)` 形态、WP03 既定的单文件 `.db` 页式存储、WP05 既定的 B-tree 索引与 access-path 选择、zero-runtime-dependency 与 WP00 七条内部边界的依赖方向在本 change 内保持不变;`BEGIN` / `COMMIT` / `ROLLBACK` 成功路径与 SELECT 在事务内的成功路径都不再抛 `UnsupportedOperationError`。事务隔离等级固定为"single writer + read-your-own-writes"快照(无 MVCC,无 read uncommitted 之外的隔离级别),并发控制、SAVEPOINT、嵌套事务、DDL 事务化、`JOIN` / `ALTER TABLE` / 视图 / 触发器 / 外键 / 子查询 / `INSERT INTO ... SELECT` / 参数化 / 多语句批量 / 网络服务 / 多进程锁仍按 WP05 既定契约明确不可达。

## Goals / Non-Goals

**Goals:**

- 新增 `tinydb.transaction` 内部模块(把 `tinydb/transaction.py` 从占位 docstring 填实,沿用 WP00 既定的"transaction must not parse SQL"边界):定义 `TransactionState` 枚举(`Idle` / `Active` / `Committed` / `Aborted`)、`Transaction` 值对象(`tx_id: int` / `state: TransactionState` / `start_lsn: int` / `write_set: List[bytes]`(待 commit 的 catalog / storage / index 操作记录)/ `read_snapshot: Optional[Any]`(事务开始时 catalog 与 row image 的逻辑快照指针,WP06 阶段为可选 + 简化实现,允许 `None`)/ `page_dirtied: Set[int]`(本事务内已 mark dirty 的 page id 集合,便于 rollback 时精确清空)),`TransactionManager`(`begin() -> Transaction` / `commit(tx) -> None` / `rollback(tx) -> None` / `recover(storage) -> None`,后者由 `Database.open` 在启动时调用一次)。
- `<db_path>.wal` 单文件 append-only 日志布局:每条 `record_bytes` 写入时按 4 KB 帧对齐(`frame_header` + `record_bytes` + `\x00` 填充至 4 KB 边界);`frame_header(magic=b"WP06\x00\x01\x00\x00", page_size=u32=4096, lsn=u64, tx_id=u64, prev_lsn=u64, body_length=u16, body_crc32=u32, _pad=20 bytes)` = 64 字节固定头,紧接 `body_length` 字节 frame body,剩余字节以 `\x00` 填充至 4 KB 边界;每条 `record_bytes` 由 `TransactionManager` 序列化:BeginRecord / InsertRecord / UpdateRecord / DeleteRecord / CreateIndexRecord / DropIndexRecord / CommitRecord / AbortRecord(均为 frozen dataclass,字段含 tx_id + LSN + catalog/storage/index 操作细节);`wal_append` 写入后立即 `fsync`,`wal_truncate(lsn)` 截断到 `lsn` 之前(即 COMMIT 成功完成后丢弃已落盘数据 page 的日志);`wal_iter_from(lsn)` 按帧顺序回放,CRC32 校验失败抛 `WALCorruptError`。
- 在 `tinydb.storage` 内引入"事务期内写缓冲 + WAL 持久化原语":`storage.append_row` / `update_row` / `delete_row` / `unregister_table` / 索引页分配 / `index_metadata` 写入在事务 `Active` 期内写入 in-memory 脏缓冲(`_pending_writes: Dict[int, bytes]`,key = `page_id`,value = 最新 4 KB 字节),由 `storage.mark_dirty(page_id)` 跟踪;`storage.flush()` 在事务期外按 WP03 既定的"临时文件 + fsync + rename"原子策略写,事务期内由 `TransactionManager.commit` 触发"先 WAL fsync → 再把 `_pending_writes` 刷到 `.db` + 临时文件 + fsync + rename(走 WP03 既定 `Atomic flush with temporary file` 路径)→ 再 `wal_truncate(begin_lsn)`",`TransactionManager.rollback` 触发"清空 `_pending_writes` → 撤销 catalog / index 元数据注册表内存改动 → `wal_truncate(begin_lsn)`";`storage.iter_rows` / `read_row` / `iter_index_pages` 读路径同时穿透"已落盘 page"和"事务脏缓冲",返回"未落盘但已写入事务"的最新 row image,实现 read-your-own-writes。
- 在 `tinydb.storage` 内新增 WAL 持久化原语(不解析 record 语义、不维护事务状态、不持有 `Transaction` 引用):`wal_append(record_bytes) -> LSN`(按 4 KB 帧写入 `<db_path>.wal` 末尾,`fsync` 之后返回该记录的 LSN)、`wal_truncate(lsn) -> None`(把 `<db_path>.wal` 截断到 `lsn` 之前)、`wal_iter_from(lsn) -> Iterator[bytes]`(在 `recover()` 时从 `<db_path>.wal` 头开始按帧顺序回放未被截断的 record,CRC32 校验失败抛 `WALCorruptError`);`storage` 仍不导入 `parser` / `catalog` / `executor` / `index` / `transaction` / `cli` / `Database` / 包根。
- `tinydb.executor` 在 INSERT / UPDATE / DELETE / `CREATE INDEX` / `DROP INDEX` 入口处接入 `TransactionManager`:每条写语句在 `Database.execute` 进入 executor 之前先经 `txn_manager.current_or_begin()` 取得"当前 active transaction"(若无 active 事务,executor 视为 autocommit 隐式事务,语句结束即 commit);写语句的执行顺序改为"对受影响的行 / catalog / index 计算写集 → `wal_append` 一条 `InsertRecord` / `UpdateRecord` / `DeleteRecord` / `CreateIndexRecord` / `DropIndexRecord` + `fsync` → 在事务脏缓冲内 apply 该写集(由 `storage.append_row` / `update_row` / `delete_row` / 索引页分配路径走 `_pending_writes`)→ 返回 `QueryResult(columns=(), rows=(), affected_rows=N)`;autocommit 隐式事务在 `executor` 写语句返回后立即 `commit`(commit 与 `wal_truncate` 仍走 `TransactionManager`);显式 `BEGIN` / `COMMIT` / `ROLLBACK` 由用户调用 `Database.execute` 触发。
- `SELECT` 在事务内的执行路径:在 `txn_manager.current_or_begin()` 取得当前事务(autocommit 也算 active 隐式事务)后,走 WP04 / WP05 既定的 access-path 选择子层(WP05 的索引路径继续生效),但 `storage.iter_rows` / `read_row` / `index.search` / `index.range` 在事务 `Active` 期内合并"已落盘 page bytes + 事务脏缓冲"两层,返回"事务内可见的 row image 与 rowid 集合";在事务外的 autocommit SELECT 行为与 WP05 完全一致(无脏缓冲,只读已落盘 page)。`SELECT` 自身不追加 WAL 记录,`affected_rows = 0`,`.db` 文件字节在事务外不变,在事务内被该事务尚未 commit 的脏缓冲暂存但对磁盘无影响。
- `BEGIN` / `COMMIT` / `ROLLBACK` 三个 top-level 语句进入合法语句集合:parser 识别 `BEGIN` / `COMMIT` / `ROLLBACK` 三个关键字,AST 层新增 `BeginStatement` / `CommitStatement` / `RollbackStatement` 三个 frozen positioned 节点;`BEGIN` 把事务状态从 `Idle` 推到 `Active`,在 WAL 写一条 `BeginRecord` + `fsync`;`COMMIT` 在事务 `Active` 时由 `TransactionManager.commit(tx)` 触发"对 `tx.write_set` 内每条 `*Record` apply 到 catalog / storage / index 的最终持久化路径 → `storage.flush` 走 WAL 后顺序(WAL 已经在每条 *Record append 时 fsync,commit 阶段只 flush 落盘 + truncate)→ `wal_append(CommitRecord)` + `fsync` → `wal_truncate(begin_lsn)`,把事务状态推到 `Committed`";`ROLLBACK` 在事务 `Active` 时由 `TransactionManager.rollback(tx)` 触发"清空 `_pending_writes` → 撤销 catalog / index 注册表内存改动 → `wal_append(AbortRecord)` + `fsync` → `wal_truncate(begin_lsn)`,把事务状态推到 `Aborted`,`Aborted` 之后必须允许再次 `BEGIN` 开启新事务";`BEGIN` 在事务 `Active` 时抛 `TransactionStateError`;`COMMIT` / `ROLLBACK` 在事务 `Idle` 时抛 `TransactionStateError`;`COMMIT` / `ROLLBACK` 成功路径返回 `QueryResult(columns=(), rows=(), affected_rows=0)`。
- `Database.open(path)` 启动时调 `TransactionManager.recover()`:在已经 `open` 的 storage 之上,用 `storage.wal_iter_from(0)` 顺序读取 `<db_path>.wal` 的每一帧,按 `tx_id` 分组,识别每条事务的 `BeginRecord` 起点;对每条 `BeginRecord` 后未遇到 `CommitRecord` 的事务(无论是否遇到 `AbortRecord` 或中途 WAL 截断)统一视为"未提交事务",对该事务的 `*Record` 反向 apply 到 catalog / storage / index 内存状态(`recover()` 完成后 `wal_truncate(0)`);对 `CommitRecord` 已经写入但 page bytes 尚未落盘的事务(进程在 commit 阶段崩溃)按"redo"重做:在 `recover()` 阶段读取 `*Record` 后 apply 到 storage `.db` 文件 + `storage.flush` + `wal_truncate(commit_lsn)`;空 WAL / 缺失 WAL 文件 / 截断 WAL 的兼容路径(WAL 不存在时直接跳过 `recover()`;WAL 存在但 CRC 失败时 `WALCorruptError` → `StorageError` 翻译路径,沿用 WP03 既定的 corrupt 拒绝契约)。
- `Database.execute(sql)` 错误映射扩展:`_EXECUTOR_ERROR_MAP` 新增 `TransactionStateError → StateError`(无 active 事务时调用 `COMMIT` / `ROLLBACK` 或 active 事务时调用 `BEGIN`)、`TransactionConflictError → StateError`(WAL fsync 失败 / page 写入冲突 / 不支持的并发场景);`SQLDiagnostic`(BEGIN / COMMIT / ROLLBACK 语法错误)→ `InputError`;`_map_unsupported_statement` 移除 `BEGIN` / `COMMIT` / `ROLLBACK` 三条;`__cause__` 始终保留。`BEGIN` / `COMMIT` / `ROLLBACK` 不再是 `UnsupportedOperationError`;SELECT 在事务内继续返回 `QueryResult`。
- 边界与依赖方向更新:`tinydb.parser` 仍仅依赖 Python 标准库,不导入 `executor` / `catalog` / `storage` / `index` / `transaction` / `cli` / `Database`,词法层识别 `BEGIN` / `COMMIT` / `ROLLBACK` 关键字,AST 层新增三个 frozen positioned 节点;`tinydb.catalog` 仍不导入 `parser` / `storage` / `executor` / `index` / `transaction` / `cli` / `Database`;`tinydb.storage` 在 WP05 既定的索引页 API 之上新增 `wal_append` / `wal_truncate` / `wal_iter_from` + `_pending_writes` 脏缓冲 + `mark_dirty` / `read_through_pending` 抽象,仍不导入 `parser` / `catalog` / `executor` / `index` / `transaction` / `cli` / `Database`;`tinydb.index` 仍不导入 `parser` / `catalog` / `storage` / `executor` / `transaction` / `cli` / `Database` / 包根(WAL 由 storage 提供,index 只通过 storage 的 page IO 协议写字节,不接触 WAL);`tinydb.executor` 在 WP05 既定的"may import parser, catalog, storage, index, errors"基础上新增 `import tinydb.transaction`,transaction 仍在 storage / index / executor 的下游;`tinydb.database` 在 WP05 既定的错误翻译表与 supported statements 集合基础上新增 `BEGIN` / `COMMIT` / `ROLLBACK` 三个合法入口、`recover()` 启动钩子、`current_or_begin` 事务获取,以及 `_map_unsupported_statement` 移除三条;`tinydb.cli` 仍仅依赖包根 `Database`,不在本 change 落地(WP07)。
- 公共 API 与 zero-runtime-dependency 不变:`Database` / `QueryResult` / `TinyDBError` 公共面不动;`BEGIN` / `COMMIT` / `ROLLBACK` / 事务内 `SELECT` / 事务内 INSERT / UPDATE / DELETE / `CREATE INDEX` / `DROP INDEX` 在调用方只表现为"新合法语句 + 已落盘 / 未落盘状态对调用方透明";`tinydb.transaction` 模块与其 `Transaction` / `TransactionManager` / `TransactionState` / `TransactionStateError` / `TransactionConflictError` / WAL frame / `WALCorruptError` 等类型不进入包根公共导出;Python 依赖仍为零三方;`.db` 文件 + `<db_path>.wal` 是数据库文件的全部持久化面。
- 文件 / 页面演进:WP03 / WP05 既定的 file header magic `TINYDB\x00\x01` 与 `version=1` 不变;`<db_path>.wal` 是新引入的 WAL 文件,与 `.db` 共存;WAL frame header magic `WP06\x00\x01\x00\x00` 仅出现在 `<db_path>.wal` 帧头,`.db` 文件本身不引入新 magic、不引入新版本号;`Database.open` 兼容打开旧 WP03 / WP04 / WP05 `.db` 文件(在 `<db_path>.wal` 不存在时自动跳过 `recover()`,行为与 WP05 一致);`recover()` 完成后调用 `wal_truncate(0)`,保证 reopen 后 `<db_path>.wal` 为空或仅含待清理日志。
- 新增 / 扩展测试:`tests/test_transaction_manager.py`(`begin` / `commit` / `rollback` 状态机 / `BEGIN` 在 active 时抛 `TransactionStateError` / `COMMIT` / `ROLLBACK` 在 idle 时抛 `TransactionStateError` / 多次 `BEGIN ... COMMIT ... BEGIN ... COMMIT` 串行 / `Aborted` 后允许再次 `BEGIN`);`tests/test_wal_format.py`(WAL frame header 字段 / append + fsync + truncate / `wal_iter_from` 顺序回放 / frame CRC 校验失败抛 `WALCorruptError` → `StorageError` 翻译路径);`tests/test_transaction_commit.py` + `tests/test_transaction_rollback.py`(事务内 `INSERT` / `UPDATE` / `DELETE` + `CREATE INDEX` / `DROP INDEX` 在 commit 之前对 `.db` 不可见、commit 之后可见;事务内 `ROLLBACK` 后 `.db` 与 WAL 同时回滚到 begin 之前;`SELECT` 在事务内 read-your-own-writes;`SELECT` 在事务外读已落盘数据;autocommit 隐式事务在写语句结束后立即 commit);`tests/test_transaction_recovery.py`(`Database.open` 时 `recover()` 把未提交事务的 InsertRecord / UpdateRecord / DeleteRecord / CreateIndexRecord / DropIndexRecord 反向 apply、truncate WAL;commit 阶段崩溃的 redo 路径;空 WAL / 缺失 WAL 文件 / 截断 WAL 的兼容路径);`tests/test_database_execute_pipeline.py`(INSERT / UPDATE / DELETE / `CREATE INDEX` / `DROP INDEX` autocommit 隐式事务与显式 `BEGIN ... COMMIT` / `BEGIN ... ROLLBACK` 的 `QueryResult` 行为;`SELECT` 在事务内 / 事务外返回合法 `QueryResult`);扩展 `tests/test_module_boundaries.py`,断言 `tinydb.transaction` 不导入 `parser` / `catalog` / `storage` / `executor` / `index` / `cli` / `Database` / 包根(只导入 Python 标准库 + 自身类型),`tinydb.executor` 现在导入 `tinydb.transaction`,`tinydb.storage` 仍不导入 `transaction`;扩展 `tests/test_api_contract.py`,断言 `db.execute("BEGIN")` / `"COMMIT"` / `"ROLLBACK"` 返回 `QueryResult(columns=(), rows=(), affected_rows=0)`,`SELECT` 在事务内返回合法 `QueryResult`;扩展 `tests/test_documentation.py`,断言 `README.md` / `docs/architecture.md` 描述 `tinydb.transaction` 边界、WAL、recovery、当前可达能力(`BEGIN` / `COMMIT` / `ROLLBACK` + 事务内 DML + read-your-own-writes),继续明确不可达能力清单。

**Non-Goals:**

- 不实现并发控制 / 文件锁 / 多进程 / 多线程安全(留给后续 change);`Database` 实例在同一进程内单线程访问,事务隔离等级固定为"single writer + read-your-own-writes",无 MVCC,无 read uncommitted 之外的隔离级别。
- 不实现 SAVEPOINT / 嵌套事务 / 分布式事务;`BEGIN` 不接受任何参数 / 子句,`COMMIT` / `ROLLBACK` 不接受 `WORK` / `AND CHAIN` / `AND NO CHAIN` 等同义关键字;`Aborted` 之后只允许再次 `BEGIN` 开启新事务。
- 不实现 DDL 事务化(`CREATE TABLE` / `DROP TABLE` 在事务内 + ROLLBACK 后行为留给后续 change,WP06 阶段 `CREATE TABLE` / `DROP TABLE` 仍走 autocommit 隐式事务);DDL 不写入 `BeginRecord` / `CommitRecord` / `AbortRecord`,但 executor 在 autocommit 路径上仍调 `txn_manager.current_or_begin()` + 写语句结束立即 commit(语义上 DDL 仍在事务内 commit,只是不接受显式 `BEGIN ... COMMIT` 包裹)。
- 不实现 CLI / REPL(留给 WP07);不实现 `ALTER TABLE` / 视图 / 触发器 / 外键 / `JOIN` / 子查询 / `INSERT INTO ... SELECT` / 参数化语句 / 多语句批量。
- 不修改 catalog 既有 `validate_insert` / `validate_update` 入口;不修改 parser / executor 既有 SELECT / WHERE / ORDER BY / LIMIT / OFFSET / GROUP BY / 聚合子句语义;不引入新 storage API 给 data page / index page 路径(`storage.iter_rows` / `append_row` / `update_row` / `delete_row` / `iter_index_pages` / `read_index_page` / `write_index_page` 接口不变,只追加 `wal_*` 与 `_pending_writes` 抽象)。
- 不修改 `Database` 公共 API 形态与 zero-runtime-dependency;`BEGIN` / `COMMIT` / `ROLLBACK` / 事务内 DML / 事务内 `SELECT` 走索引路径时对外仍表现为相同语句形态 + 相同 `QueryResult` 形状,事务状态 / WAL / recovery 对调用方不可见。
- 不实现 WAL 文件预分配 / checkpoint / log shipping;WAL 在 `COMMIT` 成功后立即 truncate 到 `begin_lsn`,`recover()` 完成后 truncate 到 0,简化"已落盘 page 不再保留日志"语义。
- 不实现 UNIQUE 索引(WP05 阶段索引不强制唯一);不实现多列(组合)索引 / 表达式索引 / 函数索引 / 索引提示 / 索引统计与代价估算;access-path 选择子层按 WP05 硬编码规则匹配,不引入代价模型。

## Decisions

### 1. 事务模块结构与状态机

`tinydb.transaction` 模块由四个不可变值对象 + 一个协调器组成:

- `TransactionState` 枚举:`Idle` / `Active` / `Committed` / `Aborted`。
- `Transaction(tx_id: int, state: TransactionState, start_lsn: int, write_set: Tuple[bytes, ...], read_snapshot: Optional[Any], page_dirtied: FrozenSet[int], is_explicit: bool)` frozen dataclass;`write_set` 是 `BeginRecord` 之后、`CommitRecord` / `AbortRecord` 之前的所有 `*Record.bytes` 列表(便于 `commit` 阶段统一 apply 与 `rollback` 阶段按顺序反向 apply);`page_dirtied` 是本事务内已 `mark_dirty` 的 page id 集合,便于 `rollback` 阶段精确清空 `_pending_writes` 中属于本事务的条目;`is_explicit` 是 `True` 当事务由 `TransactionManager.begin()`(显式 `BEGIN` 语句)开启,`False` 当事务由 `TransactionManager.current_or_begin(is_explicit=False)`(executor 的 autocommit 入口)开启;当 `current_or_begin` 在 `_state == Active` 时返回现有事务,该事务的 `is_explicit` 原样保留。
- `WALFrame(magic: bytes, page_size: int, lsn: int, tx_id: int, prev_lsn: int, body_length: int, body_crc32: int, body: bytes)` frozen dataclass;`encode()` 序列化为 64 字节头 + body + 填充到 4 KB;`decode(frame_bytes) -> WALFrame` 反序列化(CRC 校验失败抛 `WALCorruptError`)。
- `TransactionManager` 持有 `self._storage` 引用(`Database.open` 时注入)、`self._state: TransactionState` / `self._current_tx: Optional[Transaction]` / `self._next_tx_id: int` / `self._catalog_ref: Optional[Catalog]` / `self._index_registry_ref: Optional[IndexRegistry]`(由 `Database` 在 open / 装配时注入);`TransactionManager` 不直接修改 catalog / index 对象,通过 `Database` 提供的回调 / 引用反向 apply。
- 接口:
  - `begin() -> Transaction`:在 `_state == Idle` 时把状态推到 `Active`,分配新 `tx_id`,调 `storage.wal_append(BeginRecord.encode(tx_id, start_lsn=wal_append 返回的 LSN))` + `fsync`;返回新 `Transaction` 实例。
  - `current_or_begin(is_explicit: bool = False) -> Transaction`:若 `_state == Active` 返回 `_current_tx`(保留现有事务的 `is_explicit` 不变);若 `_state == Idle` / `Committed` / `Aborted` 调 `begin()`(返回的 `Transaction.is_explicit = is_explicit`;允许 `Aborted` 之后再次 `BEGIN` 开启新事务)。`executor` 入口处统一调 `current_or_begin(is_explicit=False)` 取得 autocommit 隐式事务;显式 `BEGIN` 由 `Database.execute("BEGIN")` 调 `begin()`(等价于 `current_or_begin(is_explicit=True)`);autocommit 隐式事务在写语句结束 / 异常路径由 `executor` 调 `commit` / `rollback`。
  - `commit(tx: Transaction) -> None`:在 `_state == Active` 与 `tx is _current_tx` 时按"对 `tx.write_set` 内每条 `*Record` apply 到 catalog / storage / index 的最终持久化路径(注意:`*Record` 在写语句执行时已 apply 到事务脏缓冲,commit 阶段只需把脏缓冲刷到 `.db` + 落盘)→ 调 `storage.flush()` 走 WP03 既定临时文件 + fsync + rename → 调 `storage.wal_append(CommitRecord.encode(tx_id, commit_lsn))` + fsync → 调 `storage.wal_truncate(tx.start_lsn)`"完成 commit,把状态推到 `Committed`。
  - `rollback(tx: Transaction) -> None`:在 `_state == Active` 与 `tx is _current_tx` 时按"对 `tx.write_set` 内每条 `*Record` 反向 apply 到 catalog / storage / index 内存状态(从最新 `*Record` 到最早倒序 undo)→ 清空 `_pending_writes` 中属于 `tx.page_dirtied` 的条目 → 调 `storage.wal_append(AbortRecord.encode(tx_id, abort_lsn))` + fsync → 调 `storage.wal_truncate(tx.start_lsn)`"完成 rollback,把状态推到 `Aborted`。
  - `recover() -> None`:在 `Database.open` 启动时调,详见 Decision 6。

替代方案:用 Python `threading.Lock` 在 `TransactionManager` 入口处加锁以支持多线程。会引入线程安全复杂度,但与本阶段"single process, single thread"假设不符,故不采用。另一个替代方案:让 `Transaction` 是可变对象,在写语句执行时直接 append 到 `tx.write_set` 而非 immutable update。可变对象与 WP01 既定的"frozen positioned AST"风格不符,会引入并发访问的隐式状态,故不采用。

### 2. WAL 文件格式与帧布局

`<db_path>.wal` 是新引入的单文件 append-only 日志,与 `.db` 文件共存于同一目录,文件名约定为 `<db_path>.wal`(如 `db.db` 对应 `db.db.wal`)。文件由若干 4 KB 帧组成,每帧结构:

```
+----------------+----------------+----------------+----------------+
| magic (16 B)   | page_size (4B) | lsn (8B)       | tx_id (8B)     |
| "WP06\x00\x01\x00\x00" | 4096 (LE u32) |  | (LE u64)       | (LE u64)       |
+----------------+----------------+----------------+----------------+
| prev_lsn (8B)  | body_length(2B)| body_crc32(4B) | _pad (20B)     |
| (LE u64)       | (LE u16)       | (CRC-32 LE)    | (zero)         |
+----------------+----------------+----------------+----------------+
|                              body (body_length B)                  |
|  BeginRecord / InsertRecord / UpdateRecord / DeleteRecord /        |
|  CreateIndexRecord / DropIndexRecord / CommitRecord / AbortRecord  |
+-------------------------------------------------------------------+
|                       padding (\x00 to 4 KB)                       |
+-------------------------------------------------------------------+
```

frame header 固定 64 字节;body 长度 ≤ `(4096 - 64) = 4032` 字节(WP06 阶段单条 `*Record` body 远小于该上限,留余量便于扩展);body 之后填充 `\x00` 至 4 KB 边界。`body_crc32` 是 frame body 的 CRC-32(`zlib.crc32(body) & 0xffffffff`),`storage.wal_iter_from(lsn)` 在回放时校验,失败抛 `WALCorruptError`(继承 `Exception`,不继承 `TinyDBError`,由 `Database` 翻译为公共 `StorageError`,沿用 WP03 既定 `CorruptDatabaseError` → `StorageError` 翻译模式)。

WAL 记录的二进制编码:`BeginRecord = (tx_id: u64, start_lsn: u64)`;`InsertRecord = (tx_id: u64, table_name_len: u16, table_name: bytes, rowid: u64, row_bytes: bytes)`;`UpdateRecord = (tx_id: u64, table_name_len: u16, table_name: bytes, rowid: u64, old_row_bytes: bytes, new_row_bytes: bytes)`;`DeleteRecord = (tx_id: u64, table_name_len: u16, table_name: bytes, rowid: u64, deleted_row_bytes: bytes)`;`CreateIndexRecord = (tx_id: u64, index_name_len: u16, index_name: bytes, table_name_len: u16, table_name: bytes, column_name_len: u16, column_name: bytes, column_type_token: u8, root_index_metadata_page_id: u32)`;`DropIndexRecord = (tx_id: u64, index_name_len: u16, index_name: bytes, root_index_metadata_page_id: u32)`;`CommitRecord = (tx_id: u64, commit_lsn: u64)`;`AbortRecord = (tx_id: u64, abort_lsn: u64)`。所有 `*Record` 编码由 `tinydb.transaction` 内的 `RecordEncoder` / `RecordDecoder` 工具函数统一序列化 / 反序列化,`storage` 不解析 record 语义。

LSN 是 frame 在 WAL 中的偏移量(以 4 KB 帧为单位,起始 LSN = 0,每 `wal_append` 一条返回的 LSN 自增 1);`wal_truncate(lsn)` 把 `<db_path>.wal` 截断到 `lsn * 4096` 字节(即保留前 `lsn` 个 4 KB 帧,丢弃后续帧),用于 COMMIT / ROLLBACK / recover 完成后清理已落盘事务的日志。

替代方案:让 WAL 是变长记录 + 文件末尾 4 KB 对齐(每条 record 单独 append,record 之间无 padding,文件整体 4 KB 对齐)。会让 `wal_iter_from(lsn)` 的回放逻辑变复杂(需要按"记录边界"解析,且每条 record 需要 length prefix);与"4 KB 帧固定布局 + 简单 seek + 简单 CRC 校验"相比,实现与测试复杂度更高,故不采用。另一个替代方案:用 `<db_path>.wal-shm` + `<db_path>.wal` 双文件(WAL + shared memory 模式,与 PostgreSQL / SQLite WAL 模式对齐)。会增加共享内存文件管理复杂度,与本阶段"单文件 + 简单 fsync"目标不符,故不采用。

### 3. Commit / Rollback 协议与落盘顺序

`TransactionManager.commit(tx)` 的固定顺序:

1. **校验状态**:`assert _state == Active and tx is _current_tx`,否则抛 `TransactionStateError`。
2. **应用写集到存储层(若尚未)**:在 WP06 阶段,写语句在执行时已通过 `storage.append_row` / `update_row` / `delete_row` / 索引页分配路径把 `*Record` apply 到事务脏缓冲(`_pending_writes`);commit 阶段只需把脏缓冲刷到 `.db`。
3. **落盘脏缓冲**:
   a. 把 `_pending_writes` 内的 page bytes 写入临时文件(每个 page 一个临时文件,或在内存中聚合为单临时文件);选择"在内存中聚合为单临时文件"以减少 I/O。
   b. `fsync` 临时文件。
   c. 把临时文件 rename 到 `.db`(走 WP03 既定"临时文件 + fsync + rename"原子策略,即 `storage.flush()`)。
4. **追加 CommitRecord**:`wal_append(CommitRecord.encode(tx_id, commit_lsn))` + `fsync`。
5. **截断 WAL**:`wal_truncate(tx.start_lsn)`,保留前 `start_lsn` 个 4 KB 帧(在 autocommit 路径上 `start_lsn` = `begin_lsn`;在显式事务路径上保留 `BeginRecord` 之前的帧,丢弃本事务所有 `*Record` 与 `CommitRecord`)。
6. **清理状态**:`_current_tx = None`,`_state = Committed`,清空 `_pending_writes`(因为已经落盘);`catalog` / `index` 的内存改动已被事务期内的 write apply 持久化,无需再次写入。

`TransactionManager.rollback(tx)` 的固定顺序:

1. **校验状态**:`assert _state == Active and tx is _current_tx`,否则抛 `TransactionStateError`。
2. **反向应用写集**:对 `tx.write_set` 从最新到最早倒序遍历,每条 `*Record` 反向 apply:
   - `InsertRecord` → `storage.delete_row(table_name, rowid)`(在脏缓冲上);
   - `UpdateRecord` → `storage.update_row(table_name, rowid, old_row_bytes)`;
   - `DeleteRecord` → `storage.append_row(table_name, deleted_row_bytes)`(复用 rowid 不可行,故在 rollback 阶段 `DeleteRecord` 反向 apply 为"重新插入被删除行",rowid 由 storage 重新分配;若需要严格保持 rowid 一致,则 `DeleteRecord` 改为 tombstone 复活而非 re-append,WP06 阶段接受"re-append + 重新分配 rowid",文档明示该语义);
   - `CreateIndexRecord` → `Index.drop()`(释放 B-tree 所有 page) + `IndexRegistry.drop_index(index_name)`;
   - `DropIndexRecord` → `IndexRegistry.register_index(...)` 重建索引(从 `storage.iter_rows` 重建 B-tree,沿用 WP05 `Index.build` 路径);
   - 任何反向 apply 失败抛 `TransactionConflictError`。
3. **清空事务脏缓冲**:`storage.clear_pending_writes(tx.page_dirtied)`,只清空本事务 dirty 的 page。
4. **追加 AbortRecord**:`wal_append(AbortRecord.encode(tx_id, abort_lsn))` + `fsync`(AbortRecord 本身落盘,便于 `recover()` 阶段识别"已 ROLLBACK 但 WAL 仍残留 AbortRecord"的事务,与"未遇到 CommitRecord / AbortRecord"统一视为未提交)。
5. **截断 WAL**:`wal_truncate(tx.start_lsn)`。
6. **清理状态**:`_current_tx = None`,`_state = Aborted`,清空 `tx.write_set` / `tx.page_dirtied`。

替代方案:用 shadow paging 替代 WAL。会让 `Database.open` 需要在 `.db` 旁维护 `.db-shadow` 文件,实现复杂度高,与 WP03 既定"单文件 `.db` + 临时文件 + rename"框架不符,故不采用。另一个替代方案:让 commit 阶段一次性把整张受影响的 table 的所有 page 重新写入 `.db` + WAL(把整表 snapshot 写入 WAL)。会让 WAL 帧大小膨胀(可能超过 4 KB 帧上限),与"4 KB 帧固定布局"决策冲突,故不采用。

### 4. Storage 集成:wal_append / wal_truncate / wal_iter_from + _pending_writes

`tinydb.storage` 在 WP05 既定的索引页 API(`allocate_index_pages` / `release_index_pages` / `read_index_page` / `write_index_page`)与 data page API(`append_row` / `update_row` / `delete_row` / `iter_rows` / `read_row` / `unregister_table`)之上,新增:

- `wal_append(record_bytes: bytes) -> LSN`:把 `record_bytes` 编码为 4 KB WAL 帧(`WALFrame.encode(record_bytes, lsn=self._next_lsn, tx_id=...)` 需由调用方提供 tx_id,本接口只负责"已知 record_bytes → 写入帧"层;`TransactionManager` 在调用 `wal_append` 前先把 `tx_id` / `lsn` 写入 frame header),追加到 `<db_path>.wal` 末尾,`fsync` 之后返回 LSN(自增)。
- `wal_truncate(lsn: int) -> None`:把 `<db_path>.wal` 截断到 `lsn * 4096` 字节(若 `lsn = 0` 则截断到 0 字节,即清空 WAL);先 `fsync` 再 truncate,保证截断后文件状态可被 reopen 正确读取。
- `wal_iter_from(lsn: int) -> Iterator[bytes]`:从 `<db_path>.wal` 的 `lsn * 4096` 字节处开始按帧顺序回放,每帧 decode 出 body(`WALFrame.decode` 内 CRC 校验失败抛 `WALCorruptError`),yield `body`;遇 EOF 或 CRC 错误时停止;在 `recover()` 阶段由 `TransactionManager` 调。
- `mark_dirty(page_id: int, page_bytes: bytes) -> None`:在事务 `Active` 期内被 `append_row` / `update_row` / `delete_row` / 索引页分配路径调,把最新 page bytes 写入 `_pending_writes[page_id]`,记录到 `tx.page_dirtied`;在事务期外(`_state == Idle`)由 storage 仍按 WP03 既定"直接修改 page cache + 标记 dirty"路径(不写入 `_pending_writes`,因为事务外无需缓冲)。
- `read_through_pending(page_id: int) -> Optional[bytes]`:在事务 `Active` 期内被 `read_row` / `iter_rows` / `read_index_page` 等读路径调,先查 `_pending_writes[page_id]`,若有则返回该 bytes(覆盖已落盘 page 的旧 bytes);否则返回 `None`(让 caller 走 WP05 既定"从 page cache 读已落盘 bytes"路径)。
- `clear_pending_writes(page_ids: Set[int]) -> None`:被 `rollback` 调,从 `_pending_writes` 删除属于 `page_ids` 的条目;不影响 page cache 中已落盘 bytes(只清空事务脏缓冲)。
- `flush()`:在事务期外按 WP03 既定"临时文件 + fsync + rename"原子策略写;在事务期内由 `TransactionManager.commit` 显式调(走 storage 的"提交脏缓冲到临时文件"路径,与 WP03 `flush` 共享"临时文件 + fsync + rename"三步)。

storage 仍不导入 `parser` / `catalog` / `executor` / `index` / `transaction` / `cli` / `Database` / 包根。`WALCorruptError` 是 storage 内部异常,继承 `Exception` 不继承 `TinyDBError`,由 `Database._map_internal_errors` 翻译为公共 `StorageError`(沿用 WP03 `CorruptDatabaseError` → `StorageError` 翻译模式)。

替代方案:让 `wal_append` 同时接受 `tx_id` 与 `record_bytes`(由 storage 内部拼 frame header)。会让 storage 知道 `tx_id` 字段语义,与"storage 不解析 record 语义"边界冲突,故不采用;采用"`TransactionManager` 拼 frame header + storage 只做"已知 frame_bytes → 写入 + fsync""的两层设计。

### 5. Executor 集成:autocommit 隐式事务 + 显式 BEGIN ... COMMIT / ROLLBACK

`tinydb.executor` 在 WP05 既定的 `execute_insert` / `execute_update` / `execute_delete` / `execute_create_index` / `execute_drop_index` 入口处,加一层事务包装:

```python
def execute_insert(database, statement):
    tx = database._txn_manager.current_or_begin()  # autocommit 隐式事务 or 显式事务
    try:
        # 1. catalog validate_insert ...
        # 2. storage.append_row ... → 拿到新 rowid
        # 3. txn_manager.wal_append(InsertRecord.encode(tx.tx_id, table_name, rowid, row_bytes))
        #    → fsync (在 wal_append 内部)
        # 4. 对每个已注册 index: index.insert(value, rowid) → 内部走 storage.mark_dirty
        # 5. 返回 QueryResult(columns=(), rows=(), affected_rows=1)
        result = QueryResult((), (), 1)
    except (StorageError, IndexMaintenanceError, ...) as exc:
        if tx.state == TransactionState.Active and not tx.is_explicit:
            txn_manager.rollback(tx)
        raise
    if not tx.is_explicit:
        txn_manager.commit(tx)  # autocommit: 立即 commit
    return result
```

关键设计点:

- `current_or_begin()` 是入口统一入口,autocommit 隐式事务(`tx.is_explicit = False`)与显式 `BEGIN ... COMMIT` / `BEGIN ... ROLLBACK` 事务(`tx.is_explicit = True`)在 executor 内部处理逻辑完全相同;唯一区别是 autocommit 在写语句返回后立即 `commit`,显式事务由用户调 `Database.execute("COMMIT")` / `"ROLLBACK"` 触发 commit / rollback。
- `execute_begin` / `execute_commit` / `execute_rollback` 三个新 handler:
  - `execute_begin(database, statement)`:在 `txn_manager._state == Idle` 时调 `txn_manager.begin()`(返回的 `Transaction.is_explicit = True`);在 `_state == Active` 时抛 `TransactionStateError`(由 `_EXECUTOR_ERROR_MAP` 翻译为 `StateError`);成功路径返回 `QueryResult((), (), 0)`。
  - `execute_commit(database, statement)`:在 `_state == Active` 时调 `txn_manager.commit(_current_tx)`;在 `_state != Active` 时抛 `TransactionStateError`;成功路径返回 `QueryResult((), (), 0)`。
  - `execute_rollback(database, statement)`:在 `_state == Active` 时调 `txn_manager.rollback(_current_tx)`;在 `_state != Active` 时抛 `TransactionStateError`;成功路径返回 `QueryResult((), (), 0)`。
- `execute_select` 在事务内:走 WP04 / WP05 既定 access-path 选择子层 + `storage.iter_rows` / `read_row` / `index.search` / `index.range` 合并"已落盘 page bytes + 事务脏缓冲"两层;SELECT 自身不追加 WAL 记录,`affected_rows = 0`。
- `execute_create_table` / `execute_drop_table` 在事务期内的行为:WP06 阶段 DDL 不接受显式 `BEGIN ... COMMIT` 包裹(autocommit 路径),`execute_create_table` / `execute_drop_table` 仍走 autocommit 隐式事务,`create_table` 调 `txn_manager.current_or_begin()` + 写语句结束立即 commit(因为 autocommit)。

替代方案:让 `executor` 持有 `TransactionManager` 实例并在所有入口处统一 wrap(装饰器模式)。会引入额外的间接层,与"executor 入口处显式调 `current_or_begin()`"的可读性相比开销更大,故不采用。

### 6. Recovery:Database.open 启动钩子

`Database.open(path)` 在 `Storage.open(path)` 之后,加载 catalog snapshot 之前,调 `TransactionManager.recover()`:

```python
class TransactionManager:
    def recover(self):
        if not self._storage.wal_exists():
            return  # WAL 缺失,跳过(行为与 WP05 一致)
        for record_bytes in self._storage.wal_iter_from(0):
            record = RecordDecoder.decode(record_bytes)
            if record.kind == "BeginRecord":
                # 开启新 tx_id 分组
                self._pending_recovery[record.tx_id] = {"begin": record, "ops": []}
            elif record.kind in ("InsertRecord", "UpdateRecord", "DeleteRecord",
                                  "CreateIndexRecord", "DropIndexRecord"):
                self._pending_recovery[record.tx_id]["ops"].append(record)
            elif record.kind == "CommitRecord":
                # redo: apply ops 到 storage .db
                for op in self._pending_recovery[record.tx_id]["ops"]:
                    apply_to_storage(op)  # insert/update/delete/create/drop
                self._storage.flush()  # 走 WP03 既定临时文件 + fsync + rename
                self._storage.wal_truncate(record.commit_lsn + 1)
                del self._pending_recovery[record.tx_id]
            elif record.kind == "AbortRecord":
                # 已 ROLLBACK,清空,truncate WAL
                self._storage.wal_truncate(record.abort_lsn + 1)
                del self._pending_recovery[record.tx_id]
        # 处理残留的未提交事务
        for tx_id, group in self._pending_recovery.items():
            if "commit" not in group:
                # 反向 apply ops(undo)
                for op in reversed(group["ops"]):
                    reverse_apply(op)
                # 清空脏缓冲(若 reopen 时 storage 已有 _pending_writes 残留)
                self._storage.clear_all_pending_writes()
        # 截断 WAL 到 0
        self._storage.wal_truncate(0)
```

关键设计点:

- `recover()` 在 `Database.open` 时一次性调,语义为"把数据库恢复到最近一次 commit 之后的状态":对 `CommitRecord` 已写入但 page bytes 未落盘的事务按 redo 重做;对 `BeginRecord` 之后未遇到 `CommitRecord` / `AbortRecord` 的事务按 undo 反向 apply;对 `AbortRecord` 已写入的事务 truncate WAL(因为 ROLLBACK 已经把事务脏缓冲清空,无需反向 apply);最终 `wal_truncate(0)` 保证 reopen 后 WAL 为空。
- `recover()` 不调 `wal_append`(`AbortRecord` / `CommitRecord` 已经在原始事务路径上 append,recover 阶段不重新写),只调 `wal_truncate`。
- 空 WAL / 缺失 WAL 文件 / 截断 WAL 的兼容路径:`wal_exists()` 返回 `False` 时直接跳过 `recover()`(行为与 WP05 一致);`wal_iter_from(0)` 在 WAL 长度不是 4 KB 整数倍时按"已截断"处理(只回放完整的 4 KB 帧,丢弃尾部不完整字节);CRC 校验失败抛 `WALCorruptError` → `StorageError`,沿用 WP03 `CorruptDatabaseError` → `StorageError` 翻译模式。

替代方案:把 `recover()` 拆为两个阶段(undo 阶段 + redo 阶段),按 ARIES 论文的严格三阶段(no-undo / redo / undo)。会引入 checkpoint + DPT + OAT 等额外数据结构,与本阶段"4 KB 帧 + begin_lsn truncate + redo 简单按 begin/commit 顺序"目标不符,故不采用。

### 7. Parser 增量:BEGIN / COMMIT / ROLLBACK 语法与 AST 节点

`tinydb.parser` 在 WP05 既定的 `CreateIndexStatement` / `DropIndexStatement` 之后,追加三个新 top-level 语句派发:

- `BeginStatement(AstNode)`:无字段(frozen positioned 节点,仅 `span`)。
- `CommitStatement(AstNode)`:无字段。
- `RollbackStatement(AstNode)`:无字段。
- grammar 增量:`statement := ... | begin_stmt | commit_stmt | rollback_stmt`;`begin_stmt := "BEGIN"`;`commit_stmt := "COMMIT"`;`rollback_stmt := "ROLLBACK"`;不接受 `BEGIN TRANSACTION` / `COMMIT WORK` / `ROLLBACK WORK` / `START TRANSACTION` 等同义关键字;不接受任何参数 / 子句;若 `BEGIN` / `COMMIT` / `ROLLBACK` 关键字后跟随额外 token(非分号 / 非 EOF),parser 抛 `SQLDiagnostic(category="syntax")`。
- 三个新节点不进入包根公共导出;沿用 `tinydb.parser` 仅依赖 Python 标准库的边界(继续不导入 `executor` / `catalog` / `storage` / `index` / `transaction` / `cli` / `Database`)。

替代方案:把 `BEGIN` / `COMMIT` / `ROLLBACK` 接受为"control statement"语法节点(与 `CREATE INDEX` / `DROP INDEX` 同款的 `IndexStatement` 节点)。会让语法树语义不统一(control statement 不写 row),且需要额外的 statement_kind 字段;沿用 WP05 既定的"每个 top-level 语句一个独立 AST 节点"模式更简洁,故不采用。

### 8. 错误分类与翻译

`Database.execute(sql)` 在 WP05 已扩展的 `_EXECUTOR_ERROR_MAP` 上,新增两条翻译条目:

- `TransactionStateError → StateError`:在 `BEGIN` 已 active 时收到 `BEGIN` / 在 `COMMIT` / `ROLLBACK` 收到时无 active 事务 / `Aborted` 之后尝试写但未再次 `BEGIN` 的路径(后者由 `executor` 在 autocommit 路径上隐式 `current_or_begin` 处理,实际不会触发,故主要来源是显式 `BEGIN` / `COMMIT` / `ROLLBACK` 错位)。
- `TransactionConflictError → StateError`:WAL fsync 失败 / page 写入冲突(事务期内 storage 写入 page 与已落盘 page 的 page id 冲突,理论上不会出现,因为 `storage.allocate_index_pages` 不会与已落盘 page id 冲突)/ 不支持的并发场景(`Database` 单实例多次 `execute` 之间的状态机异常)。

parser `SQLDiagnostic`(BEGIN / COMMIT / ROLLBACK 语法错误)→ `InputError`,沿用 `_map_parser_errors`。`_map_unsupported_statement` 移除 `BEGIN` / `COMMIT` / `ROLLBACK` 三条(WP05 阶段这三条仍列入 `UnsupportedOperationError`);`ALTER TABLE` 仍列入。`WALCorruptError`(storage 内部异常)→ `StorageError`,沿用 WP03 `CorruptDatabaseError` → `StorageError` 翻译模式。`__cause__` 始终保留。

替代方案:把 `TransactionStateError` 翻译为 `InputError`(因为用户写错了 SQL)。会让 `BEGIN` 重复 / `COMMIT` 无 active 事务等"状态机错误"与"用户输入错误"混为一谈,与 WP02 既定的 `StateError` 用于"invalid database state"语义更贴合,故不采用 `InputError`。

### 9. 边界与依赖方向

- `tinydb.parser`:仅依赖 Python 标准库;不导入 `executor` / `catalog` / `storage` / `index` / `transaction` / `cli` / `Database`;本 change 新增的 `BeginStatement` / `CommitStatement` / `RollbackStatement` AST 节点不进入包根公共导出。
- `tinydb.catalog`:不导入 `parser` / `storage` / `executor` / `index` / `transaction` / `cli` / `Database`;本 change 在 WP05 既有 `IndexDefinition` / `IndexRegistry` 之上不修改。
- `tinydb.storage`:不导入 `parser` / `catalog` / `executor` / `index` / `transaction` / `cli` / `Database`(原 WP03 边界不变);本 change 新增的 `wal_append` / `wal_truncate` / `wal_iter_from` 与 `_pending_writes` / `mark_dirty` / `read_through_pending` / `clear_pending_writes` 抽象不进入包根公共导出;`WALCorruptError` 是 storage 内部异常,不进入包根公共导出。
- `tinydb.index`:仅依赖 Python 标准库;不导入 `parser` / `catalog` / `storage` / `executor` / `transaction` / `cli` / `Database` / 包根;通过 `_IndexPageIO` Protocol 与 `tinydb.storage` 解耦(沿用 WP05 既定设计);本 change 不修改 `Index` 类接口,只让 `Index.insert` / `delete` / `drop` / `build` 在事务 `Active` 期内走 `storage.mark_dirty` 路径。
- `tinydb.transaction`:仅依赖 Python 标准库(`dataclasses` / `enum` / `struct` / `typing` / `zlib`);不导入 `parser` / `catalog` / `storage` / `executor` / `index` / `cli` / `Database` / 包根;持有 `storage` 引用(由 `Database` 在 open 时注入),但通过 `storage` 的公开 API 调,不接触 `storage` 内部 page bytes 布局;`Transaction` / `TransactionManager` / `TransactionState` / `WALFrame` / `RecordEncoder` / `RecordDecoder` / `TransactionStateError` / `TransactionConflictError` 不进入包根公共导出。
- `tinydb.executor`:WP05 阶段 `import tinydb.parser` / `import tinydb.catalog` / `import tinydb.storage` / `import tinydb.index` / `import tinydb.errors`;WP06 阶段新增 `import tinydb.transaction`;更新 architecture 文档 "may import" 清单为 `parser, catalog, storage, index, transaction, errors`;不导入 `tinydb.cli` / `tinydb.database` / 包根。
- `tinydb.database`:WP05 阶段 `import tinydb.parser` / `tinydb.executor` / `tinydb.storage` / `tinydb.errors`;WP06 阶段新增 `import tinydb.transaction`(用于 `recover()` 与 `current_or_begin` 装配);`Database.open` 启动时按顺序调 `Storage.open(path)` → `TransactionManager(storage=..., catalog=..., index_registry=...)` 装配 → `TransactionManager.recover()` → catalog snapshot reload → index registry reload。
- 测试:`tests/test_module_boundaries.py` 在 WP06 阶段新增 `tinydb.transaction` 边界用例(不导入 parser / catalog / storage / executor / index / cli / database / 包根,只导入 Python 标准库 + 自身类型);更新 executor 导入清单断言(`tinydb.transaction` 加入允许列);storage 边界用例不变(仍不导入 `tinydb.transaction`)。

替代方案:让 `tinydb.transaction` 通过 Protocol-style 接口(`_StorageWALIO` / `_StoragePendingWrites`)与 `tinydb.storage` 解耦,运行时由 `Database` 注入。会让 `tinydb.transaction` 与 `tinydb.storage` 之间多一层 Protocol,与 WP05 既定的"storage 直接 import 关系"框架不符;且 `transaction` 持有 storage 引用是"协调器持有依赖对象"的正常模式,不引入反向依赖风险,故不采用 Protocol 解耦。

### 10. 公共 API 与 zero-runtime-dependency 不变

- `Database` / `QueryResult` / `TinyDBError` 公共面不动;`BEGIN` / `COMMIT` / `ROLLBACK` 成功路径返回 `QueryResult(columns=(), rows=(), affected_rows=0)`;`SELECT` / `INSERT` / `UPDATE` / `DELETE` / `CREATE INDEX` / `DROP INDEX` 在事务内仍返回合法 `QueryResult`,`.db` 文件字节在事务外不变。
- 新增内部异常(`TransactionStateError` / `TransactionConflictError` / `WALCorruptError`)继承 `Exception`,不继承 `TinyDBError`,不进入包根公共导出。
- Python 依赖仍为零三方;`tinydb.transaction` 模块与 WAL 帧编码仅使用 Python 标准库(`dataclasses` / `enum` / `struct` / `typing` / `zlib`)。
- `Database.open(path)` 兼容性:旧 WP03 / WP04 / WP05 `.db` 文件可被 WP06 `Database.open` 打开(在 `<db_path>.wal` 不存在时跳过 `recover()`),不引入新 magic、不引入新版本号。

## Risks / Trade-offs

- [WAL 帧 4 KB 对齐会让单条短 record 的磁盘开销变大(每条 1 KB 以下的 record 占用 4 KB 帧)] → 接受该开销(4 KB 帧布局简化 seek + CRC + truncate 实现,与"4 KB data page 布局"一致);后续若需要可在 Decision 2 的"4 KB 帧"约束下追加"record chain"(多帧表达单条 record),留给后续 change。
- [recovery 阶段 redo / undo 的 `*Record` 反向 apply 可能因为 catalog / index 状态在 reopen 时已经处于"已被 WP03 落盘"的状态而失败(例如未提交事务的 InsertRecord 对应的 rowid 在 reopen 时已被 redo 覆盖)] → `recover()` 按 `BeginRecord` → `*Record` 顺序解析,确保同一事务的 `*Record` 顺序 apply;若 `*Record` apply 失败(理论上不应发生,因为 reopen 时 storage 状态是 WP03 / WP04 / WP05 落盘后的状态,不包含未提交事务),抛 `TransactionConflictError` → `StateError`,文档明示该窗口存在,留给后续 WAL checkpoint 整合。
- [事务期内 DDL 行为(`CREATE TABLE` / `DROP TABLE`)不被 explicit transaction 包裹,只走 autocommit] → 文档明示"DDL 暂不支持事务化";若用户在 `BEGIN ... ROLLBACK` 内执行 `CREATE TABLE`,行为是"autocommit 隐式事务立即 commit,`ROLLBACK` 仅回滚 explicit 事务内的 DML 与 index DML",文档明示该语义。
- [`DeleteRecord` 反向 apply 为 re-append(而非 tombstone 复活),会让 rollback 后 rowid 重新分配,违反"rowid 单调递增"承诺] → 文档明示"rollback 后被删除行 rowid 重新分配,与 WP03 既定的 `append_row` 返回单调递增 rowid 承诺冲突",但因为 rollback 是显式用户操作,接受该语义;若需要严格 rowid 一致,可改为 tombstone 复活,留给后续 change。
- [WAL 在 autocommit 隐式事务中每次写语句 commit 都走 `wal_append` + `fsync` + `wal_truncate(begin_lsn)`,性能开销较大] → 接受该开销(autocommit 与"single writer + 串行 fsync"模型一致);后续若需要性能优化可引入 group commit(多事务合并 fsync)或 batched WAL,留给后续 change。
- [storage 的 `_pending_writes` 在事务期内是 in-memory 字典,进程崩溃时未 commit 的事务会丢失 in-memory 状态,但 WAL 中的 `BeginRecord` 仍存在] → `recover()` 在 reopen 时把未 commit 事务的 `*Record` 反向 apply,从"redo 反向 = undo"角度让数据库回到事务开始前的状态,语义上"事务从未发生";文档明示该语义。
- [WAL 文件与 `.db` 文件共存,`<db_path>.wal` 与 `.db` 在用户视角是"两个文件",与 WP03 既定的"单文件 `.db`"承诺有偏差] → 文档明示"WP06 阶段持久化面是 `.db` + `<db_path>.wal` 双文件,WAL 是事务子系统的副作用,不是 sidecar 索引文件",后续若需要"单文件 + WAL"可考虑把 WAL 嵌入 `.db` 末尾(`TINYDB` magic 后追加 WAL section),留给后续 change。
- [storage 与 transaction 通过 `_pending_writes` + `mark_dirty` + `read_through_pending` 解耦,storage 持有事务状态引用(`_active_tx: Optional[Transaction]`)] → 该引用由 `TransactionManager` 在 begin 时注入 / commit / rollback 时清空,storage 不解析 `Transaction` 字段;`tests/test_module_boundaries.py` 仍断言 `tinydb.storage` 不导入 `tinydb.transaction`。
- [事务内 SELECT 的 read-your-own-writes 依赖 `_pending_writes` 在 storage 读路径上穿透,`storage.iter_rows` / `read_row` 必须在事务期内合并"已落盘 page + 脏缓冲"两层] → 在 `storage.iter_rows` / `read_row` 实现上加一层 `read_through_pending` 包装,事务外(无 active transaction)直接走 WP05 既定路径,事务内走"先查 `_pending_writes` 再回退到 page cache"路径;性能开销在"事务内 read 单 row 多了一次 dict 查询",可接受。
- [`Database.open` 在 WAL 存在时调 `recover()`,recover 失败抛 `StorageError`(WALCorruptError),但 storage 已经在 open 状态] → 在 `recover()` 失败时关闭 storage + 重新抛 `StorageError`,让 `Database.open` 的 caller 收到 `StorageError` 时 `.db` 文件状态是"未持有 storage handle",避免 reopen 失败后留下 dangling 资源;该语义在 `tests/test_transaction_recovery.py` 显式覆盖。
- [并发读与单进程顺序写仍受 WP00 Out of Scope 约束] → 同一进程内单线程访问由 buffer pool + FIFO 顺序 flush + WP05 既定的 read-only `iter_rows` / `index.search` 路径共同保证基本安全;`TransactionManager` 在单线程内串行处理 `begin` / `commit` / `rollback`,不引入锁。
- [WAL 帧 CRC 校验失败抛 `WALCorruptError`,但 WAL 文件可能因为磁盘错误 / 进程被 kill -9 而损坏] → `recover()` 阶段遇 CRC 错误立即停止(不再回放后续帧),把已读到的 `BeginRecord` 之后未提交的 `*Record` 反向 apply(基于已成功 decode 的部分),truncate WAL;损坏的 WAL 段被截断,后续 reopen 行为正常;文档明示该语义。

## Migration Plan

本 change 为新增能力,既存 `.db` 文件无需迁移(WP03 / WP04 / WP05 旧文件可被 WP06 storage 打开并视为"无 WAL",跳过 `recover()`,行为与 WP05 一致)。交付顺序:

1. 在 `tinydb.storage` 内新增 `wal_append` / `wal_truncate` / `wal_iter_from` 持久化原语 + `_pending_writes` 事务脏缓冲 + `mark_dirty` / `read_through_pending` / `clear_pending_writes` 抽象;扩展 data page / index page 路径(`append_row` / `update_row` / `delete_row` / 索引页分配)在事务期内走 `_pending_writes`;新增 `WALCorruptError` 内部异常。
2. 在 `tinydb.transaction` 内定义 `TransactionState` / `Transaction` / `WALFrame` / `RecordEncoder` / `RecordDecoder` / `TransactionStateError` / `TransactionConflictError` 不可变值对象;实现 `TransactionManager`(`begin` / `current_or_begin` / `commit` / `rollback` / `recover`)。
3. 在 `tinydb.parser` 内新增 `BeginStatement` / `CommitStatement` / `RollbackStatement` 三个 frozen positioned 节点 + grammar 增量(只接受 `BEGIN` / `COMMIT` / `ROLLBACK` 关键字,不带任何参数 / 子句)。
4. 在 `tinydb.executor` 内:
   - 新增 `execute_begin` / `execute_commit` / `execute_rollback` 三个新 handler,成功路径返回 `QueryResult(columns=(), rows=(), affected_rows=0)`。
   - 在 `execute_insert` / `execute_update` / `execute_delete` / `execute_create_index` / `execute_drop_index` 入口处接入 `current_or_begin` + autocommit 隐式 commit / 异常路径 rollback;写语句执行顺序改为"catalog 校验 → storage append/update/delete → wal_append + fsync → index 维护 → 返回 QueryResult"。
   - 在 `execute_select` 入口处 `current_or_begin` 取得事务(autocommit 也算 active),`storage.iter_rows` / `read_row` / `index.search` / `index.range` 合并"已落盘 page + 脏缓冲"两层。
5. 在 `tinydb.database` 内:`Database.open(path)` 启动时调 `TransactionManager.recover()`(WAL 缺失时跳过);扩展 `_EXECUTOR_ERROR_MAP`(`TransactionStateError` / `TransactionConflictError` / `WALCorruptError` → 公共 `StateError` / `StateError` / `StorageError`)+ `_map_unsupported_statement`(移除 `BEGIN` / `COMMIT` / `ROLLBACK` 三条);顶层语句派发分支加入 `execute_begin` / `execute_commit` / `execute_rollback`。
6. 新增 `tests/test_transaction_manager.py`(`begin` / `commit` / `rollback` 状态机 / `BEGIN` 在 active 时抛 `TransactionStateError` / `COMMIT` / `ROLLBACK` 在 idle 时抛 `TransactionStateError` / 多次 `BEGIN ... COMMIT ... BEGIN ... COMMIT` 串行 / `Aborted` 后允许再次 `BEGIN`);`tests/test_wal_format.py`(WAL frame header 字段 / append + fsync + truncate / `wal_iter_from` 顺序回放 / frame CRC 校验失败抛 `WALCorruptError`);`tests/test_transaction_commit.py` + `tests/test_transaction_rollback.py`(事务内 INSERT / UPDATE / DELETE + `CREATE INDEX` / `DROP INDEX` 在 commit 之前对 `.db` 不可见、commit 之后可见;事务内 ROLLBACK 后 `.db` 与 WAL 同时回滚到 begin 之前;`SELECT` 在事务内 read-your-own-writes;`SELECT` 在事务外读已落盘数据);`tests/test_transaction_recovery.py`(`Database.open` 时 `recover()` 把未提交事务的 `*Record` 反向 apply、truncate WAL;commit 阶段崩溃的 redo 路径;空 WAL / 缺失 WAL 文件 / 截断 WAL 的兼容路径);`tests/test_database_execute_pipeline.py`(INSERT / UPDATE / DELETE / `CREATE INDEX` / `DROP INDEX` autocommit 隐式事务与显式 `BEGIN ... COMMIT` / `BEGIN ... ROLLBACK` 的 `QueryResult` 行为;`SELECT` 在事务内 / 事务外返回合法 `QueryResult`);扩展 `tests/test_module_boundaries.py`(新增 `tinydb.transaction` 不导入既定模块、executor 现在可导入 `tinydb.transaction`、storage 仍不导入 `tinydb.transaction`)、`tests/test_api_contract.py`(`BEGIN` / `COMMIT` / `ROLLBACK` 返回 `QueryResult(shape)`、事务内 SELECT 不修改 `.db`、recover 后 reopen 行为)、`tests/test_documentation.py`(README / architecture 描述新 `tinydb.transaction` 边界 + WAL + recovery + 可达能力,继续明确不可达能力清单)。
7. 更新 `docs/architecture.md`:扩展 `transaction` 段落为已落地的"事务状态机 + WAL append + commit / rollback 协调 + recovery"声明;`executor` 的"may import"清单改为 `parser, catalog, storage, index, transaction, errors`(`cli` 与 `Database` 仍不在内);`storage` 的 may import 仍仅为 Python 标准库(新增 `wal_*` 持久化原语 + `_pending_writes` 抽象,不引入新模块依赖);deferred clauses 把"BEGIN / COMMIT / ROLLBACK execution"、"ACID 事务"、"recovery"从延迟清单移除并标注 WP06 实现,新增"并发控制 / 文件锁 / 多进程安全 / MVCC / 隔离等级 / SAVEPOINT / 嵌套事务 / DDL 事务化"继续明确不可达。更新 `README.md` 描述当前可达的 `BEGIN` / `COMMIT` / `ROLLBACK` 与事务内 DML / 索引 DML、崩溃后 `Database.open` 自动 recover 行为,继续明确不可达的事务隔离等级 / 并发 / SAVEPOINT / 嵌套事务 / CLI / `JOIN` / `ALTER TABLE` / 视图 / 触发器 / 外键 / 子查询 / `INSERT INTO ... SELECT` / 参数化 / 多语句批量。

回滚策略:删除 `tinydb.transaction` 模块与 `tinydb.database` 内 `recover()` 启动钩子;`tinydb.storage` 内 `wal_*` 与 `_pending_writes` 抽象保留(WP05 之前的 storage 不会调用这些 API,移除是安全的);`tinydb.executor` 内 `execute_begin` / `execute_commit` / `execute_rollback` 与 `current_or_begin` 包装移除,`execute_insert` / `execute_update` / `execute_delete` / `execute_create_index` / `execute_drop_index` 回到 WP05 既定路径(无事务协调);parser 移除 `BeginStatement` / `CommitStatement` / `RollbackStatement` 与 grammar 增量;`Database.execute` 把 `BEGIN` / `COMMIT` / `ROLLBACK` 重新列回 `UnsupportedOperationError`;旧 WP03 / WP04 / WP05 `.db` 文件无副作用,WAL 文件残留(若 reopen 失败)由 `recover()` 失败路径自动清理或在 storage open 时跳过。parser / catalog / storage 既有接口 / 错误分类 / `QueryResult` 与公共 API 契约均不修改。

## Open Questions

无。
