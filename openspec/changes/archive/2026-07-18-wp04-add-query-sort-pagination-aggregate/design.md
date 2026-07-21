## Context

WP00 把 `tinydb` 划为 `parser` / `catalog` / `storage` / `executor` / `index` / `transaction` / `cli` 七条内部边界并确立 `Database` 公共组合根;WP01 在 `parser` 内提供 tokenizer / 手写递归下降 parser / 不可变定位 AST,已能解析 `SELECT [WHERE]` / `UPDATE ... WHERE` / `DELETE ... WHERE` 等语句形态,但 parser grammar 明确把 `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` / 聚合函数视为不支持子句(被解析层直接拒为 `InputError`);WP02 在 `catalog` 内引入 `ColumnType` / `ColumnConstraint` 枚举、不可变 `ColumnDefinition` / `TableSchema` 值对象以及 `validate_insert` / `validate_update` 入口;WP03 引入 `tinydb.storage` 的页式持久化与 `tinydb.executor` 的最小执行协调器,首次把 `CREATE TABLE` / `DROP TABLE` / `INSERT` / `UPDATE`(无 WHERE)/ `DELETE`(无 WHERE)接入 `Database.execute(sql)` 并持久化到 `.db`,但 `SELECT` 在 executor 一律抛 `UnsupportedStatementError`,`UPDATE` / `DELETE` 仍要求 `WHERE` 缺省(全表改写 / 全表删除),`ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` 在 parser grammar 之外仍被拒绝。

下游 WP05(B-tree 索引)、WP06(ACID 事务)、WP07(CLI/REPL)都以"已能读出过滤后的有序行集"为前提。本 change 在 `tinydb.parser` 内识别 `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` 与聚合函数,在 `tinydb.executor` 内引入 row-evaluation 子层把 parser AST 投影为 Python 原生值与布尔,把 `SELECT` 执行接入 `Database.execute(sql)` 并以 `QueryResult(columns, rows, affected_rows=0)` 返回,同时让 `UPDATE` / `DELETE` 接受 `WHERE` 子句并在过滤后的行集上生效。本阶段仍不引入索引加速、不引入事务、不引入 CLI/REPL。

## Goals / Non-Goals

**Goals:**

- 在 `tinydb.parser` 内识别 `SELECT [WHERE] [GROUP BY] [ORDER BY] [LIMIT N] [OFFSET N]`、`UPDATE ... WHERE ...`、`DELETE ... WHERE ...`,以及聚合函数 `COUNT(*)` / `COUNT(<expr>)` / `SUM(<expr>)` / `AVG(<expr>)`;原有 SELECT/UPDATE/DELETE 不带子句的形式行为不变,parser 仍不解析 `JOIN` / 子查询 / 公共表达式 / 索引提示。
- 在 `tinydb.executor` 内引入 row-evaluation 子层:对 `(row image, target schema)` 把 WHERE / GROUP BY / ORDER BY 表达式投影为 Python 原生值 / 布尔 / 聚合结果;不允许该子层访问 parser 内部模块、不允许访问 storage page、不允许抛 parser 异常、不允许抛出与 WP02 catalog 校验语义重叠的 `TypeMismatchError`(列值类型由 catalog 既定入口保证)。
- `SELECT` 执行走固定管线:解析投影 → 全表扫描 → WHERE 过滤 → GROUP BY 分组(可选,带聚合时必走)→ 投影列构造 → ORDER BY 排序(可选)→ LIMIT/OFFSET 截断(可选)→ 包装为 `QueryResult(columns=<投影列名元组>, rows=<投影值元组元组>, affected_rows=0)`。空结果集仍返回合法 `QueryResult`。
- `UPDATE` / `DELETE` 执行:对 `WHERE` 求值为 `True` 的行集合执行原 write 路径;无 `WHERE` 时维持 WP03 既定契约(全表改写 / 全表删除)。`affected_rows` 等于实际改写 / 删除的行数,never zero when at least one row matched.
- 新增内部异常:`tinydb.executor` 内部新增 `WhereEvaluationError` / `AggregateTypeError` / `AggregateEmptyGroupError`,`tinydb.parser` 内部聚合解析错误沿用既有 `SQLDiagnostic`;这些内部异常均继承 `Exception`、不进入包根公共导出、不继承 `TinyDBError`。
- `Database.execute(sql)` 走既有 `_map_internal_errors` 通道翻译新内部异常:`WhereEvaluationError` / `AggregateTypeError` / `AggregateEmptyGroupError` → 公共 `ConstraintError`;parser 抛出的 `LIMIT` / `OFFSET` 非整型字面量等错误(由 `_map_parser_errors` 翻译为 `InputError`);`__cause__` 始终保留。
- 新增 parser / executor / 数据库集成测试,覆盖 SELECT 投影与 `QueryResult` 形状、`WHERE` 在 SELECT/UPDATE/DELETE 上的正负路径、ORDER BY 升降序、LIMIT/OFFSET 边界、COUNT/SUM/AVG 与 GROUP BY 的组合、错误翻译与 `__cause__` 保留。
- 扩展 `tests/test_module_boundaries.py`,断言 `tinydb.parser` 仍不导入 `executor` / `catalog` / `storage` / `index` / `transaction` / `cli` / `Database`,`tinydb.executor` 仍不导入 `cli` / `index` / `transaction` / `database` / 包根,新增的 row-evaluation 子层不接触 parser 内部模块。
- 更新 `docs/architecture.md` 与 `README.md`,描述 executor 内部的 row-evaluation 子层、parser 新子句、当前可达的 SELECT/WHERE/ORDER BY/LIMIT/OFFSET/GROUP BY/聚合,仍不可达 B-tree 索引 / 事务 / CLI。

**Non-Goals:**

- 不实现 B-tree 索引(留给 WP05);`SELECT` 在本阶段仅做全表扫描 + 行级 WHERE,不引入索引加速、查询计划或代价估算。
- 不实现 `BEGIN` / `COMMIT` / `ROLLBACK` 的执行(留给 WP06);事务语句在 parser 仍只生成 AST,`Database.execute` 收到后仍抛 `UnsupportedOperationError`。
- 不实现 CLI / REPL(留给 WP07);不实现 `ALTER TABLE`、视图、触发器、外键、`JOIN`、子查询、`INSERT INTO ... SELECT`、参数化语句或多语句批量。
- 不实现并发控制、文件锁、多进程 / 多线程安全或网络服务;`.db` 文件仍为单进程顺序写。
- 不修改 catalog 既有 schema / 验证入口;不修改 storage 既有 page / record / flush 接口(SELECT 仅消费 `storage.iter_rows`,不引入新 storage API)。
- 不修改 `Database` 公共 API 形态与 zero-runtime-dependency;`QueryResult` 的 `columns` / `rows` / `affected_rows` 三字段语义在 WP00 已确立,本 change 仅扩展 `columns` / `rows` 的非空使用方式。

## Decisions

### 1. Parser 增量:`SELECT` 增加 ORDER BY / LIMIT / OFFSET / GROUP BY 与聚合函数

`SelectStatement` 在 WP01 已是 `frozen=True` 的 dataclass,字段为 `projections: Tuple[Expression, ...]` / `table: Identifier` / `where: Optional[Expression]`。本 change 通过下述方式扩展(不破坏现有 AST 节点):

- `SelectStatement` 新增可选字段 `group_by: Tuple[Identifier, ...] = ()`、`order_by: Tuple["OrderByItem", ...] = ()`、`limit: Optional[int] = None`、`offset: Optional[int] = None`,全部默认空值,旧 AST 构造代码不受影响。
- 新增 `OrderByItem(AstNode)` frozen dataclass:`expression: Identifier` / `direction: Literal["ASC", "DESC"]`(`ASC` 为默认)。
- 新增聚合表达式 AST 节点:
  - `CountStar(AstNode)`:无字段,表示 `COUNT(*)`。
  - `AggregateFunction(AstNode)`:`name: Literal["COUNT", "SUM", "AVG"]` / `argument: Expression` / `is_star: bool`,覆盖 `COUNT(expr)` / `SUM(expr)` / `AVG(expr)`。
- parser 语法层面:
  - `SELECT` 子句尾部可选追加 `GROUP BY <ident>(, <ident>)*`,只接受标识符,不允许别名或表达式;`GROUP BY` 后可继续追加 `ORDER BY` / `LIMIT` / `OFFSET`。
  - `ORDER BY <ident> [ASC|DESC] (, <ident> [ASC|DESC])*`,只接受列名(非聚合表达式)。
  - `LIMIT <unsigned_int_literal>` 与 `OFFSET <unsigned_int_literal>` 都要求非负整型字面量(由 parser 解析阶段直接拒绝 `1.5` / `-1` / `NULL`);`LIMIT` 在 `ORDER BY` 之后,`OFFSET` 在 `LIMIT` 之后。
  - 聚合函数作为 projection 项出现时,`SELECT` 必须出现 `GROUP BY`(parser 在语法层强制:出现 `COUNT`/`SUM`/`AVG` 但没有 `GROUP BY` 时,抛 `SQLDiagnostic(category="syntax")`);无 `GROUP BY` 的 `SELECT` 仅允许 `*` 与标识符投影。
- parser 仍不解析 `JOIN` / `UNION` / 子查询 / `HAVING` / `DISTINCT` / 别名;若出现则抛 `SQLDiagnostic`。

替代方案:扩展现有 `Expression` 类型枚举表达聚合子句。会让所有 expression 解析路径都需要处理聚合语义,且让 WHERE 表达式求值需要额外判断"是否聚合语境",教学与正确性收益不抵复杂度,故不采用。

### 2. Executor 引入 row-evaluation 子层(同模块私有函数)

`tinydb.executor` 新增纯函数子层(不拆为新模块),仅依赖 catalog 值对象与 Python 标准库:

- `evaluate_where(where_expr, row_values, schema) -> bool`:接受 `Optional[Expression]`、`Tuple[Any, ...]`、`TableSchema`,返回 Python `bool`;`None` 表达式视为永真。
- `evaluate_expression(expr, row_values, schema, *, allow_aggregates: bool) -> Any`:接受 `Expression`、row values、schema 与聚合允许位,返回 Python 原生值;在 `allow_aggregates=False` 路径中遇到 `CountStar` / `AggregateFunction` 抛内部 `WhereEvaluationError`(因为该位置不应出现聚合)。
- `aggregate_group(rows, group_keys, schema, aggregates) -> Tuple[Tuple[Any, ...], Tuple[Any, ...]]`:接受行列表、`Tuple[Identifier, ...]`、schema、聚合投影 AST,返回 `(group_key_values, aggregate_values)`。
- `compare_values_for_order(left, right, type_) -> int`:接受两 Python 原生值与列类型,返回 -1 / 0 / 1,处理 `INT` / `FLOAT` / `TEXT` 的字典序与 `BOOL` 的 `False < True`;`None` 视为大于任何非空值(`NULLs last`),与 SQLite / PostgreSQL 的默认 `NULLS LAST` 一致。
- 子层不导入 parser / storage / index / transaction / cli / database;子层抛出的内部异常全部继承 `Exception`,由 `Database` 边界翻译。

替代方案:把 row-evaluation 拆成独立 `tinydb.roweval` 模块。可读性更好但模块数膨胀且会被 parser 测试间接依赖,本阶段留在 executor 内即可。

### 3. SELECT 执行管线与顺序

`executor.execute_select(database, statement) -> QueryResult` 的固定执行顺序:

1. 通过 `catalog.get_table(name)` 解析目标表;不存在抛 `UnknownTableError`(沿用 WP03 既定翻译为 `StateError`)。
2. 通过 `storage.iter_rows(table_name)` 物化 `(rowid, row_bytes)` 列表;对每行调用 `_deserialize_row_from_storage` 得到 `Tuple[Any, ...]` 行值。
3. 若 `statement.where is not None`,用 `evaluate_where` 过滤行值;否则保留全部行。
4. 若 `statement.group_by` 非空(或 projections 中出现 `CountStar` / `AggregateFunction`):按 `group_by` 列值分组,对每组计算每条 aggregate projection;若无 `GROUP BY` 且出现 aggregate,parser 在语法层已经拒绝,故正常路径不会到达;executor 仍保留一道防御性 `WhereEvaluationError` 检查,在 `has_aggregates and not statement.group_by` 时显式抛错,以防未来 parser 增量破坏此不变量。
5. 投影阶段:对每行(或每组)按 `statement.projections` 顺序取值,产出 `Tuple[str, ...]` 列名 + `Tuple[Tuple[Any, ...], ...]` 行值。`SELECT *` 时列名为 schema 全列名,行值即原始值。
6. 若 `statement.order_by` 非空,按多键 stable 排序:`compare_values_for_order` 比较相邻两行的同名列值,首个非零结果决定顺序。`ASC` 为默认(按列值自然顺序排序),`DESC` 通过对每条排序键应用 `_reverse_value` 转换为等价反向键:`INT` / `FLOAT` 取负值,`BOOL` 取反,`TEXT` 在非空值前拼接高码点前缀 `("\uffff",)` 形成反向字典序,`NULL` 保持不变。
7. 若 `statement.limit is not None` 或 `statement.offset is not None`,先按 `offset` 截断(默认 0),再按 `limit` 截断(默认无限);`LIMIT 0` 产出空 `rows`。
8. 包装 `QueryResult(columns=列名元组, rows=行值元组的元组, affected_rows=0)` 返回。

替代方案:把 SELECT 拆成"logical plan → physical plan"两层。本阶段表小、列少、行数中等,教学与正确性优先,故不引入计划层。

### 4. UPDATE / DELETE 的 WHERE 求值

`executor.execute_update` / `executor.execute_delete` 接受 `statement.where`:

- 物化行:调用 `storage.iter_rows(table_name)` 得到 `(rowid, row_bytes)` 列表(WP03 已使用的模式)。
- 对每行反序列化得到 `Tuple[Any, ...]`,用 `evaluate_where(statement.where, row_values, schema)` 求布尔;仅对 `True` 行执行 update/delete。
- `execute_update`:在原 write 路径前先做 WHERE 过滤,然后对每条匹配行调用 `catalog.validate_update` 已校验过的 assignments(在过滤后无需重复校验);`affected_rows` 为实际改写行数。
- `execute_delete`:对 `True` 行的 rowid 集合一次性收集,逐个调 `storage.delete_row`;`affected_rows` 为实际删除行数。
- WHERE 求值失败(`WhereEvaluationError`):在过滤阶段抛,`Database` 翻译为 `ConstraintError`,不修改任何 row,`__cause__` 保留。
- 无 `WHERE` 的 UPDATE / DELETE 行为完全沿用 WP03 既定契约,不引入隐式过滤。

替代方案:用 catalog 预先把 WHERE 表达式编译为索引谓词。属于 WP05 索引层的职责;本阶段全表扫描。

### 5. 聚合函数与空集合语义

- `COUNT(*)`:对所在组返回 `len(rows)`;`COUNT(expr)`:对所在组返回 `len([r for r in rows if expr(r) is not None])`。
- `SUM(expr)`:仅接受 `INT` / `FLOAT` 列;对所在组累加非空值;若表达式对任何行返回非数值类型或类型不一致,抛 `AggregateTypeError`(`ConstraintError`);若所在组没有任何非空值,抛 `AggregateEmptyGroupError`(`ConstraintError`)。
- `AVG(expr)`:语义同 `SUM` 但最后除以非空计数;`AVG` 在空组同样抛 `AggregateEmptyGroupError`。
- 类型不一致:`SUM('hello')` / `AVG('hello')` 等直接抛 `AggregateTypeError`;`SUM(1) + 'x'` 在聚合求值前已被 catalog 校验拒绝(列值类型固定)。
- `WHERE` 中不允许出现聚合(教学与简化);parser 拒,运行时不会到达。

替代方案:把 `SUM` / `AVG` 对空组返回 `NULL`(SQL 标准)。会让 `QueryResult.rows` 中混入 `None`,与 `QueryResult` 的"列值与列类型一致"约定产生混淆,本阶段显式抛错更直接。

### 6. WHERE 求值与类型规则

`evaluate_where` 接受以下表达式形态(由 parser 已支持的 `Expression` 子类):

- `Literal` / `Identifier` / `ParenthesizedExpression` / `UnaryExpression` / `BinaryExpression`。
- `BinaryExpression` 操作符:`=`, `!=`, `<>`, `<`, `<=`, `>`, `>=`, `AND`, `OR`;其中 `AND` / `OR` 只接受布尔操作数(由 `evaluate_expression` 在严格 bool 上下文验证),比较操作符接受列类型对应的 Python 原生值。
- 类型规则:与 WP02 catalog `is_type_compatible` 保持一致;`INT` 仅与 `int` 比较(拒绝 `bool` 进入算术上下文),`FLOAT` 与 `int` / `float` 比较,`BOOL` 仅与 `bool` 比较,`TEXT` 仅与 `str` 比较;跨类型比较抛 `WhereEvaluationError`(`ConstraintError`)。
- `NULL` 三值逻辑:`x = NULL` / `x != NULL` / `x < NULL` 一律为 `False`(不是 `None`,而是不为 `True`);`WHERE` 仅在结果为 `True` 时视为匹配;`NULL OR NULL` / `NULL AND NULL` 同样为 `False`。
- `NOT`:对布尔操作数取反;非布尔操作数抛 `WhereEvaluationError`。

替代方案:实现完整的 SQL 三值逻辑(`NULL OR TRUE = TRUE`)。会让 WHERE 求值路径膨胀数倍,且与本阶段"row 命中即可"的简单语义不匹配,故不采用。

### 7. ORDER BY / LIMIT / OFFSET 解析与运行时约束

- parser 在解析阶段把 `LIMIT` / `OFFSET` 的字面量转成 `int`;parser 内部允许 `0` 但禁止负数与非整型字面量,违反则抛 `SQLDiagnostic`(`InputError`)。
- `ORDER BY` 接受列名(标识符);若该列名不出现在 schema 或 projection 中,运行时抛 `UnknownColumnError`(沿用既有翻译为 `InputError`)。
- `ORDER BY` 多键按声明顺序比较,首个非零比较结果决定顺序;`ASC` 为默认(按列值自然顺序排序),`DESC` 通过对每条排序键应用 `_reverse_value` 转换为反向键(`INT` / `FLOAT` 取负值、`BOOL` 取反、`TEXT` 前置高码点 `("\uffff",)` 形成反向字典序,`NULL` 保持原值)。
- `LIMIT` / `OFFSET` 运行时若 `offset >= len(rows)` 产出空结果(不抛错);`limit < 0` 已被 parser 拦截,运行时不再校验。
- 排序稳定性:本阶段使用 Python `sorted` 的稳定排序(默认 `Timsort`),保证 `ORDER BY k` 在 `k` 值相等时维持原顺序(原顺序是 `storage.iter_rows` 的 slot-traversal order)。

替代方案:提供 `NULLS FIRST` / `NULLS LAST` 显式语法。属于后续 change 的扩展点;本阶段固定 `NULLs last`。

### 8. 错误分类与翻译

`Database.execute(sql)` 在 WP03 已确立的 `_map_internal_errors` 通道上扩展:

- 新增 `_EXECUTOR_ERROR_MAP`:
  - `WhereEvaluationError` → `ConstraintError`
  - `AggregateTypeError` → `ConstraintError`
  - `AggregateEmptyGroupError` → `ConstraintError`
- parser 抛出的 `SQLDiagnostic`(涵盖 `LIMIT` / `OFFSET` 非整型字面量、`GROUP BY` 缺失但出现聚合等语法错误)由 `_map_parser_errors` 翻译为 `InputError`,`__cause__` 保留。
- `_map_catalog_errors` 不动,继续覆盖 `UnknownTableError` / `UnknownColumnError` / `TypeMismatchError` / `MissingColumnValueError` / `ConstraintConflictError` / `DuplicateTableError` / `InvalidColumnDefinitionError`。
- `_map_unsupported_statement`:WP03 把 `SELECT` / `BEGIN` / `COMMIT` / `ROLLBACK` 全部列为 `UnsupportedOperationError`;WP04 改为:`SELECT` 不再触发该翻译;`BEGIN` / `COMMIT` / `ROLLBACK` / `ALTER TABLE` 仍触发。
- 所有翻译保留原始内部异常作为 `__cause__`。

### 9. 边界与依赖方向

- `tinydb.parser` 仍只依赖 Python 标准库;不导入 `executor` / `catalog` / `storage` / `index` / `transaction` / `cli` / `Database`;本 change 新增的 `CountStar` / `AggregateFunction` / `OrderByItem` AST 节点不进入包根公共导出。
- `tinydb.executor` 新增的 row-evaluation 子层仅依赖 Python 标准库 + catalog 值对象;不导入 `parser` 之外的内部模块(已通过 `parser` 导入 AST 类型);不导入 `cli` / `index` / `transaction` / `database` / 包根。
- `tinydb.storage` 不修改;SELECT 仅消费 `storage.iter_rows(table_name)`,不引入新 storage API。
- `tinydb.catalog` 不修改;`validate_insert` / `validate_update` 仍为唯一列值校验入口;`is_type_compatible` 复用为聚合 / 比较的类型规则基础。
- `tinydb.database` 仅扩展 `_EXECUTOR_ERROR_MAP` 与 `_map_unsupported_statement` 分支,不修改 `Database.open` / `close` / 上下文管理器 / `__init__`。

### 10. 公共 API 与 zero-runtime-dependency 不变

- `Database` / `QueryResult` / `TinyDBError` 公共面不动;`SELECT` 成功路径首次返回 `QueryResult(columns=<非空元组>, rows=<非空或空元组的元组>, affected_rows=0)`。
- 新增内部异常(`WhereEvaluationError` / `AggregateTypeError` / `AggregateEmptyGroupError`)继承 `Exception`,不进入包根公共导出。
- Python 依赖仍为零第三方;row-evaluation 子层只用 Python 标准库(operator / typing / dataclasses)。

## Risks / Trade-offs

- [全表扫描在 SELECT/WHERE/UPDATE/DELETE 上无索引加速] → 大表性能受限;文档明确"本阶段无 B-tree 索引";WP05 引入索引后可选择下推 WHERE 谓词到索引层。
- [聚合对空组抛 `ConstraintError` 与 SQL 标准的 `NULL` 行为不一致] → 与本阶段"简化语义、错误显式化"目标一致;后续 WP05/06 引入更严格 SQL 语义时再评估是否回归 `NULL`。
- [`WHERE` 中 `NULL = NULL` 视为 `False`,与 SQL 三值逻辑的 `UNKNOWN` 不完全一致] → 简化求值路径,文档明确;`NULL` 行被排除,与多数嵌入式 SQL 实现的默认行为一致。
- [parser 把 `LIMIT` / `OFFSET` 字面量直接解析为 `int`,限制了其作为表达式求值的能力] → 与本阶段"字面量即值"原则一致;后续引入表达式位置参数时再扩展。
- [row-evaluation 子层留在 executor.py 内,模块行数膨胀] → 当前 executor 约 429 行,加入 row-evaluation 后预计 700 行以内;若超过 800 行,WP05 拆分为独立 `tinydb.roweval` 内部模块。
- [`ORDER BY` 仅支持列名,不支持聚合表达式或别名] → 与"无别名"原则一致;后续扩展语法时同步支持。
- [并发读与单进程顺序写仍受 WP00 Out of Scope 约束] → 文档明确;同一进程内单线程访问由 buffer pool + FIFO 顺序 flush + 本 change 的 read-only `iter_rows` 路径共同保证基本安全。

## Migration Plan

本 change 为新增能力,无现存 `.db` 文件 / catalog schema 需要迁移。交付顺序:

1. 在 `tinydb.parser` 增加 `CountStar` / `AggregateFunction` / `OrderByItem` AST 节点;扩展 `_Parser` 解析 SELECT/UPDATE/DELETE 的新子句与聚合函数;扩展 parser 测试覆盖新语法与新错误路径。
2. 在 `tinydb.executor` 内实现 row-evaluation 子层(evaluate_where / evaluate_expression / aggregate_group / compare_values_for_order);实现 SELECT 执行管线;扩展 UPDATE / DELETE 接受 WHERE。
3. 在 `tinydb.database` 扩展 `_EXECUTOR_ERROR_MAP` 与 `_map_unsupported_statement`;调整 `SELECT` 不再被 `_map_unsupported_statement` 捕获;保留 `BEGIN` / `COMMIT` / `ROLLBACK` / `ALTER TABLE` 的现有行为。
4. 新增数据库集成测试覆盖 SELECT 投影、`QueryResult.columns` / `rows` 形状、`WHERE` 在 SELECT/UPDATE/DELETE 上的正负路径、ORDER BY 升降序、LIMIT/OFFSET 边界、COUNT/SUM/AVG 与 GROUP BY 的组合、错误翻译与 `__cause__` 保留。
5. 扩展 `tests/test_module_boundaries.py` / `tests/test_api_contract.py` / `tests/test_documentation.py` 覆盖新边界、依赖方向、零运行时三方依赖、`Database.execute("SELECT ...")` 行为契约。
6. 更新 `docs/architecture.md` 与 `README.md`,描述 executor 内部的 row-evaluation 子层、parser 新子句、当前可达的 SELECT/WHERE/ORDER BY/LIMIT/OFFSET/GROUP BY/聚合,以及仍不可达的能力(B-tree 索引、`BEGIN`/`COMMIT`/`ROLLBACK` 执行、CLI/REPL、并发)。

回滚策略:删除新增的 AST 节点与 parser 语法分支;删除 executor 的 SELECT handler 与 row-evaluation 子层;`UPDATE` / `DELETE` 回到 WP03 行为(无 WHERE);`Database.execute` 回到 SELECT 抛 `UnsupportedOperationError`;`database.py` 错误映射表回退到 WP03 版本。parser、catalog、storage、错误分类、`QueryResult` 与公共 API 契约均不修改。

## Open Questions

无。`SELECT` / `WHERE` / `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` / `COUNT` / `SUM` / `AVG` 的语法与运行时语义在 design 与 proposal 内已固定;`Database.execute("SELECT ...")` 的 `QueryResult` 形状、`affected_rows = 0` 约定、内部异常到公共错误的翻译表均已写入 design 与 proposal;B-tree 索引、`BEGIN` / `COMMIT` / `ROLLBACK` 执行、CLI/REPL、并发控制、`JOIN` / `ALTER TABLE` / 视图 / 触发器 / 外键 / 子查询 / `INSERT INTO ... SELECT` / 参数化查询 / 多语句批量 / 显式 `NULLS FIRST` / `NULLS LAST` 语法 / 公共表达式 / 索引提示在本 change 内明确不可达。