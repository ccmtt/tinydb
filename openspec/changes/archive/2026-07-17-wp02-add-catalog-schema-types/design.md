## Context

WP00 在 `tinydb` 包内划出 `parser`、`catalog`、`storage`、`executor`、`index`、`transaction`、`cli` 七条内部边界,并确立 `Database` 为公共组合根、零运行时三方依赖、公共错误分层与一次性依赖方向。WP01 在 `parser` 内提供 tokenizer、手写递归下降 parser 与不可变定位 AST,把 `CREATE TABLE` 列定义、`PRIMARY KEY`/`NOT NULL`/`UNIQUE` 约束和 `INT`/`FLOAT`/`TEXT`/`BOOL` 类型表达为语法节点,但 parser 明确不做名称解析、类型合法性判定、约束冲突判定或 Catalog 访问。当前包内 `tinydb.catalog` 仅占位,既无 metadata 模型,也无任何 catalog 行为;`Database.execute(sql)` 仍抛 `UnsupportedOperationError`。

后续 WP03 将引入文件存储并接通 `CREATE TABLE`/`DROP TABLE`/`INSERT`/`UPDATE`/`DELETE` 的执行路径,WP04 会接入 `WHERE` 之外的查询能力。这两层需要一个稳定、可校验、能表达约束语义的 schema 元数据输入协议,否则写入路径无法决定该建什么表、如何拒绝不合法行。本 change 只把 catalog 这一层建立起来,既不接通执行,也不接通存储或事务。

## Goals / Non-Goals

**Goals:**

- 在 `tinydb.catalog` 内引入表、列、类型、约束等不可变 metadata 值对象,以及持有当前 schema 状态的可变容器。
- 提供内部 catalog API:创建/删除表、按名称解析表与列、读取列定义、枚举当前 schema。
- 提供 catalog 校验规则:表名唯一、列名唯一、至多一个 `PRIMARY KEY` 列、`PRIMARY KEY` 与 `NOT NULL`/`UNIQUE` 的语义相容性、`DROP TABLE`/`SELECT`/`INSERT`/`UPDATE`/`DELETE` 的目标表存在性、列存在性、`INSERT`/`UPDATE` 的列值类型与 `NOT NULL` 约束兼容性、`INSERT` 的列数量匹配。
- 定义 catalog 内部错误形态;后续 executor change 负责把这些错误映射为公共 `ConstraintError`/`InputError`/`StateError`,本 change 不新增公共错误类。
- 增加 catalog 测试,覆盖 schema 创建、约束校验、未知表/列、`INSERT`/`UPDATE` 校验路径与 catalog 状态查询。
- 更新 `docs/architecture.md` 与 `README.md`,把 catalog 边界的职责、禁止项与当前能力状态落到文档与测试中。
- parser、storage、index、transaction、executor、CLI、`Database` 的现有行为保持不变。

**Non-Goals:**

- 不解析 SQL 文本;catalog 接受 Python 原生值(str 列名、类型枚举、约束枚举、`bool`/`int`/`float`/`str`/`None` 行值),不接受 parser AST。
- 不持久化 catalog 或表数据;catalog 状态仅存活于内存,跨进程不留存。
- 不实现 `ALTER TABLE`、视图、触发器、外键、`JOIN`、聚合、排序、分页、组索引访问或事务行为。
- 不修改 `Database.execute(sql)` 的现有失败契约,亦不接入成功执行路径。
- 不把任何 catalog 类型或函数加入包根公共导出;catalog 仍属于内部边界。
- 不引入运行时三方依赖;catalog 仅使用 Python 标准库。

## Decisions

### 1. Catalog 由不可变 metadata 值对象 + 可变容器两部分组成

`tinydb.catalog` 同时定义值层与状态层。值层包括 `ColumnType`(`INT`/`FLOAT`/`TEXT`/`BOOL`)、`ColumnConstraint`(`PRIMARY_KEY`/`NOT_NULL`/`UNIQUE`)、`ColumnDefinition`(不可变:`name`、`type`、`constraints` 元组)、`TableSchema`(不可变:`name`、`columns` 元组),以及内部辅助属性派生(`primary_key_columns`、`not_null_columns`、`unique_columns`)。状态层是 `Catalog` 类,持有当前 `tables: dict[str, TableSchema]`(键为表名,值为不可变 schema),并对外暴露纯查询接口与受控的 `create_table` / `drop_table` 变更入口。

值层不可变避免后续 executor 在消费期间意外改写 schema;状态层可变让 `CREATE TABLE`/`DROP TABLE` 能在内存中生效。`TableSchema` 在创建时一次性规范化列定义(去重约束、推导派生列集合),后续修改只能通过 `drop_table + create_table` 路径完成,不提供"修改列"或"ALTER TABLE"。

替代方案:用纯不可变持久化结构(每次变更返回新 `Catalog`)。它更安全但本阶段没有快照或时间旅行需求,executor 也不需要事务级 catalog 副本,故不采用;后续 WP06 事务层如需快照,可在 catalog 上加 `snapshot()` / `restore(snapshot)` 薄包装,不破坏本 change 的状态层结构。

### 2. Catalog 接受 Python 原生值,不接受 parser AST

Catalog API 只接受 `str` 表/列名、`ColumnType`/`ColumnConstraint` 枚举、Python `bool`/`int`/`float`/`str`/`None` 行值作为输入。这让 catalog 保持纯净,不导入 parser 或 executor,也能被未来 executor、其他内部模块或测试直接构造。Parser→catalog 的 AST 翻译在后续 executor change(WP03)内完成,本 change 不提供该翻译函数。

替代方案:让 catalog 直接消费 parser 的 `ColumnDefinition` AST 节点。它会引入 catalog → parser 的耦合,使 parser 类型变化直接影响 catalog 测试,且让 catalog 无法独立构造 schema 用于单元测试,故不采用。

### 3. 类型系统严格区分 INT/FLOAT/TEXT/BOOL,且 bool 不与 int 互通

值与列类型的匹配规则:`bool` 仅与 `BOOL` 列相容;`int` 与 `INT`;`float` 与 `FLOAT`;`str` 与 `TEXT`;`None` 与任意列相容(由列上的 `NOT NULL` 单独拒绝)。`bool` 不视作 `int` 子类型,`int` 不视作 `float` 子类型,`str` 不视作 `int`/`float`。

这种严格匹配便于教学、便于测试断言,也避免 Python 内置 truthy/falsy 概念干扰 catalog 判定。后续 executor 在做表达式求值时仍需走更宽的 Python 语义,但 catalog 这一层只关心"这一格是否与列声明的类型相容"。`Decimal`、二进制串、日期等扩展类型不在本阶段支持。

替代方案:用宽松 Python 语义(例如 `isinstance(value, (int, float))` 接受 `INT` 与 `FLOAT`)。它在用户视角更友好,但会隐藏真正的列类型信息,也会让 catalog 与未来表达式求值的职责重叠,故不采用。

### 4. 约束语义固定且冗余声明被规整

`ColumnConstraint` 仅承认 `PRIMARY_KEY`、`NOT_NULL`、`UNIQUE` 三种,parser 已写出的约束按以下规则规整:

- `PRIMARY_KEY` 隐含 `NOT NULL` 与 `UNIQUE`;catalog 在规范化时把这两项加入列的派生集合,不在用户写出的约束列表里重复记录,也不视为冲突。
- 同一列同时显式声明 `PRIMARY KEY` 与 `NOT NULL` 不视为冲突;同样显式声明 `PRIMARY KEY` 与 `UNIQUE` 不视为冲突。
- 重复的 `NOT NULL`/`UNIQUE` 在写出约束列表里去重;既不视为错误也不重复记录。
- 一张表至多一个 `PRIMARY_KEY` 列(语法层已限制,此处再次断言)。
- 列名、表名大小写敏感,沿用 parser 的标识符规则(`[A-Za-z_][A-Za-z0-9_]*`),不做大小写折叠。

替代方案:完全禁止冗余声明,把 `PRIMARY KEY` 与额外 `NOT NULL` 当作冲突。它会与 parser 既有的"写出约束序列"语义冲突,也会让用户感知不到隐含规则,故不采用。

### 5. Catalog 校验与状态变更在同一入口处完成

`create_table(name, columns)` 在追加 schema 前先校验:表名非空、表名唯一、列至少一个、列名非空、列名在该表内唯一、列类型合法、列约束集合规整通过、`PRIMARY_KEY` 至多出现一次。任一失败抛 catalog 内部错误,状态层不变。

`drop_table(name)` 校验目标表存在;不存在抛 catalog 内部错误,状态层不变。

`validate_insert(table, column_names, values)` 与 `validate_update(table, assignments)` 接收已通过 `Catalog.get_table` 解析到的 `TableSchema` 对象与待写入值,逐项执行类型与 `NOT NULL` 检查;`validate_insert` 额外校验列数量与 `column_names` 数量匹配(若 `column_names` 非 `None`)。这些函数只读 catalog 状态,不修改 schema。

未来 executor 把 catalog 错误翻译为 `ConstraintError`(类型不匹配、`NOT NULL` 违反)/ `InputError`(列数量、列存在性)/ `StateError`(目标表不存在)时,保留原始异常作为 `__cause__`,遵循 WP00 的 `_map_internal_errors` 契约。

### 6. Catalog 内部错误形态独立于公共错误类

在 `tinydb.catalog` 内定义 `CatalogError(Exception)` 基类与子类:`DuplicateTableError`、`UnknownTableError`、`UnknownColumnError`、`InvalidColumnDefinitionError`、`ConstraintConflictError`、`TypeMismatchError`、`MissingColumnValueError`。这些错误只在内部使用,不进入包根公共导出;后续 executor 把它们按语义映射到对应公共错误分类。

这种双层错误模型让 catalog 在不受公共错误树约束的前提下定义清晰的语义边界,也让 WP00 既有的 `Database._map_internal_errors` 仍可作为唯一的"内部→公共"翻译点。

### 7. 测试围绕 catalog 边界独立组织,不依赖 parser、storage、index、transaction、executor、CLI

测试模块独立引入 `tinydb.catalog`,手工构造 `ColumnDefinition`、`TableSchema`、`Catalog`,覆盖:

- schema 创建、重复表拒绝、列名重复拒绝、列类型/约束规整、`PRIMARY KEY` 数量限制、未知表/未知列解析、`DROP TABLE` 正常与失败路径、`Catalog` 状态查询。
- `validate_insert` 路径:列数量匹配、类型相容、`NOT NULL` 拒绝 `None`、未知列、未知表传播自上游解析。
- `validate_update` 路径:赋值列存在性、值类型相容、`NOT NULL` 拒绝 `None`。
- 边界模块的导入检查:catalog 不导入 `parser`/`executor`/`storage`/`index`/`transaction`/`cli`/`Database`,与 WP00/WP01 的依赖方向一致。
- 文档测试(`tests/test_documentation.py`)新增针对 README 与 `docs/architecture.md` 的断言,确保 catalog 已就绪且 `Database.execute(sql)` 仍维持不支持行为。

测试不通过 mock 构造 catalog 行为,也不复用 parser 输出;本阶段只在隔离层验证 catalog 契约。Parser→catalog 集成测试留给 WP03 executor change,因为 executor 是真正消费这两者的边界。

替代方案:在 catalog 测试中调用 parser 生成 AST,再交给 catalog 校验。它会让本 change 提前进入跨边界测试,违反 WP01 的"parser 不访问 catalog"边界,且模糊了 catalog 自身契约,故不采用。

### 8. 文档同步策略

`docs/architecture.md` 在 catalog 边界条目下补全:职责(表/列/类型/约束 metadata + 名称解析 + 约束校验)、禁止项(不解析 SQL、不访问 storage/index、不发起执行)。`README.md` 在"Internal SQL frontend"段落之后增加"Internal catalog"段落,说明 schema 模型已就绪但仍无执行与持久化;`Public API` 段落不变;`Current limitations` 段落保持对执行、持久化、约束强制等的现有声明。

## Risks / Trade-offs

- [catalog 不接受 parser AST,导致 executor 必须自行维护翻译] → 在 WP03 内集中处理;翻译函数小且纯,可独立测试,且 catalog 自身契约不受 parser 演进影响。
- [catalog 接受宽 Python 行值会让人误以为它在执行 SQL] → 文档与测试同时断言 catalog 不导入 parser/executor/storage/index/transaction/cli/Database,且 catalog 测试不创建任何文件或事务状态。
- [内存 catalog 在跨进程时不持久] → 本 change 明确声明非目标;WP03 持久化路径会消费 catalog schema 序列化,并由 storage change 落盘,不在本 design 范围。
- [`PRIMARY_KEY` 隐含 `NOT NULL` 与 `UNIQUE` 会让用户写出的约束与派生约束不一致] → 在 `TableSchema` 上显式提供 `primary_key_columns`/`not_null_columns`/`unique_columns` 派生属性,测试同时断言用户约束列表保持原样与派生集合包含隐含项。
- [catalog 与 executor 各自定义错误会形成两套错误模型] → catalog 错误仅供内部使用,executor 翻译为公共错误类时严格遵守 WP00 的 `__cause__` 契约,文档与测试同时约束这一翻译方向。
- [严格类型匹配拒绝所有隐式转换,影响未来聚合或表达式求值] → catalog 仅是 schema 层;表达式求值与聚合属于 executor/WP04,在那一层引入类型提升规则与本层 strict 匹配互不冲突。
- [后续 ALTER/RENAME 会要求 catalog 提供列级 mutate API] → 本 change 故意不引入列级 mutate;若未来需要,新增独立 change,通过"drop+create"或新增 API 完成,且必须在 proposal 显式声明。

## Migration Plan

本 change 为新增内部能力,无既有 catalog、catalog 数据或用户文件需要迁移。交付顺序:

1. 引入 `tinydb.catalog` 的值对象(`ColumnType`、`ColumnConstraint`、`ColumnDefinition`、`TableSchema`)与状态对象(`Catalog`)以及内部错误形态。
2. 引入 `create_table`/`drop_table`/`get_table`/`has_table`/`get_column`/`validate_insert`/`validate_update` 等内部 API,完成 catalog 内部测试。
3. 更新 `docs/architecture.md` 与 `README.md`,补上 catalog 边界与能力状态。
4. 扩展 `tests/test_documentation.py` 与 `tests/test_module_boundaries.py` 覆盖 catalog 文档与导入检查。

回滚策略:删除 `tinydb.catalog` 新增内容及对应测试即可;parser、storage、index、transaction、executor、CLI、`Database` 公共面均不修改,无需数据或接口回退。后续 change 若已开始消费 catalog,必须先回退对应消费方或通过新 OpenSpec change 迁移 catalog 契约。

## Open Questions

无。`ALTER TABLE`、视图、触发器、外键、聚合、分组、排序、分页、索引访问、事务与执行均明确留给后续 change;catalog 与 parser/executor 的桥接与公共错误翻译路径均留给 WP03 executor change 决定。