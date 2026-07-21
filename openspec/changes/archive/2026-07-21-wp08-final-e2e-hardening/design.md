## Context

WP00–WP07 已把七条内部边界逐条落地并各自附带**边界内**契约测试(解析、
catalog、storage、executor、index、transaction、cli)。但这些测试大多直接
import 内部模块、在单一边界内验证;没有一个 change 从**公共 `tinydb`
包根表面**(`Database` / `QueryResult` / `TinyDBError` + 公开子类)以及
`python -m tinydb` 入口出发,把这些边界**组合起来**做端到端证明。

本设计服务于 `end-to-end-hardening` 能力:用只依赖公共表面的黑盒测试,把
"组合系统"跨会话、跨崩溃、跨索引路径、跨规模、跨事务交织的既有契约钉死。
关键约束(来自 proposal 与 `CLAUDE.md`):

- 不新增任何 SQL 语法、语句入口或公共符号;不放宽任何 Out of Scope 能力。
- 不修改 `Database` / `QueryResult` / `TinyDBError` 公共面、`Database.open` /
  `close` / `execute` 语义、`.db` / `<db_path>.wal` 文件格式、CLI 退出码映射。
- 安装的 Python 包保持零三方运行时依赖;保持 WP00 既定边界依赖方向。
- 端到端测试**只 import `tinydb` 包根 + Python 标准库**,不 import
  `parser` / `catalog` / `storage` / `executor` / `index` / `transaction` /
  `database` / `cli` 内部模块。

现有事实(用于设计判断):`Storage.BUFFER_POOL_CAPACITY = 64`(FIFO,脏页
淘汰时落盘);WAL 为 `<db_path>.wal` 单文件、4096 字节帧、带 CRC-32;
`wal_append` 在追加后 `fsync`;`Database` **没有 `__del__`**,`close()` 幂等且
是唯一的 flush/释放入口 —— 因此"构造一个 `Database` 后不调用 `close()`
直接丢弃句柄"能真实地模拟"进程在未提交处崩溃"而不触发任何清理。

## Goals / Non-Goals

**Goals:**

- 只经公共表面 + `python -m tinydb` 入口,提供跨边界端到端证据,覆盖:
  持久化往返幸存、崩溃后 recover 的可观察结果、索引路径与全表扫描逐行一致、
  缓冲池淘汰 + B-tree 分裂下的读写正确、autocommit 与显式事务交织语义、
  六个公共 `TinyDBError` 类别端到端可达且 `__cause__` 保留、REPL/batch 输出
  与退出码稳定。
- 崩溃模拟采用**黑盒文件级**手段(丢弃未 `close()` 的句柄 / 截断 / 破坏
  `<db_path>.wal` 字节),不依赖任何内部 seam。
- 端到端文档补齐(`README.md` 使用/恢复指南、`docs/architecture.md` 硬化说明)。

**Non-Goals:**

- 不重做 WP06 的**白盒** REDO 崩溃注入(进程死在 `CommitRecord` fsync 与
  `storage.flush()`+`wal_truncate` 之间的 seam)。该 seam 不经公共表面暴露,
  其 REDO 正确性由既有 `tests/test_transaction_recovery.py` 单元证据承载;
  WP08 端到端层只断言崩溃后重开的**可观察结果**(UNDO/一致性/持久化)。
- 不新增 SQL/DB 能力,不修改任何既有公共契约或文件格式。
- 不引入并发/多进程压力测试(单写者单进程约束不变)。

## Decisions

### Decision 1: 端到端只走公共表面 + 子进程入口,崩溃走文件级黑盒

- **API 层黑盒**:测试仅 `from tinydb import Database, QueryResult,
  TinyDBError, InputError, StateError, ConstraintError, StorageError,
  UnsupportedOperationError, InternalError`,其余用 Python 标准库。
- **CLI 层黑盒**:CLI 端到端通过 `subprocess` 调 `python -m tinydb <db>
  [--sql -] [--continue-on-error]`,喂 SQL 到 stdin,断言 stdout/stderr/退出码;
  不 import `tinydb.cli`(它非包根导出),从而同时满足"只 import 包根"约束
  且真实覆盖 console_script/`__main__` 入口。
- **崩溃层黑盒**:`.db` 与 `<db_path>.wal` 是外部可见文件,测试可对其字节做
  读取/拷贝/截断/篡改——这是"外部观察者"动作,不违反 import 边界。
- *备选*:直接 import 内部模块注入崩溃(如现有 recovery 单测)。**否决**,
  因为会破坏 WP08 "组合系统黑盒证明"的定位并复制 WP06 已有证据。

### Decision 2: 崩溃恢复端到端只覆盖黑盒可达的三种可观察结果

1. **干净重开持久化(主保证)**:`open` → 建表/建索引/写数据 →`close`;
   再 `open` 同一 `.db`,断言表结构、行、索引可用性、查询结果完整幸存。
2. **未提交中断 → UNDO/一致性**:`open` → `BEGIN` → `INSERT`(WAL 帧已
   fsync,`.db` 未落盘)→ **丢弃句柄不 `close()`**(模拟崩溃);再 `open`
   同一 `.db` 触发 `recover()`,断言被中断的写入不可见、库处于 `BEGIN` 前
   的一致快照。
3. **WAL 损坏 → 公共 `StorageError`**:在合法 `<db_path>.wal` 上翻转 CRC/
   magic 字节,再 `Database.open`,断言抛公共 `StorageError` 且
   `__cause__` 非空(沿用 architecture 的 `WALCorruptError → StorageError`
   翻译)。
- REDO-after-commit 崩溃注入列为 Non-Goal(见上),在 design 与 tasks 中显式
  引用 WP06 单元证据,避免制造内部 seam。

### Decision 3: 索引一致性用"同库同数据、开索引前后对照"

同一表、同一数据集下:先在**无索引**时执行等值与范围 `WHERE`(全表扫描),
捕获 `QueryResult`;再 `CREATE INDEX` 后执行**同一** SQL(索引路径),断言
两次 `QueryResult`(columns + rows,含顺序)逐行一致。覆盖等值、闭区间、
半开区间、开区间,以及回退形状(`OR` / `<>` / `IN` 等仍走全表扫描且结果一致)。
- *备选*:两张表分别建/不建索引对照。**否决**,增加变量、削弱"同一数据"论证。

### Decision 4: 规模压力以缓冲池容量与 B-tree 分裂为锚点

插入行数使数据页数 **显著超过 64**(缓冲池容量),强制脏页淘汰落盘与重读;
被索引列上的键量足以触发 B-tree 页分裂。随后断言:全表行数(经全表 `SELECT`
取 `len(QueryResult.rows)`,因为引擎故意不支持无 `GROUP BY` 的裸 `COUNT(*)`,
见已归档 `sql-parsing`/`query-execution` 契约)、索引等值/范围查询命中集合、
`UPDATE`/`DELETE` 影响行数、`close`→`open` 后规模数据仍幸存。行数取"能稳定
跨越阈值"的量级(设计不写死具体常量,由 tasks/实现按页容量推导,留出余量),
避免脆弱的临界值断言。

### Decision 5: 六类公共错误各一条端到端触发路径

为每个公共类别设计一条**经 `Database.execute` 的最小触发 SQL/序列**并断言
`isinstance` 与 `__cause__`:
- `InputError`:语法错误 SQL。
- `StateError`:对未知表操作(如 `SELECT` 未建的表)/ 非法事务状态(如无
  `BEGIN` 的 `COMMIT`)。
- `ConstraintError`:违反 `NOT NULL`/`UNIQUE`/`PRIMARY KEY` 或聚合空组。
- `UnsupportedOperationError`:`ALTER TABLE`(或其它明确不达语句)。
- `StorageError`:损坏 WAL 触发(复用 Decision 2.3)。
- `InternalError`:仅当存在**不经内部注入**即可稳定触达的黑盒路径时纳入;
  若无稳定黑盒触发点,则在 design/tasks 中标注"由既有单元证据覆盖",不强造。
  (Open Question 1 收敛该点。)

### Decision 6: 事务交织覆盖三条组合序列

- autocommit `INSERT` → 显式 `BEGIN`/`INSERT`/`ROLLBACK` → 断言仅 autocommit
  行幸存、`.db` 回到 `BEGIN` 前快照;
- 显式 `BEGIN`/多条 DML/`SELECT`(read-your-own-writes)/`COMMIT` → 重开后
  全部可见;
- 交替 autocommit 与显式事务后 `close`→`open`,断言最终态与提交历史一致。

### Decision 7: 文档补充不删除既有不可达清单

`README.md` 增"端到端使用/持久化/恢复"小节;`docs/architecture.md` 增一段
说明 `end-to-end-hardening` 如何跨边界组合验证既有契约。**保留**两文档中
deferred clauses / Current limitations 的全部不可达能力条目不动。测试侧扩展
`tests/test_documentation.py` 断言新增小节存在且不可达清单仍在。

## Risks / Trade-offs

- **[丢弃句柄未必等价真实崩溃]** → 已确认 `Database` 无 `__del__`,`close()` 是
  唯一 flush 入口;丢弃引用不会隐式落盘,WAL 帧已 `fsync`,故等价于"提交前
  进程终止"。若未来引入 `__del__` 需重审此假设(记入 tasks 的边界断言)。
- **[REDO 黑盒不可达导致覆盖缺口]** → 通过在 spec/design/tasks 显式引用 WP06
  `test_transaction_recovery.py` 的 REDO 证据,并把 e2e 限定在可观察结果,
  避免制造脆弱或越界的内部 seam。
- **[规模测试的临界值脆弱/耗时]** → 行数按页容量推导并留余量,不断言精确
  页数;规模控制在秒级可跑,避免拖慢回归。
- **[WAL 字节篡改与格式耦合]** → 篡改只针对"翻转已知帧头/CRC 使校验失败"这一
  稳定不变量(格式版本化的 magic + CRC-32),不依赖具体偏移语义;若格式演进
  仅需更新 helper,不影响断言意图。
- **[子进程 CLI 测试环境依赖]** → 用与运行测试相同的 `sys.executable -m tinydb`
  在临时目录跑,不依赖已安装 console_script,避免污染项目根与环境差异。

## Migration Plan

无运行时迁移:WP08 只新增端到端测试与文档补充,可能包含限定在既有边界内部、
不触公共契约的缺陷修复。回滚 = 撤销新增测试/文档(及任何内部修复)提交,
不影响已归档的 WP00–WP07 行为与文件格式。

## Open Questions

1. ~~`InternalError` 是否存在稳定的**黑盒**端到端触发点?~~ **已收敛**:
   `end-to-end-hardening` spec 的 "Public error categories are reachable
   end-to-end" Requirement 已把 `InternalError` 明确排除在本能力的 e2e 范围
   之外(公共表面无稳定黑盒触发点),其翻译由既有单元证据覆盖;e2e 规范场景
   只覆盖 `InputError` / `StateError` / `ConstraintError` /
   `UnsupportedOperationError` / `StorageError` 五类。tasks §9.3 与之对齐。
