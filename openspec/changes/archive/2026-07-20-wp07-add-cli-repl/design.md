## Context

WP00 把 `tinydb` 划为 `parser` / `catalog` / `storage` / `executor` / `index` / `transaction` / `cli` 七条内部边界,并把"CLI / REPL 交互界面"列为 `tinydb` 的可达能力;WP00 在 `python-project-foundation` spec 的"Scenario: CLI boundary is checked"预先设定了"`tinydb.cli` uses the public database API and does not directly import parser, catalog, storage, executor, index, or transaction internals"的承诺但没有落地。WP01 在 parser 内提供 tokenizer / 手写递归下降 parser / 不可变定位 AST;WP02 在 catalog 内引入 `ColumnType` / `ColumnConstraint` / `ColumnDefinition` / `TableSchema` 不可变值对象与 `validate_insert` / `validate_update` 入口;WP03 引入 `tinydb.storage` 的页式持久化(4 KB 固定 page、slot-directory record 布局、`TINYDB\x00\x01` magic + version 1、单文件 `.db`、FIFO buffer pool、原子 flush)以及 `tinydb.executor` 的最小执行协调器,首次把 `CREATE TABLE` / `DROP TABLE` / `INSERT` / `UPDATE`(无 `WHERE`)/ `DELETE`(无 `WHERE`)接入 `Database.execute(sql)` 并持久化;WP04 在 parser 引入 `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` + `COUNT` / `SUM` / `AVG` 语法,在 executor 内加入 row-evaluation 子层(`evaluate_where` / `evaluate_expression` / `aggregate_group` / `compare_values_for_order`),把 `SELECT` 接入 `Database.execute(sql)` 并让 `UPDATE` / `DELETE` 接受 `WHERE`;WP05 在 `tinydb.index` 内落地单列 B-tree(`search` / `range` / `insert` / `delete` + `Index.build` / `Index.drop` + 单页 split + rebalance/merge),在 parser 引入 `CREATE INDEX` / `DROP INDEX`,在 catalog 引入 `IndexDefinition` / `IndexRegistry`,在 storage 引入三类 index page(`INDEX_INTERNAL_PAGE` / `INDEX_LEAF_PAGE` / `INDEX_METADATA_PAGE`)与 `allocate_index_pages` / `release_index_pages` 持久化原语,在 executor 加入 access-path 选择子层(SELECT/UPDATE/DELETE 在 WHERE 命中索引列时走索引 + rowid 单点 `read_row` + `evaluate_where` 求剩余 AND 节点)与 INSERT-UPDATE-DELETE 索引维护路径;WP06 把 `tinydb.transaction` 从单行占位 docstring 填实,在 parser 内识别 `BEGIN` / `COMMIT` / `ROLLBACK` 并新增对应 `BeginStatement` / `CommitStatement` / `RollbackStatement` AST 节点,在 transaction 内定义 `TransactionState` 枚举 / `Transaction` / `TransactionManager` 值对象 / `<db_path>.wal` 单文件 append-only 日志(4 KB 帧 + 64 字节 header + CRC32),在 storage 内新增 `wal_append` / `wal_truncate` / `wal_iter_from` 持久化原语与 `_pending_writes` 事务脏缓冲,在 executor 让 INSERT / UPDATE / DELETE / `CREATE INDEX` / `DROP INDEX` 五个写语句统一走"取得 current_or_begin 事务 → 在 WAL 追加 *Record + fsync → 在事务脏缓冲内 apply 写集 → COMMIT 时 WAL fsync + 落盘 `.db` + WAL truncate / ROLLBACK 时清空脏缓冲 + WAL truncate"路径,把 `BEGIN` / `COMMIT` / `ROLLBACK` 接进 `Database.execute(sql)` 并把 SELECT 落到"读最近已提交视图 + 看自己未提交写入"的 read-your-own-writes 快照,让 `Database.open` 启动时调 `TransactionManager.recover()`(WAL 缺失时跳过;WAL 存在时把未提交事务的 `*Record` 反向 apply + truncate WAL;commit 阶段崩溃的 redo 路径 apply `*Record` + storage flush + truncate)。WP06 之后 `tinydb` 已经具备完整的"读 + 写 + 索引 + 事务"通道,`Database.execute(sql)` 公共契约、`Database.open(path)` 生命周期、`QueryResult(columns, rows, affected_rows)` 形态、单文件 `.db` + 单文件 `<db_path>.wal` 持久化面、Python 包的零运行时三方依赖、WP00 既定七条内部边界的依赖方向(其中 `cli` 仍仅依赖包根公共面)在 WP07 内完全不变。

下游 WP08(端到端 hardening)以"已能通过 CLI 启动 REPL / batch 跑完整链路"为前提。截至当前,`tinydb/cli.py` 仍是单行占位文件(`"""CLI boundary: future command-line adaptation to the public API."""` + `from . import Database`),`tinydb-proposal.md` Out of Scope 仅排除"网络/客户端-服务器模式",`docs/architecture.md` 的 deferred clauses 仍把"CLI / REPL behavior"列入延迟清单,`README.md` 的"Current limitations"也把"CLI and REPL behavior"标为不可达,`python-project-foundation` spec 的"Scenario: CLI boundary is checked"已经预先为 CLI 边界设定"only the public database API"承诺但目前尚无实际落点。`tinydb/__main__.py` 也不存在,`pyproject.toml` 没有 `[project.scripts]` 条目,所以 `python -m tinydb` 与 `tinydb` console script 都不存在。WP07 必须把 `tinydb.cli` 从单行占位填实并把这两条入口打通,但严格遵守 WP00 既定"`cli` depends only on the public database API"边界,不引入网络服务 / 客户端-服务器 / 远程协议 / 并发 / MVCC / 隔离等级 / SAVEPOINT / 嵌套事务 / DDL 事务化,不修改 `Database` / `QueryResult` / `TinyDBError` 公共面,不引入新 SQL 语法。

## Goals / Non-Goals

**Goals:**

- 在 `tinydb.cli` 内定义 REPL / batch / `main` 入口与 `format_query_result` / `format_tinydb_error` 渲染器(`REPL` 类 + `run_repl(database, *, input_stream, output_stream, error_stream)` + `run_batch(database, sql_text, *, continue_on_error, output_stream, error_stream)` + `main(argv=None)` + `exit_code_for_error(error) -> int`),`tinydb.cli` 仅依赖包根 `tinydb`(`Database` / `QueryResult` / `TinyDBError` + 公开子类)与 Python 标准库(`argparse` / `cmd` 或等价 REPL 循环 / `sys` / `os` / `dataclasses` / `typing`);`tinydb.cli` 不解析 SQL、不持有 `Storage` / `Catalog` / `IndexRegistry` / `TransactionManager` 引用、不绕过 `Database.execute` 调任何内部 API;`tinydb.cli` 的所有新增符号(`REPL` / `run_repl` / `run_batch` / `main` / `format_query_result` / `format_tinydb_error` / `exit_code_for_error`)均不进入包根公共导出;`tinydb.cli.__all__ = []`。
- REPL 基本行为:`run_repl` 从 `input_stream` 逐行读取 SQL,显示提示符 `tinydb> `(单行模式)或 `tinydb*> `(多行模式,见 Goal-4),每条非空行调 `Database.execute(sql)`,把 `QueryResult` 通过 `format_query_result` 写到 `output_stream`、把 `TinyDBError` 通过 `format_tinydb_error` 写到 `error_stream`;遇到 EOF / `exit` / `quit` 退出并返回 0;`KeyboardInterrupt`(Ctrl-C)重新显示提示符并继续接受下一条输入,不退出。
- REPL 多行事务模式:REPL 维护 `single-line` 与 `multi-line` 两种提示符状态,默认 `single-line`(`tinydb> `);当 `Database.execute("BEGIN")` 返回成功时切换到 `multi-line`(`tinydb*> `),后续输入行累积到缓冲区,直到遇到 `COMMIT` 或 `ROLLBACK`(去除前后空白后精确匹配整行),把累积缓冲作为单条 SQL 调 `Database.execute`,并切回 `single-line`;`COMMIT` / `ROLLBACK` 之外的多行内容里可以包含 `;` 提前结束单条语句(`;` 之前的部分作为单条 SQL 立即送 `Database.execute`,但 REPL 仍停留在 `multi-line` 模式直到 `COMMIT` / `ROLLBACK`);`COMMIT` / `ROLLBACK` 之外的 `;` 仅作为单条 SQL 结束符,不会破坏 REPL 的多行状态;`Database.execute("BEGIN")` 失败抛 `TinyDBError` 时 REPL 留在 `single-line` 模式且不切换提示符。
- batch 模式:`run_batch` 把 `sql_text` 切分为多条非空语句(以 `;` 为分隔符,跳过空行 / 纯空白行 / `--` 开头 / `#` 开头的整行注释;在引号字符串内 / 注释外的 `;` 才视为分隔符 —— WP07 阶段为简化,采用"按行扫描 + 行尾 `;` 切分 + 整行注释跳过"的简化规则,与 SQLite `.dump` 输出兼容),逐条调 `Database.execute`,成功路径 `format_query_result` 写 `output_stream` + 空行;失败路径 `format_tinydb_error` 写 `error_stream` + 空行;`continue_on_error=False`(默认)时首错终止并返回该错误的退出码;`continue_on_error=True` 时收集所有失败,返回首条失败的退出码,处理完全部语句;`run_batch` 接收的 `sql_text` 是字符串(主程序侧由 `main` 读文件 / stdin 后传入),`run_batch` 自身不直接读文件 / stdin。
- `format_query_result`:`QueryResult` 渲染为人类可读文本:第一行 `col1 | col2 | ... | colN`,第二行 `---+----+---+----+---`(每列宽度对齐),后续每行对应 `rows[i]`,值转字符串(`str(value)`,`None` 渲染为 `NULL`,`True` 渲染为 `TRUE`,`False` 渲染为 `FALSE`,`bytes` 渲染为 `<bytes: N>`,`int` / `float` / `str` 直接用 `str()`),末尾追加空行;`rows` 为空且 `affected_rows == 0` 时输出 `(empty result)` 摘要;`rows` 为空且 `affected_rows > 0` 时输出 `(N rows affected)` 摘要(其中 `N == result.affected_rows`);`rows` 非空时也输出 `(N rows affected)` 摘要(`N == len(rows)`);列宽由该列所有值中最长字符串决定(表头参与列宽计算,ASCII 字符按 1 列宽,中文等非 ASCII 字符按 2 列宽,确保分隔线与列对齐)。
- `format_tinydb_error`:`TinyDBError` 渲染为 `"{ClassName}: {str(error)}"`;若 `__cause__` 是 `TinyDBError` 子类,按"`cause: {CauseClassName}: {str(cause)}`"追加在主消息后(单行,深度上限 3,非 `TinyDBError` 类型的 `__cause__` 不递归,循环引用不展开)。
- 退出码映射 `exit_code_for_error(error) -> int`:`InputError` / `StateError` / `ConstraintError` / `argparse.ArgumentError` → 2,`StorageError` / `OSError` → 3,`UnsupportedOperationError` → 4,`InternalError` / 其他 `TinyDBError` → 5,成功 → 0;`exit_code_for_error` 是 `main` / `run_batch` / `run_repl` 的唯一退出码字面量来源(测试断言 `main` / `run_batch` / `run_repl` 源码内除 `exit_code_for_error` 之外的退出码字面量为零)。
- `main(argv=None)`:argparse 入口,支持 `tinydb <db_path> [options]` 语法;`--sql <file>` 走 batch 模式(从 `<file>` 读 SQL 文本,`<file>` 为 `-` 时从 stdin 读);`--continue-on-error` 把 `continue_on_error=True` 传给 `run_batch`(只在 batch 模式生效);`--version` 打印 `tinydb 0.1.0` 并返回 0;`--help` 打印帮助并返回 0;`--version` / `--help` 优先级最高,不打开任何数据库;`<db_path>` 缺失且无 `--sql` 时返回 2;`<db_path>` 与 `--sql` 同时存在时也允许(`tinydb <db_path> --sql <file>` 先打开 `<db_path>`,再对 `<file>` 内容跑 batch);`Database.open(path)` 在 `main` 启动时调一次,REPL / batch 退出后调 `Database.close()`;`main` 不捕获 `BaseException`,`SystemExit` / `KeyboardInterrupt`(退出 REPL 时)/ 其他 `BaseException` 由调用方按 Python 惯例处理。
- `python -m tinydb` 入口:新增 `tinydb/__main__.py`(内容为 `from .cli import main; raise SystemExit(main())`),与 `pyproject.toml` 的 `[project.scripts]` 条目 `tinydb = "tinydb.cli:main"` 共享同一 `main(argv)` 实现;`argv` 在 `__main__` 入口下由 `sys.argv[1:]` 提供;`python -m tinydb --version` 与 `tinydb --version` 输出一致。
- 边界与依赖方向更新:`tinydb.cli` 仅依赖包根 `tinydb`(`Database` / `QueryResult` / `TinyDBError` + 公开子类) + Python 标准库;`tinydb.__main__` 仅依赖 `tinydb.cli.main` + `SystemExit`;`tinydb.executor` / `tinydb.transaction` / `tinydb.parser` / `tinydb.catalog` / `tinydb.storage` / `tinydb.index` / `tinydb.database` 不感知 CLI 存在,不 import `tinydb.cli` 或 `tinydb.__main__`;`Database` 公共 API 形态与 zero-runtime-dependency 不变;`tinydb` 包根公共导出集合仍为 `Database` / `QueryResult` / `TinyDBError` + 公开子类。
- 公共 API 与 zero-runtime-dependency 不变:`Database` / `QueryResult` / `TinyDBError` 公共面不动;`tinydb.cli` / `tinydb.__main__` / `REPL` / `run_repl` / `run_batch` / `main` / `format_query_result` / `format_tinydb_error` / `exit_code_for_error` 等新增内部符号不进入包根公共导出;Python 依赖仍为零三方;安装时通过 `pip install .` 创建的 `tinydb` console script 与 `python -m tinydb` 入口行为完全一致(共享 `main(argv)`);`pyproject.toml` 追加 `[project.scripts]` `tinydb = "tinydb.cli:main"`,`requires-python = ">=3.9"` 不变,`dependencies = []` 不变。
- 文件 / 入口演进:新增 `tinydb/__main__.py`(内容:`from .cli import main; raise SystemExit(main())`),与 `tinydb/cli.py` / `tinydb/__init__.py` / `pyproject.toml` 的 `[project.scripts]` 协同;`tinydb/cli.py` 从单行占位文件填实;`tinydb-proposal.md` In Scope 的"CLI/REPL 交互界面"在 WP07 阶段首次具备落地路径,Out of Scope 的"网络/客户端-服务器模式"继续不可达;`Database.open(path)` / `Database.close()` / `Database.execute(sql)` 公共契约不动;`<db_path>.wal` 仍由 `Database.open` 内部 `TransactionManager.recover()` 管理(WP06 既有契约),CLI 不直接接触 WAL。
- 新增 / 扩展测试:`tests/test_cli_format.py`(`format_query_result` 渲染表头 + 分隔线 + 行 + `NULL` + `TRUE` / `FALSE` + `<bytes: N>` + 空 `rows` + `affected_rows` 两种摘要 + 列宽对齐;`format_tinydb_error` 渲染 `TinyDBError` 类别 + 原始 message + 递归 `__cause__` 链 ≤ 3 层 + 非 `TinyDBError` 不递归);`tests/test_cli_repl.py`(`run_repl` 输入 `"SELECT 1"` 输出 `columns=('1',)` + `rows=((1,),)`;`run_repl` 输入 `BEGIN` / `INSERT INTO t ...` / `COMMIT` 跨多行 REPL 切换续行提示符 + 维持同一 `Transaction` 状态;`run_repl` 输入语法错误的 `SQL` 把 `InputError` 写到 `error_stream` 并继续下一条;`run_repl` 输入 `CREATE TABLE ...` / `INSERT ...` / `SELECT *` 把 `QueryResult` 写到 `output_stream`;`run_repl` 输入 `exit` / `quit` / EOF 退出且返回 0;`KeyboardInterrupt` 不退出);`tests/test_cli_batch.py`(`run_batch` 输入多条 SQL 逐条输出,`--continue-on-error` 关闭时首错终止并返回非零退出码,`--continue-on-error` 开启时所有失败被收集、首条失败的退出码被返回;batch 模式下 `#` / `--` 整行注释被忽略;batch 输出末尾追加空行);`tests/test_cli_main.py`(argparse 解析:`tinydb <db_path>` 启动 REPL,`tinydb <db_path> --sql <file>` 启动 batch,`tinydb --version` 输出 `tinydb 0.1.0` 并退出 0,`tinydb --help` 输出帮助并退出 0,`tinydb <missing_db>` 启动 REPL 时 `Database.open` 失败抛 `StorageError` → 退出码 3,`tinydb <db_path> --sql <missing_file>` 抛 `StorageError` / `OSError` → 退出码 3);`tests/test_cli_python_m_entry.py`(`python -m tinydb <db_path>` 等价于 `tinydb <db_path>`,通过 subprocess 调 `python -m tinydb --version` 与 `tinydb --version` 比较输出一致);扩展 `tests/test_module_boundaries.py`,断言 `tinydb.cli` 仅 import `tinydb`(只 import `Database` / `QueryResult` / `TinyDBError` + 公开子类) + Python 标准库(`argparse` / `cmd` 或等价 REPL 循环 / `sys` / `os` / `dataclasses` / `typing`),不 import `parser` / `catalog` / `storage` / `executor` / `index` / `transaction` / `database` / 包根内部 API;`tinydb.executor` / `tinydb.transaction` / `tinydb.parser` / `tinydb.catalog` / `tinydb.storage` / `tinydb.index` / `tinydb.database` 仍不 import `cli`;`tinydb.__main__` 仅 import `tinydb.cli.main`,不重复实现 CLI 行为;扩展 `tests/test_api_contract.py`,断言 CLI 不修改 `Database` / `QueryResult` / `TinyDBError` 公共面;扩展 `tests/test_installed_distribution_contract.py`,断言 `pip install .` 后 `tinydb` console script 与 `python -m tinydb` 入口均可启动(测试从临时源拷贝 + 隔离环境运行,不污染项目根);扩展 `tests/test_documentation.py`,断言 `README.md` / `docs/architecture.md` 描述 `tinydb.cli` 边界(REPL + batch + 错误翻译 + `python -m tinydb` + `tinydb` console_script)、可达能力(REPL / batch / 多行事务 / 退出码映射)、继续明确不可达能力(网络服务 / 客户端-服务器 / 远程协议 / 并发 / MVCC / 隔离等级 / SAVEPOINT / 嵌套事务 / DDL 事务化 / JOIN / ALTER TABLE / 视图 / 触发器 / 外键 / 子查询 / INSERT INTO ... SELECT / 参数化 / 多语句批量)。
- 更新 `docs/architecture.md`:扩展 `cli` 段落为已落地的"REPL(`tinydb>` / `tinydb*>` 续行) + batch(`--sql` / `--continue-on-error`) + 错误翻译(`format_tinydb_error` 递归 `__cause__` 链 ≤ 3) + 退出码映射 + `python -m tinydb` 入口 + `tinydb` console_script + 严格仅依赖包根公共面"声明;`cli` 的 may import 清单为 `tinydb`(只 import `Database` / `QueryResult` / `TinyDBError` + 公开子类)+ Python 标准库;从 deferred clauses 移除"CLI / REPL behavior";更新 `python-project-foundation` 段落与 spec 验证该 boundary 已被填实;deferred clauses 继续保留"网络服务 / 客户端-服务器 / 远程协议 / 并发 / MVCC / 隔离等级 / SAVEPOINT / 嵌套事务 / DDL 事务化 / JOIN / ALTER TABLE / 视图 / 触发器 / 外键 / 子查询 / INSERT INTO ... SELECT / 参数化 / 多语句批量"为不可达。更新 `README.md` 新增"CLI / REPL"小节描述 `tinydb <db_path>` 启动 REPL、`python -m tinydb <db_path>` 等价入口、`--sql <file>` batch 模式、`--continue-on-error` 行为、`SELECT` 输出格式、`TinyDBError` stderr 翻译、跨多行 `BEGIN ... INSERT ... COMMIT` 示例、`exit` / `quit` / EOF 退出;从"Current limitations"删除"CLI and REPL behavior"条目,继续明确不可达能力(网络服务 / 并发 / MVCC / SAVEPOINT / 嵌套事务 / DDL 事务化 / JOIN / ALTER TABLE / 视图 / 触发器 / 外键 / 子查询 / INSERT INTO ... SELECT / 参数化 / 多语句批量)。

**Non-Goals:**

- 不实现网络服务 / 客户端-服务器模式 / 远程协议 / TCP/Unix socket 监听;CLI 仅是 stdin/stdout/stderr + 文件输入的本地交互,不引入 socket 监听;`tinydb` 不暴露网络入口。
- 不实现并发控制 / 文件锁 / 多进程 / 多线程安全(留给后续 change);REPL / batch 单进程顺序执行;`Database` 实例在同一进程内单线程访问,沿用 WP06 既定"singe writer + read-your-own-writes"事务隔离。
- 不实现 SAVEPOINT / 嵌套事务 / 分布式事务;REPL 多行模式只支持一层 `BEGIN ... COMMIT` / `BEGIN ... ROLLBACK`;不支持 `SAVEPOINT name` / `RELEASE SAVEPOINT` / `ROLLBACK TO SAVEPOINT`;REPL 在 `BEGIN` 之后再次收到 `BEGIN` 时由 `Database.execute` 抛 `StateError`,CLI 渲染该错误到 `error_stream` 并留在 `multi-line` 模式。
- 不实现 DDL 事务化(留给后续 change);`CREATE TABLE` / `DROP TABLE` 在 REPL / batch 内仍走 autocommit 隐式事务,沿用 WP06 既定契约。
- 不实现 CLI 内的 SQL 高亮 / 自动补全 / 历史记录 / 行编辑(`readline`);REPL 仅是简单 `input(prompt)` 读取 + `print` 输出;`python -m tinydb` / `tinydb` console script 在非交互 stdin(例如 `< /dev/null`)下也按预期工作,REPL 读到 EOF 立即返回 0。
- 不实现参数化语句 / 多语句批量(留给后续 change);`run_batch` 把 `sql_text` 视为多条独立 SQL(每条调 `Database.execute` 一次),不实现单次 `Database.execute` 接受多条语句;`Database.execute(sql)` 公共契约不变,单次只接受一条 SQL。
- 不实现 `INSERT INTO ... SELECT` / 子查询 / CTE / `WITH` / 视图 / 触发器 / 外键 / `JOIN` / `ALTER TABLE`;REPL / batch 内收到这些语句时与 `Database.execute` 行为一致,均抛 `UnsupportedOperationError`,由 `main` / `run_batch` 翻译为退出码 4。
- 不实现 UNIQUE 索引 / 多列索引 / 表达式索引 / 索引提示 / 哈希 / GiST(留给后续 change);REPL / batch 内可以使用 WP05 既定 `CREATE INDEX` / `DROP INDEX` 与单列 B-tree 索引。
- 不修改 `Database` / `QueryResult` / `TinyDBError` 公共 API 形态、`Database.open(path)` / `Database.close()` / `Database.execute(sql)` 公共契约、WP00 既定七条内部边界的依赖方向、Python 包的零运行时三方依赖。
- 不修改 `tinydb-proposal.md`;`tinydb-proposal.md` In Scope 已包含"CLI/REPL 交互界面",Out of Scope 仅排除"网络/客户端-服务器模式",WP07 在 proposal 既定 In Scope 内落地,不动 proposal 文档。
- 不实现 REPL 内的 `.tables` / `.schema` / `.dump` / `.read` 等 SQLite dot-commands;WP07 阶段 REPL 仅接受 SQL(包含 `CREATE TABLE` / `DROP TABLE` / `CREATE INDEX` / `DROP INDEX` / `INSERT` / `UPDATE` / `DELETE` / `SELECT` / `BEGIN` / `COMMIT` / `ROLLBACK` 等 WP01-WP06 既定合法语句),以 `exit` / `quit` / EOF 退出;`.` 开头的输入按字面量作为 SQL 调 `Database.execute`,由 parser 抛 `SQLDiagnostic` → `InputError` 翻译。
- 不实现 CLI 的国际化 / 本地化(留给后续 change);提示符与错误信息均为英文常量字符串;不引入 `gettext` / `locale` 模块。
- 不实现 CLI 的配置文件 / 环境变量支持;`tinydb` 没有 CLI 配置文件,也不读 `TINYDB_*` 环境变量;所有配置通过命令行参数(`<db_path>` / `--sql` / `--continue-on-error` / `--version` / `--help`)传递。
- 不实现 `Database.close()` 的回滚语义(留给后续 change);CLI 退出时 `Database.close()` 仅 flush storage,不主动 ROLLBACK active 事务;若 REPL 退出时仍处于 `multi-line` 模式(用户输入 EOF 而未输入 `COMMIT` / `ROLLBACK`),active 事务的 `BeginRecord` 与 `*Record` 保留在 WAL,`Database.open` 启动时 `TransactionManager.recover()` 会按 WP06 既定 UNDO 路径反向 apply,与 WP06 行为一致。
- 不实现 CLI 内的 shell-style 命令补全 / heredoc / 多行字符串字面量(`'...'` / `"..."` 跨行);REPL / batch 输入是纯文本行,WP07 阶段不实现引号串跨行合并,字符串字面量必须在单行内闭合。

## Decisions

### 1. CLI 模块结构:REPL 类 + run_repl / run_batch / main + 渲染器

`tinydb.cli` 内部由以下符号组成,均为模块内私有符号,`__all__ = []` 防止被 `from .cli import *` 拉出:

- `REPL`:`cmd.Cmd` 的子类,持有 `Database` 句柄,提供 `default(line: str) -> None`(把非空行路由到 `Database.execute` 并渲染结果 / 错误)、`do_exit(*args) -> bool` / `do_quit(*args) -> bool`(返回 `True` 让 `cmd.Cmd.cmdloop` 退出)、`emptyline() -> None`(空行不重复上一条命令,直接返回等待下一条);REPL 维护 `self._mode: Literal["single", "multi"]` 与 `self._buffer: list[str]`;`default` 根据 `self._mode` 决定"立即送 execute"或"累积到 buffer";提示符由 `self.prompt` 暴露(`cmd.Cmd` 用 `self.prompt` 字符串作为每次读行前打印的提示符),`tinydb> ` 与 `tinydb*> ` 通过修改 `self.prompt` 切换;REPL 在 `cmd.Cmd.cmdloop` 内通过 `input(self.prompt)` 读行(由 Python 标准库提供,不引入 `readline`)。
- `run_repl(database, *, input_stream=None, output_stream=None, error_stream=None) -> int`:构造 `REPL(database, ..., input_stream, output_stream, error_stream)` 并 `repl.cmdloop()`;`input_stream` / `output_stream` / `error_stream` 默认是 `sys.stdin` / `sys.stdout` / `sys.stderr`,但允许测试注入 `io.StringIO` 替代;REPL 退出(EOF / `exit` / `quit`)时返回 0;`KeyboardInterrupt` 由 `cmd.Cmd.cmdloop` 内部捕获并 re-display prompt,REPL 不再额外处理(沿用 `cmd.Cmd` 既定行为)。
- `run_batch(database, sql_text, *, continue_on_error, output_stream=None, error_stream=None) -> int`:把 `sql_text` 按行扫描 + 行尾 `;` 切分 + 整行注释跳过,逐条调 `Database.execute`,成功路径 `format_query_result(result) + "\n"` 写 `output_stream`,失败路径 `format_tinydb_error(error) + "\n"` 写 `error_stream`;`continue_on_error` 控制 fail-fast vs 收集失败。
- `format_query_result(result: QueryResult) -> str`:把 `QueryResult` 渲染为人类可读文本(详见 Goal-5);列宽对齐由 `_column_widths` 内部 helper 计算。
- `format_tinydb_error(error: TinyDBError) -> str`:把 `TinyDBError` 渲染为 `"{ClassName}: {str(error)}"` + 可选 `cause:` 链(详见 Goal-6);递归深度上限 3,非 `TinyDBError` 不递归,循环引用不展开(用 `_seen: set[int]` 跟踪 `id(error)`)。
- `exit_code_for_error(error: BaseException) -> int`:把 `TinyDBError` 子类 / `argparse.ArgumentError` / `OSError` 翻译为整数退出码(详见 Goal-7)。
- `main(argv: Optional[Sequence[str]] = None) -> int`:argparse 入口,处理 `tinydb <db_path> [options]` 语法;`<db_path>` 与 `--sql` 同时存在时,先 `Database.open(path)`,再对 `--sql` 文件内容跑 `run_batch`;`<db_path>` 与 `--sql` 都缺失时返回 2(usage 错误);`--version` / `--help` 优先级最高,不打开任何数据库;`--sql -` 时 `main` 读 `sys.stdin.read()` 整段文本传给 `run_batch`;`main` 自身不直接读 SQL,SQL 文本由 `main` 读 `--sql` 文件 / stdin 后传给 `run_batch`。

替代方案:把 REPL 写成 `cmd.Cmd` 子类 + `do_<keyword>` 分发(`do_select(self, line) -> None` 等)。会让每个 top-level 关键字都需要单独的 `do_<kw>` 方法,且 `cmd.Cmd` 的 `do_<kw>` 把行首的 `kw` 之后的剩余内容作为参数,与 REPL 期望的"完整 SQL 字符串"不一致;另外 `do_<kw>` 命名空间与 SQL 关键字冲突,会导致 `do_select` 与 `SELECT` SQL 语句的输入 / 输出混淆,与"REPL 把每行整段作为 SQL 字符串"的目标不符,故不采用。

替代方案:不用 `cmd.Cmd`,纯手写 `while True: line = input(prompt); ...` 循环。会更直接地控制 EOF / KeyboardInterrupt / 多行累积,但需要在 REPL 内手写 `print(prompt, end="", flush=True)` + `input()` + `print()` 的细节;沿用 Python 标准库 `cmd.Cmd` 的成熟 REPL 循环更稳定,且 `cmd.Cmd` 本身已处理好 EOF / KeyboardInterrupt / 空行重复命令,故采用 `cmd.Cmd` 子类。

### 2. `tinydb.__main__.py` 与 `[project.scripts]` 共享 `main(argv)`

`tinydb/__main__.py` 仅为一个三行文件:

```python
from .cli import main
raise SystemExit(main())
```

`__main__` 入口不接收 `argv` 参数,直接由 `main(None)` 让 `argparse` 走 `sys.argv[1:]` 默认路径。`pyproject.toml` 的 `[project.scripts]` 条目 `tinydb = "tinydb.cli:main"` 由 setuptools / pip 在 `pip install .` 时生成 `tinydb` console script(实际可执行文件位于 `bin/tinydb` 或 `Scripts/tinydb.exe`,内容是 `import sys; from tinydb.cli import main; sys.exit(main())` 或等价包装),与 `__main__` 共享同一 `main` 函数实现。`tests/test_cli_python_m_entry.py` 通过 subprocess 调 `python -m tinydb --version` 与 `tinydb --version`,断言两个输出的 `tinydb 0.1.0` banner 完全一致(包括 `__main__` 入口 banner 与 console script banner 在 `--version` 模式下都走 `main` 的同一分支)。

替代方案:让 `__main__` 与 `[project.scripts]` 调用不同的 wrapper 函数。会引入两条并行入口路径,`--version` / `--help` 输出难以保证完全一致,故不采用。

替代方案:不引入 `[project.scripts]`,只保留 `python -m tinydb` 入口。会让 `pip install .` 之后 `tinydb <db_path>` 不能直接调用,用户必须记得 `python -m tinydb`,与 WP00 既定"CLI / REPL 交互界面"的可达性承诺不符,故不采用。

### 3. REPL 多行事务模式的状态机

`REPL` 内部维护 `self._mode: str = "single"`(取值为 `"single"` 或 `"multi"`)与 `self._buffer: list[str] = []`;`self.prompt` 字符串根据 `self._mode` 切换:

- `single` 模式: `self.prompt = "tinydb> "`,每行非空行立即调 `Database.execute(line)`,空行忽略;若 `Database.execute(line)` 返回 `QueryResult(columns=(), rows=(), affected_rows=0)` 且 `line.strip().upper() == "BEGIN"`,则 `self._mode = "multi"`,`self.prompt = "tinydb*>"`(注:WP07 阶段没有可靠的方法从 `QueryResult` 判断"是 BEGIN"还是"是空 DML",所以改为在 `default` 内显式判断 `line.strip().upper()` 字符串;详见 Goal-3)。
- `multi` 模式: 每行非空行累积到 `self._buffer`;若行去除前后空白后等于 `COMMIT` 或 `ROLLBACK`(大小写敏感,与 WP06 既定 `BEGIN` / `COMMIT` / `ROLLBACK` 关键字一致),把 `self._buffer` 拼成单条 SQL 调 `Database.execute`,清空 `self._buffer`,切回 `single` 模式;否则把行内容追加到 `self._buffer`(`self._buffer.append(line)`);若累积的行末尾以 `;` 结尾(WP07 简化:只检测"行的非空白末尾字符是 `;`"),把 `self._buffer` 拼成单条 SQL 调 `Database.execute`(去掉末尾 `;`),清空 `self._buffer`,但 REPL 仍停留在 `multi` 模式(等下一条 `COMMIT` / `ROLLBACK`)。
- 异常路径: `Database.execute(line)` 在 `single` 模式抛 `TinyDBError` 时,`format_tinydb_error` 写 `error_stream`,REPL 留在 `single` 模式;`Database.execute("BEGIN")` 失败时 REPL 留在 `single` 模式且不切换提示符;`Database.execute(<multi-line buffer>)` 在 `multi` 模式抛 `TinyDBError` 时,`format_tinydb_error` 写 `error_stream`,REPL 切回 `single` 模式(把 `self._buffer` 清空,避免后续 `single` 模式污染);`COMMIT` / `ROLLBACK` 之外的行包含 `TinyDBError` 时(例如 `INSERT` 写错),REPL 仍停留在 `multi` 模式等待 `COMMIT` / `ROLLBACK`(与"事务内错误不破坏事务边界"语义一致)。
- `BEGIN` 之外的非 SQL 输入(例如空行 / `exit` / `quit` / EOF)不影响 REPL 模式:`exit` / `quit` / EOF 强制退出 REPL 并返回 0,即使当前在 `multi` 模式;`Database.open` 启动时 `self._mode = "single"` 与 `self._buffer = []`。

替代方案:在 `BEGIN` 之后用 `;` 作为行内语句分隔符,允许一行内多条 SQL(例如 `INSERT ...; INSERT ...; INSERT ...`)。会让 REPL 难以判断"用户是否还要继续输入";沿用"每行累积 + 行尾 `;` 切分"的简化规则,与 batch 模式的语句切分保持一致,故采用每行一条 SQL(行尾 `;` 可选)。

替代方案:让 `BEGIN` 的检测依赖 `QueryResult` 的 `affected_rows == 0` 与 `columns == ()`(`BEGIN` 成功路径返回 `QueryResult((), (), 0)`,与 `CREATE TABLE` / `DROP TABLE` 等 DDL 失败路径或空 `INSERT` 难以区分)。会让 `CREATE TABLE` 误触发多行模式,故不采用 `QueryResult` 启发式检测,改为在 REPL 内部显式 `line.strip().upper() == "BEGIN"` 字符串匹配。

### 4. `run_batch` 的语句切分与注释处理

`run_batch` 把 `sql_text` 按行扫描:

```python
def _split_statements(sql_text: str) -> list[str]:
    statements: list[str] = []
    current: list[str] = []
    for raw_line in sql_text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            # Blank line: skip unless mid-statement
            if current:
                current.append("")  # preserve newline inside statement
            continue
        if stripped.startswith("--") or stripped.startswith("#"):
            # Whole-line comment: skip
            continue
        current.append(line)
        if line.rstrip().endswith(";"):
            statements.append("\n".join(current).rstrip().rstrip(";").strip())
            current = []
    if current:
        tail = "\n".join(current).strip()
        if tail:
            statements.append(tail)
    return statements
```

切分规则:

- 按 `splitlines()` 按行扫描,每行去除右侧空白(保留前导空白用于缩进展示)。
- 空行 / 纯空白行:跳过(不影响语句累积)。
- 以 `--` 或 `#` 开头的整行(去除前导空白后):跳过(整行注释)。
- 其他行:追加到 `current` 缓冲;若该行去除右侧空白后以 `;` 结尾,把 `current` 拼成单条 SQL,去除末尾 `;`,追加到 `statements`,清空 `current`。
- 扫描结束后若 `current` 仍有内容(没有以 `;` 结尾),把 `current` 拼成单条 SQL 追加到 `statements`(`run_batch` 接受"无 `;` 结尾的 SQL 也能运行")。
- `current` 内的空行被保留(`current.append("")`),允许 SQL 跨多行(例如 `INSERT INTO t (\n  id,\n  name\n) VALUES (...)`),与 SQLite shell 行为一致。

替代方案:用正则 / `sqlparse` 等第三方库切分。`sqlparse` 是第三方库,违反"零三方依赖"约束;正则切分无法正确处理引号字符串内的 `;` 与行内 `--` 注释,会切错;沿用"按行扫描 + 整行注释跳过 + 行尾 `;` 切分"的简化规则,与 SQLite shell 行为一致,故采用该方案。

替代方案:让 `run_batch` 直接读文件 / stdin(把 `run_batch(database, sql_path)` 简化为"读文件 + 切分 + execute")。会让 `run_batch` 与 `main` 的职责重叠(读 SQL 文本是 `main` 的职责,`run_batch` 接受已读好的 `sql_text` 字符串更易于测试),故保持 `run_batch` 接收字符串。

### 5. `format_query_result` 的列宽计算与渲染

`format_query_result` 内部按以下顺序渲染:

1. 若 `result.rows` 为空且 `result.affected_rows == 0`,直接返回 `"(empty result)\n"`(不打印表头 / 分隔线)。
2. 否则计算每列宽度:`widths[i] = max(len(header), max(len(str(row[i])) for row in rows))`,其中 `len(s)` 对 ASCII 字符返回 1,对中文等非 ASCII 字符返回 2(用 `unicodedata.east_asian_width` 判宽;`W` / `F` 视为 2,`Na` / `H` / `N` / `A` 视为 1;非 ASCII 但 east_asian_width 返回 `A` 的视为 1);列宽加 2 作为最小列宽(每列左右各加 1 空格)。
3. 渲染表头:`" | ".join(header.ljust(widths[i]) for i, header in enumerate(result.columns)) + "\n"`。
4. 渲染分隔线:`"-+-".join("-" * widths[i] for i in range(len(result.columns))) + "\n"`。
5. 渲染每行:`" | ".join(str(value_or_NULL).ljust(widths[i]) for i, value_or_NULL in enumerate(row)) + "\n"`,其中 `value_or_NULL` 是 `_render_value(value)` helper 的返回值(`None` → `"NULL"`,`True` → `"TRUE"`,`False` → `"FALSE"`,`bytes` → `f"<bytes: {len(value)}>"`,其他 → `str(value)`)。
6. 渲染摘要行:`f"({len(result.rows)} rows affected)\n"` 若 `result.rows` 非空;`f"({result.affected_rows} rows affected)\n"` 若 `result.rows` 为空且 `result.affected_rows > 0`;`(empty result)\n` 若 `result.rows` 为空且 `result.affected_rows == 0`。

替代方案:用 `tabulate` / `prettytable` 等三方库渲染。违反"零三方依赖"约束,故不采用。

替代方案:把所有列宽固定为 16,简化渲染逻辑。会让长字符串(例如长 `TEXT` 列)被截断或换行,影响可读性;按列内容动态计算宽度更可读,故采用动态列宽。

### 6. `format_tinydb_error` 的 `__cause__` 链递归

`format_tinydb_error` 内部维护 `_seen: set[int]`(从外部传入或作为模块级全局,避免循环引用),按以下顺序渲染:

```python
def format_tinydb_error(error: TinyDBError, *, max_depth: int = 3) -> str:
    seen: set[int] = set()
    parts: list[str] = []
    current = error
    for depth in range(max_depth + 1):
        if id(current) in seen:
            break
        seen.add(id(current))
        parts.append(f"{type(current).__name__}: {current}")
        cause = current.__cause__
        if not isinstance(cause, TinyDBError):
            break
        current = cause
    return "; ".join(parts)
```

`max_depth = 3`(主消息 + 最多 3 层 `cause:` 后缀,共 4 条消息);非 `TinyDBError` 类型的 `__cause__` 不递归;`id(error)` 跟踪避免循环引用;返回字符串不末尾加 `\n`(`main` / `run_batch` 自行加 `\n` + 末尾空行)。

替代方案:递归到固定深度(例如 `for _ in range(3): current = current.__cause__`)。递归实现在 Python 内更易理解,但需要额外的递归终止条件(`cause is None` / `isinstance(cause, TinyDBError) == False` / `id(cause) in seen`);用迭代 + `seen` 集合更清晰,故采用迭代。

替代方案:在末尾追加一个空消息(例如 `"cause: "`)。会让 stderr 输出末尾出现一个孤立的 `cause: `,影响可读性,故不采用空消息后缀。

### 7. 退出码映射:集中到 `exit_code_for_error`

`exit_code_for_error(error: BaseException) -> int` 是退出码字面量的唯一来源:

```python
_EXIT_CODES: dict[type[BaseException], int] = {
    InputError: 2,
    StateError: 2,
    ConstraintError: 2,
    StorageError: 3,
    UnsupportedOperationError: 4,
    InternalError: 5,
}

def exit_code_for_error(error: BaseException) -> int:
    if isinstance(error, argparse.ArgumentError):
        return 2
    if isinstance(error, OSError):
        return 3
    for cls, code in _EXIT_CODES.items():
        if isinstance(error, cls):
            return code
    return 5  # 未知 / 其他 TinyDBError
```

`main` / `run_batch` / `run_repl` 调 `exit_code_for_error(error)` 取得退出码,**不在自身源码内出现 `2` / `3` / `4` / `5` 字面量**(测试断言该不变式);`os._exit` / `sys.exit` / `raise SystemExit` 接收的退出码字面量 `0` 与 `2`(argparse 自身 usage 错误)是 `argparse` 库约定,允许出现在 `main` 内。

替代方案:让 `main` / `run_batch` 各自维护 `if isinstance(error, InputError): return 2; if isinstance(error, StateError): return 2; ...`。会重复多份错误类型到退出码的映射,违反 DRY;集中到 `exit_code_for_error` 便于测试 + 维护,故采用集中映射。

### 8. `main` 的 argparse 入口与 stdin / 文件读取

`main(argv)` 内部用 `argparse.ArgumentParser` 构造:

```python
parser = argparse.ArgumentParser(
    prog="tinydb",
    description="tinydb interactive REPL and batch mode",
)
parser.add_argument("db_path", nargs="?", help="Path to the .db file")
parser.add_argument("--sql", metavar="FILE", help="Run statements from FILE (- for stdin) instead of REPL")
parser.add_argument("--continue-on-error", action="store_true", help="Continue batch processing after an error")
parser.add_argument("--version", action="store_true", help="Print the tinydb version and exit")
```

`main` 按以下优先级处理:

1. 若 `argv` 包含 `--version`,打印 `tinydb 0.1.0` 到 `output_stream`,返回 0;`--help` 由 `argparse` 自动处理(打印 usage 到 `output_stream`,返回 0)。
2. 若 `db_path` 缺失:argparse 抛 `SystemExit`(usage 错误),`argparse` 默认退出码 2;`main` 不捕获 `SystemExit`,让其传播(沿用 argparse 约定)。
3. 否则调 `database = Database.open(db_path)`;若抛 `TinyDBError` / `OSError`,`format_tinydb_error(error)` 写 `error_stream` 并返回 `exit_code_for_error(error)`(通常是 3)。
4. 若 `args.sql is None`:调 `run_repl(database)`,返回其返回值。
5. 否则读 `--sql` 指向的文件:
   - `args.sql == "-"`:`sql_text = sys.stdin.read()`。
   - 其他:`sql_text = open(args.sql, "r", encoding="utf-8").read()`;`open` 失败抛 `OSError` / `StorageError` → `format_tinydb_error` 写 `error_stream` + 返回 `exit_code_for_error(error)`(通常是 3)。
6. 调 `run_batch(database, sql_text, continue_on_error=args.continue_on_error)`,返回其返回值。
7. `main` 在步骤 4 / 6 返回后调 `database.close()`(用 `try/finally` 保证 close 总会执行)。

替代方案:让 `main` 不调 `Database.open`,把 `db_path` 解析推迟到 `run_repl` / `run_batch` 内部。会让 `db_path` 解析失败(例如文件不存在)的退出码与 REPL / batch 内部错误的退出码难以统一(`run_repl` / `run_batch` 已经处理 `Database.execute` 抛 `StorageError`,但 `Database.open` 失败需要在 `main` 单独处理);`main` 集中处理 `Database.open` 让退出码映射更清晰,故采用 `main` 集中打开。

### 9. 依赖方向:CLI 仅依赖包根 + stdlib

`tinydb.cli` 的 `import` 列表严格限定为:

```python
import argparse
import cmd
import dataclasses
import io
import os
import sys
import typing
import unicodedata
from typing import Any, Callable, Iterator, Literal, Optional, Sequence, TextIO

from tinydb import Database, QueryResult, TinyDBError
from tinydb import (
    InputError, StateError, ConstraintError, StorageError,
    UnsupportedOperationError, InternalError,
)
```

**不** import `tinydb.parser` / `tinydb.catalog` / `tinydb.storage` / `tinydb.executor` / `tinydb.index` / `tinydb.transaction` / `tinydb.database`;**不** import `tinydb.__main__`(`__main__` import `cli`,CLI 不反向 import `__main__`);`tinydb.cli.__all__ = []`,防止 `from tinydb.cli import *` 拉出任何符号;`tinydb/__init__.py` 不 import `tinydb.cli`(CLI 是入口点,不是库 API;`import tinydb` 不应触发 CLI 模块加载)。

`tests/test_module_boundaries.py` 在 WP07 阶段新增 `tinydb.cli` 边界用例:

- 枚举 `tinydb.cli` 的 module-level `import` 列表,断言每个 import 属于 `tinydb`(`Database` / `QueryResult` / `TinyDBError` + 公开子类)或 `argparse` / `cmd` / `dataclasses` / `io` / `os` / `sys` / `typing` / `unicodedata` 或 Python 标准库其他允许模块。
- 断言 `tinydb.executor` / `tinydb.transaction` / `tinydb.parser` / `tinydb.catalog` / `tinydb.storage` / `tinydb.index` / `tinydb.database` 的 module-level imports 不包含 `tinydb.cli` 或 `tinydb.__main__`。
- 断言 `tinydb.__main__` 的 imports 仅为 `tinydb.cli.main` + `SystemExit`(`SystemExit` 是 builtin,不需要 `import`)。

替代方案:让 `tinydb.cli` 通过 `tinydb.database` 间接访问 `Storage` / `TransactionManager` 引用,用于 batch 模式下的进度显示或 REPL 提示符的 `*` 个数(WP07 不需要)。会让 CLI 持有内部模块引用,违反"`cli` depends only on the public database API"边界,故严格禁止。

替代方案:让 `tinydb.cli` 与 `tinydb.__main__` 互相 import(`__main__` 用 `cli.main`,`cli` 用 `__main__.some_helper`)。会引入循环 import 风险,故保持单向 `__main__ → cli`。

### 10. 公共 API 与 zero-runtime-dependency 不变

`tinydb/__init__.py` 的 `__all__` 在 WP07 阶段保持 `["ConstraintError", "Database", "InputError", "InternalError", "QueryResult", "StateError", "StorageError", "TinyDBError", "UnsupportedOperationError"]`,不追加 `cli` / `REPL` / `run_repl` / `run_batch` / `main` / `format_query_result` / `format_tinydb_error` / `exit_code_for_error` 等任何新符号;`pyproject.toml` 的 `dependencies = []` 保持不变;`pyproject.toml` 追加 `[project.scripts]` 条目 `tinydb = "tinydb.cli:main"`(`setuptools` 解析 `tinydb.cli:main` 引用为 `tinydb` 包内的 `tinydb.cli.main` 函数,不需要额外依赖);`requires-python = ">=3.9"` 不变(CLI 用的 `argparse` / `cmd` / `dataclasses` / `unicodedata` 都在 Python 3.9 之前就稳定存在)。

`tests/test_api_contract.py` 断言 `tinydb.__all__` 在 WP07 前后集合相等;`tests/installed_distribution_contract.py` 在临时源拷贝 + 隔离环境下 `pip install .`,断言 `which tinydb` 能找到 console script 且 `tinydb --version` 输出 `tinydb 0.1.0`,同时 `python -m tinydb --version` 在同环境下输出相同 banner。

替代方案:让 `tinydb.__init__.py` 暴露 `run_repl` / `run_batch` / `main` 作为公开 API。会让 CLI 模块加载副作用(`import tinydb` 触发 `argparse` 等模块加载)污染库使用,与"CLI 是入口点而非库 API"定位冲突,故 CLI 符号不进入包根公共导出。

### 11. 边界与依赖方向(总览)

- `tinydb.cli`:仅依赖 Python 标准库 + 包根 `tinydb`(`Database` / `QueryResult` / `TinyDBError` + 公开子类);不 import 任何其他 `tinydb.*` 模块;`__all__ = []`。
- `tinydb.__main__`:仅依赖 `tinydb.cli.main` + `SystemExit`(builtin);不重复实现 CLI 行为。
- `tinydb.parser` / `tinydb.catalog` / `tinydb.storage` / `tinydb.executor` / `tinydb.index` / `tinydb.transaction` / `tinydb.database`:不感知 CLI 存在,不 import `tinydb.cli` 或 `tinydb.__main__`,module-level imports 集合不变。
- `tinydb.__init__.py`:`__all__` 不追加 CLI 符号;`import tinydb` 不触发 `tinydb.cli` 加载。
- `pyproject.toml`:追加 `[project.scripts]` 条目 `tinydb = "tinydb.cli:main"`;`dependencies = []` 不变;`requires-python = ">=3.9"` 不变;`setuptools.packages.find` 仍只 include `tinydb*`(包含新 `tinydb/__main__.py`)。

替代方案:让 `tinydb.cli` 在 module 顶部 import `tinydb.database` 拿到 `Database` 引用,而不是 from package root import。会让 CLI 持有 `database` 模块引用,违反"only public package surface"约束;沿用 `from tinydb import Database`(包根公共面),不 import `database` 模块,故严格遵守依赖方向。

## Risks / Trade-offs

- [REPL 不实现 `.tables` / `.schema` / `.dump` / `.read` 等 SQLite dot-commands] → 用户需要用 `SELECT * FROM sqlite_master` 等查询代替;文档明示该限制。后续若需要可单独一个 change 增加。
- [REPL 不实现 `readline` 行编辑 / 历史记录 / 自动补全] → REPL 在交互终端下行为简陋(无 ↑↓ 历史,无 Tab 补全);文档明示该限制;沿用 Python 标准库 `cmd.Cmd` 即可,无三方依赖。
- [REPL 多行模式仅支持一层 `BEGIN ... COMMIT` / `BEGIN ... ROLLBACK`,不支持 `SAVEPOINT` / 嵌套事务] → 在多行模式内 `BEGIN` 失败抛 `StateError`,REPL 把 `format_tinydb_error` 写 `error_stream` 并切回 `single-line` 模式,避免悬挂;若用户需要 `SAVEPOINT` / 嵌套事务,留给后续 change。
- [REPL 多行模式检测 `BEGIN` 依赖字符串 `line.strip().upper() == "BEGIN"`,不依赖 `QueryResult` 内容] → 字符串检测可能误判(`CREATE TABLE foo (BEGIN text)` 内含 `BEGIN` 字符串但被识别为关键字),但 `CREATE TABLE` 接收 DDL 是单条语句,REPL 不会进入多行模式;只有当用户输入纯 `BEGIN` 整行时 REPL 才切多行模式,误判窗口极小;`Database.execute("BEGIN")` 失败时 REPL 不会切多行模式,所以误判不会引入持久状态污染。
- [REPL 在 `BEGIN ... COMMIT` / `ROLLBACK` 之间收到 `;` 结尾的语句会立即执行,但 REPL 仍停留在多行模式,直到 `COMMIT` / `ROLLBACK`] → 与"事务内可发多条 DML"语义一致;若用户在 `BEGIN` 之后输入 `INSERT ...; INSERT ...;`,REPL 会逐条 `Database.execute` 并渲染结果,然后等待 `COMMIT`。
- [`run_batch` 不识别引号字符串内的 `;` 与行内 `--` 注释] → 简化切分逻辑;若用户的 SQL 在引号字符串内含 `;`(例如 `INSERT INTO t (name) VALUES ('a;b;c')`),`run_batch` 会错误地切为多条语句。文档明示该限制,要求用户在 batch 输入中避免引号字符串内的 `;`(或用空行 / 多行字符串分割);后续若需要可单独一个 change 引入完整 SQL token 化(需要 parser 复用)。
- [`format_query_result` 的列宽用 `unicodedata.east_asian_width` 计算,对组合字符 / emoji ZWJ 序列可能计算错误] → 与 `tabulate` 等三方库行为一致;`tests/test_cli_format.py` 用 ASCII 字符覆盖主要场景,中文 / emoji 的精确列宽留给后续 change。
- [`format_tinydb_error` 的 `__cause__` 链递归深度上限 3] → 满足"`__cause__` 链 1-3 层"的常见场景;深度 > 3 的链被截断,文档明示该限制;`tests/test_cli_format.py` 覆盖深度 0 / 1 / 2 / 3 / 4 五种情况。
- [退出码映射集中到 `exit_code_for_error` 但允许 `argparse` 自身在 `main` 内抛 `SystemExit` 的退出码 2] → argparse 退出码约定是 Python 标准做法,允许在 `main` 出现字面量 `2`(argparse 自身 usage 错误的退出码);`exit_code_for_error` 的退出码字面量是 `0` 之外的 `2` / `3` / `4` / `5`。
- [`tinydb` 不暴露 `tinydb.cli` 给 import star,但允许 `from tinydb.cli import main` 等显式 import] → 显式 import 仍可访问 CLI 内部符号,但 `from tinydb import *` 不会拉出;文档明示 CLI 是入口点,不是库 API。
- [REPL 退出时仍处于 `multi-line` 模式(active 事务)且用户输入 EOF → `Database.close()` 调用,active 事务的 `BeginRecord` 与 `*Record` 保留在 WAL,`Database.open` 启动时 `TransactionManager.recover()` 按 WP06 既定 UNDO 路径反向 apply] → 与"REPL 退出时强制 ROLLBACK"的语义不同;`Database.close()` 仅 flush storage,不主动 ROLLBACK;沿用 WP06 既定 recover 行为,文档明示 REPL EOF 退出等价于"未提交事务自然回滚"。
- [batch 模式在 `Database.open` 失败时仍写错误到 `error_stream` + 返回 3,但 `Database.open` 已经按 WP06 路径清理 storage 句柄] → 与 WP06 `Database.open` 失败路径一致(WAL corrupt 时 `Database.open` 关闭 storage 句柄 + 抛 `StorageError`),`main` 的 `Database.open` 失败处理不需要额外的 storage cleanup。
- [`tests/installed_distribution_contract.py` 在临时源拷贝 + 隔离环境运行 `pip install .` 验证 console script] → 隔离环境避免污染项目根 `build/` 与 `*.egg-info`,沿用 WP00-WP06 既定的"installation-sensitive changes"测试模式。

## Migration Plan

本 change 为新增能力,既存 `.db` 文件无需迁移(WP03 / WP04 / WP05 / WP06 旧文件可被 WP07 `Database.open` 打开并正常 REPL / batch,行为与 WP06 一致)。交付顺序:

1. 在 `tinydb/cli.py` 内填实 CLI:`format_query_result` / `format_tinydb_error` / `exit_code_for_error` 纯函数;`REPL` 类(`cmd.Cmd` 子类);`run_repl` / `run_batch` 入口;`main(argv)` argparse 入口;`__all__ = []`。
2. 新增 `tinydb/__main__.py`(内容: `from .cli import main; raise SystemExit(main())`)。
3. 在 `pyproject.toml` 追加 `[project.scripts]` 条目 `tinydb = "tinydb.cli:main"`。
4. 新增四类 CLI 测试(`tests/test_cli_format.py` / `tests/test_cli_repl.py` / `tests/test_cli_batch.py` / `tests/test_cli_main.py` / `tests/test_cli_python_m_entry.py`)。
5. 扩展 `tests/test_module_boundaries.py`(`tinydb.cli` 仅 import 包根 + stdlib + 其他 internal 模块不 import cli + `tinydb.__main__` 仅 import `tinydb.cli.main`)。
6. 扩展 `tests/test_api_contract.py`(`tinydb.__all__` 在 WP07 前后集合相等 + CLI 不修改 `Database` / `QueryResult` / `TinyDBError` 公共面)。
7. 扩展 `tests/installed_distribution_contract.py`(`pip install .` 后 `tinydb` console script 与 `python -m tinydb` 入口均可启动,`--version` 输出 `tinydb 0.1.0`,测试从临时源拷贝 + 隔离环境运行)。
8. 扩展 `tests/test_documentation.py`(`README.md` / `docs/architecture.md` 描述 `tinydb.cli` 边界(REPL + batch + 错误翻译 + `python -m tinydb` + `tinydb` console_script)、可达能力(REPL / batch / 多行事务 / 退出码映射)、继续明确不可达能力)。
9. 更新 `docs/architecture.md`:扩展 `cli` 段落为已落地的"REPL(`tinydb>` / `tinydb*>` 续行) + batch(`--sql` / `--continue-on-error`) + 错误翻译(`format_tinydb_error` 递归 `__cause__` 链 ≤ 3) + 退出码映射 + `python -m tinydb` 入口 + `tinydb` console_script + 严格仅依赖包根公共面"声明;`cli` 的 may import 清单为 `tinydb`(只 import `Database` / `QueryResult` / `TinyDBError` + 公开子类)+ Python 标准库;从 deferred clauses 移除"CLI / REPL behavior";deferred clauses 继续保留"网络服务 / 客户端-服务器 / 远程协议 / 并发 / MVCC / 隔离等级 / SAVEPOINT / 嵌套事务 / DDL 事务化 / JOIN / ALTER TABLE / 视图 / 触发器 / 外键 / 子查询 / INSERT INTO ... SELECT / 参数化 / 多语句批量"为不可达。
10. 更新 `README.md` 新增"CLI / REPL"小节描述 `tinydb <db_path>` 启动 REPL、`python -m tinydb <db_path>` 等价入口、`--sql <file>` batch 模式、`--continue-on-error` 行为、`SELECT` 输出格式、`TinyDBError` stderr 翻译、跨多行 `BEGIN ... INSERT ... COMMIT` 示例、`exit` / `quit` / EOF 退出;从"Current limitations"删除"CLI and REPL behavior"条目,继续明确不可达能力(网络服务 / 并发 / MVCC / SAVEPOINT / 嵌套事务 / DDL 事务化 / JOIN / ALTER TABLE / 视图 / 触发器 / 外键 / 子查询 / INSERT INTO ... SELECT / 参数化 / 多语句批量)。

回滚策略:删除 `tinydb/cli.py` 的 CLI 填实内容,恢复为单行占位;删除 `tinydb/__main__.py`;`pyproject.toml` 移除 `[project.scripts]` 条目;`docs/architecture.md` 把 `cli` 段落改回占位声明,把"CLI / REPL behavior"加回 deferred clauses;`README.md` 移除"CLI / REPL"小节并把"CLI and REPL behavior"加回"Current limitations";旧 WP03 / WP04 / WP05 / WP06 `.db` 文件无副作用(WP07 不修改 `.db` / `.db.wal` 文件格式),`Database.execute` 行为不变。

## Open Questions

无。
