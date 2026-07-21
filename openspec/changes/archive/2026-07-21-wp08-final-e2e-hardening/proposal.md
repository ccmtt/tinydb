## Why

WP00–WP07 已把 `tinydb` 的七条内部边界(`parser` / `catalog` / `storage` /
`executor` / `index` / `transaction` / `cli`)逐条填实,并各自附带边界内的单元
契约测试。但截至 WP07,没有任何一个 change 从**公共 `Database` API 出发**、以
端到端方式证明这些边界**组合在一起**时的持久性与健壮性:数据/schema/索引是否
在 `close()` → `open()` 重开后完整幸存、WAL 在提交前后被中断时 recovery 的
REDO/UNDO 是否正确、索引路径与全表扫描在同一数据集上是否结果一致、数据量超过
64 页缓冲池触发淘汰与 B-tree 分裂时读写是否仍然正确、autocommit 与显式
`BEGIN…COMMIT`/`ROLLBACK` 交织时状态是否收敛、五个公共 `TinyDBError` 类别（除 `InternalError`）是否
都能端到端触达且 `__cause__` 链被保留；`InternalError` 端到端触发在本能力中显式排除（公共表面无稳定黑盒触发点），其翻译由既有单元证据覆盖、REPL 与 batch 驱动同一栈时退出码是否
稳定。作为项目的收尾 work package,WP08 需要在归档全部功能前,用端到端的
自动化证据把"组合系统"的这些跨边界保证钉死,并把面向使用者的端到端文档补齐。

## What Changes

- 新增一个端到端硬化能力 `end-to-end-hardening`,只经由公共
  `tinydb.Database` / `QueryResult` / `TinyDBError` 表面驱动整栈,覆盖:
  - **持久化往返**:在一次 `Database.open` 内建表、建索引、写入数据后
    `close()`,再次 `open()` 同一 `.db`,断言表结构、行数据、索引可用性
    与查询结果按 WP03/WP05 契约完整幸存。
  - **崩溃恢复**:模拟事务写入 WAL 后在 `CommitRecord` **之前**被中断(`BEGIN` +
    DML 后丢弃句柄不 `close()`),重开时按 WP06 契约执行 UNDO,断言未提交组
    回滚、WAL 最终被截断、库回到 `BEGIN` 前快照。已提交组跨 `close` / `open`
    落盘由事务交织测试(§8)的 `BEGIN` / DML / `COMMIT` / 重开路径覆盖。
    `CommitRecord` 之后、flush 之前的白盒 REDO 注入在本能力中明确排除(该
    seam 不经公共表面暴露,由既有 `tests/test_transaction_recovery.py` 单
    元证据承载)。损坏 WAL 触达公共 `StorageError` 且保留 `__cause__`。
  - **索引与全表扫描结果一致性**:同一数据集下,等值与范围 `WHERE` 经索引
    路径与全表扫描路径返回**逐行一致**的 `QueryResult`(沿用 WP05 契约)。
  - **规模与结构压力**:插入超过 64 页缓冲池容量、触发脏页淘汰与 B-tree
    页分裂的数据量,断言随后的 `SELECT` / 索引查询 / `UPDATE` / `DELETE`
    结果与行数正确。
  - **事务交织**:autocommit 语句与显式 `BEGIN…COMMIT` / `BEGIN…ROLLBACK`
    交织执行后,断言 read-your-own-writes、回滚后 `.db` 快照不变、提交后
    数据可见等 WP06 语义在组合场景下成立。
  - **错误类别端到端可达**:构造输入使 `InputError` / `StateError` /
    `ConstraintError` / `StorageError` / `UnsupportedOperationError` 五个
    公共类别分别经 `Database.execute` 端到端抛出,并断言其 `__cause__` 保
    留内部原始异常。`InternalError` 在本能力中明确排除 e2e 范围(公共表面
    无稳定黑盒触发点),其翻译由既有单元证据覆盖。
  - **CLI 端到端**:REPL 与 batch 驱动同一整栈,断言输出格式、跨多行事务、
    退出码映射(2/3/4/5)在真实 SQL 序列上稳定(沿用 WP07 契约)。
- 实现层以**新增端到端集成测试**为主(`tests/test_end_to_end_*.py` 等);
  若硬化过程暴露既有边界缺陷,修复严格限定在既有边界内部,**不修改任何公共
  契约**(`Database` / `QueryResult` / `TinyDBError` 表面、`Database.open` /
  `close` / `execute` 语义、WAL/文件格式、退出码映射均不变)。
- 文档收尾:在 `README.md` 增补一节端到端使用/持久化/恢复指南(重开幸存、
  崩溃恢复、索引一致性、跨会话示例),在 `docs/architecture.md` 增补一段
  说明端到端硬化能力如何跨边界组合验证既有契约;继续保留"Current
  limitations" / deferred clauses 中的不可达能力清单,不做删改。
- **不新增任何 SQL 语法、语句入口或公共符号**;不放宽任何 Out of Scope 能力。

### In Scope

- 只经公共 API/CLI 驱动的跨边界端到端集成、持久化、崩溃恢复、索引一致性、
  规模压力、事务交织、错误类别可达性测试。
- 端到端使用与恢复相关的 `README.md` / `docs/architecture.md` 文档补充。
- 为通过端到端断言而对既有边界内部的缺陷修复(不改公共契约)。

### Out of Scope

- 任何新 SQL 能力:`JOIN`、子查询、`INSERT INTO … SELECT`、`ALTER TABLE`、
  视图、触发器、外键、参数化、多语句批量。
- 并发/多进程安全、文件锁、MVCC、隔离等级、`SAVEPOINT`、嵌套事务、
  DDL 事务化。
- 网络服务、客户端-服务器、远程协议。
- 修改 `Database` / `QueryResult` / `TinyDBError` 公共面、`Database.execute`
  合法语句集合、WAL/`.db` 文件格式、CLI 退出码映射。

## Capabilities

### New Capabilities

- `end-to-end-hardening`: 定义只经由公共 `tinydb.Database` /
  `QueryResult` / `TinyDBError` 表面(及 `tinydb.cli` 入口)驱动的整栈端到端
  保证——持久化往返幸存、WAL 崩溃恢复的 UNDO 与截断、索引路径与全表
  扫描结果逐行一致、超过缓冲池容量与 B-tree 分裂下的读写正确、autocommit 与
  显式事务交织下的 read-your-own-writes / 回滚快照不变 / 提交可见、五个公共
  `TinyDBError` 类别(除 `InternalError`)端到端可达且 `__cause__` 保留、
  REPL/batch 端到端输出与退出码稳定。该能力不引入新 SQL 语法、不引入新公共
  符号、不放宽任何 Out of Scope 能力,仅以端到端证据钉死既有组合契约。

### Modified Capabilities

<!-- 无。WP08 不改写任何既有 spec 的 Requirement:不修改
     database-api-contract 的公共表面与错误翻译表,不修改 cli-repl 的退出码
     映射,不修改 storage-engine / index-engine / transaction-dml-integration
     的既有契约。端到端保证以新增 end-to-end-hardening spec 承载,文档补充列于
     Impact。 -->

## Impact

- 新增端到端集成测试文件(如 `tests/test_end_to_end_persistence.py`、
  `tests/test_end_to_end_recovery.py`、`tests/test_end_to_end_index_parity.py`、
  `tests/test_end_to_end_scale.py`、`tests/test_end_to_end_transactions.py`、
  `tests/test_end_to_end_error_categories.py`、`tests/test_end_to_end_cli.py`);
  只导入 `tinydb` 包根公共面与 Python 标准库,不导入内部模块。
- `README.md` 增补端到端使用/持久化/恢复小节;`docs/architecture.md` 增补
  端到端硬化能力的跨边界验证说明。deferred clauses 与 "Current limitations"
  的不可达能力清单保持不变。
- 公共 `Database` / `QueryResult` / `TinyDBError` 层级、`Database.open` /
  `close` / `execute` 契约、`SELECT` / `INSERT` / `UPDATE` / `DELETE` /
  `CREATE INDEX` / `DROP INDEX` / `BEGIN` / `COMMIT` / `ROLLBACK` 语义、
  单文件 `.db` + `<db_path>.wal` 文件格式、CLI 退出码映射、Python 包零三方
  运行时依赖、WP00 既定七条边界依赖方向,均不变。
- 若端到端断言暴露既有边界缺陷,修复限定在对应内部模块,不改公共契约、
  不改 `pyproject.toml` 依赖、不新增运行时三方依赖。
