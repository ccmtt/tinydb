## Context

WP00 把 `tinydb` 划为 `parser` / `catalog` / `storage` / `executor` / `index` / `transaction` / `cli` 七条内部边界并确立 `Database` 公共组合根,其中 `index` 的约定声明为 `will own index structures and index access; it must not parse SQL or own transaction lifecycles`;WP01 在 `parser` 内提供 tokenizer / 手写递归下降 parser / 不可变定位 AST;WP02 在 `catalog` 内引入 `ColumnType` / `ColumnConstraint` 枚举、`ColumnDefinition` / `TableSchema` 不可变值对象与 `validate_insert` / `validate_update` 入口;WP03 引入 `tinydb.storage` 的页式持久化(4 KB 固定 page、slot-directory record 布局、`TINYDB\x00\x01` magic + version 1、单文件 `.db`、FIFO buffer pool、原子 flush)以及 `tinydb.executor` 的最小执行协调器,首次把 `CREATE TABLE` / `DROP TABLE` / `INSERT` / `UPDATE`(无 `WHERE`)/ `DELETE`(无 `WHERE`)接入 `Database.execute(sql)` 并持久化;WP04 在 parser 引入 `ORDER BY` / `LIMIT` / `OFFSET` / `GROUP BY` + `COUNT` / `SUM` / `AVG` 语法,在 executor 内加入 row-evaluation 子层(`evaluate_where` / `evaluate_expression` / `aggregate_group` / `compare_values_for_order`),把 `SELECT` 接入 `Database.execute(sql)` 并让 `UPDATE` / `DELETE` 接受 `WHERE`;`execute_select` / `execute_update` / `execute_delete` 在当前 WP04 阶段全部走 `storage.iter_rows(table_name)` 的全表扫描 + 行级 `evaluate_where`/`aggregate_group` 路径。

下游 WP06(ACID 事务 + WAL)、WP07(CLI/REPL)以"已能读出过滤后的有序行集 + 索引可见性"为前提。WP05 必须把 `tinydb.index` 从空壳填实:在 `parser` 内识别 `CREATE INDEX` / `DROP INDEX`,在 `catalog` 内增加索引注册表(`IndexDefinition` 列级元数据 + 索引名到 root page id 的映射),在 `storage` 内新增 index internal page / index leaf page / index metadata page 三类 page type(沿用 4 KB 固定大小 + slot-from-end 布局,与 data page 同框架但不复用 per-row slot),在 `index` 内实现单列 B-tree 的 search / range / insert / delete + 单页 split,在 `executor` 内让 INSERT/UPDATE/DELETE 同步维护所有受影响索引、SELECT/UPDATE/DELETE 在 WHERE 命中索引列时走 access-path 选择子层(索引 search/range → 按 rowid 单点 read_row → row-evaluation 子层求剩余 AND 节点);失败路径全部回退到 WP04 既定全表扫描 + `evaluate_where`,两边命中行集合与 `QueryResult` 形状完全一致。本 change 不引入事务、不引入 `BEGIN`/`COMMIT`/`ROLLBACK` 执行、不引入 CLI、不引入并发控制、不引入 JOIN/ALTER TABLE/视图/触发器/外键/子查询/参数化/多语句批量、不引入多列索引 / UNIQUE 索引 / 表达式索引 / 索引提示 / 哈希 / GiST / WAL。

## Goals / Non-Goals

**Goals:**

- 在 `tinydb.parser` 内识别 `CREATE INDEX <name> ON <table>(<column>)` 与 `DROP INDEX <name>` 两类 DDL:只接受单一列名(不接受 `UNIQUE` 关键字、不接受 `IF NOT EXISTS` / `IF EXISTS`、不接受多列括号列表、不接受表达式如 `lower(col)`),`CREATE INDEX` 要求索引名唯一、目标表存在、列在 schema、列类型为可索引类型(`INT` / `FLOAT` / `TEXT` / `BOOL`),`DROP INDEX` 要求索引名已注册;两类语句沿用既有 `SQLDiagnostic` 翻译为公共 `InputError`,通过 parser 派发后由 executor 走 DDL handler,与既有 `InputError` / `ConstraintError` 翻译保持一致。
- 新增 `tinydb.index` 内部模块:定义 `IndexDefinition(name: str, table_name: str, column_name: str, column_type: ColumnType, root_page_id: int)` / `IndexKey(value: int | float | str | bool)` / `IndexEntry(key: IndexKey, rowid: int)` 不可变值对象;实现 `Index` 类,封装单棵单列 B-tree,暴露 `search(key) -> Tuple[int, ...]` / `range(lo, hi, inclusive_lo, inclusive_hi) -> Tuple[int, ...]` / `insert(key, rowid) -> None` / `delete(key, rowid) -> None` / `root_page_id() -> int` 等操作;B-tree 节点不接触 storage page 字节布局、不解析 SQL、不持有事务状态。
- 在 `tinydb.catalog` 内增加 in-memory 索引注册表:`IndexRegistry` 维护 `Dict[index_name, IndexDefinition]` 字典(在原有 `TableSchema` 注册表之外),暴露 `register_index(defn) -> None` / `drop_index(name) -> None` / `get_index(name) -> Optional[IndexDefinition]` / `list_indexes(table_name) -> Tuple[IndexDefinition, ...]` 等入口;catalog 仍不接触 storage page、不解析 SQL,索引元数据由 storage 在 catalog snapshot 内持久化(见 Goal-4)。
- 在 `tinydb.storage` 内引入三类新 page type:`INDEX_INTERNAL_PAGE`、`INDEX_LEAF_PAGE`、`INDEX_METADATA_PAGE`,每类沿用 WP03 的 4 KB 固定大小 + page header + 数据区 + slot-from-end 布局;data page 与 index leaf page 共用 4 KB 页大小,但 index leaf page 的"槽位"语义与 data page 不同 —— index leaf page 是定长条目`(key_bytes(N)+rowid(4))`,slot directory 给出每个槽位偏移 + 条目长度,槽位顺序即键值排序顺序,空槽位在槽位目录中保留为 `deleted` 标记;`tinydb.storage` 不实现 B-tree 算法,仅提供 `iter_index_pages(index_metadata_id)` / `allocate_index_pages(index_metadata_id, n)` / `release_index_pages(index_metadata_id)` / `read_index_page` / `write_index_page` / `free_index_pages(index_metadata_id)` 等持久化原语,所有"找下一个可用 page id / 写入页 / 释放页回 free list"的策略与 WP03 既定规则一致(不分配 page id = 0,数据页 page id 从 1 起单文件单调递增)。
- 文件结构演进:WP03 的 file header page(`magic=TINYDB\x00\x01`, `version=1`, `page_size=4096`, `total_page_count`, `catalog_root_page_id`)格式不变;`catalog_root_page` 内追加 `index registry section`(在原 tables section 之后,仍用 slot-from-end 编码),记录 `[(index_name, table_name, column_name, column_type_token, root_index_metadata_page_id)]`;每条索引在 storage 层有一个 `index_metadata_page`(存 next index internal page id、root internal page id、key 类型标记、tree height、`first_leaf_page_id` 用于范围扫描起点),以及多页的 `INDEX_LEAF_PAGE` / `INDEX_INTERNAL_PAGE`;catalog snapshot 在 `CREATE INDEX` / `DROP INDEX` / `INSERT` / `UPDATE` / `DELETE` 维护索引成功后被 storage 写入,reopen 时一并 reload,旧 WP03/WP04 文件打开时被 storage 视作"空索引注册表",不抛错。
- `INSERT` 执行路径:`executor.execute_insert` 在 storage append 行并拿到新 `rowid` 之后,枚举该表所有已注册索引,对每条索引计算列值(若为 `None` 则跳过该索引,因为 WP05 阶段 B-tree 不为 NULL 建条目),调用 `Index.insert(column_value, rowid)` 写入 B-tree 并持久化;若任一索引插入失败(`IndexMaintenanceError`),storage 的最新 append 被 reverse(`storage.delete_row(table_name, rowid)`)并 rethrow 翻译为公共 `ConstraintError`,`__cause__` 保留。
- `UPDATE` / `DELETE` 执行路径:
  - `UPDATE ... WHERE`:先 WP04 既定的全表扫描或(若 access-path 命中索引)rowid 范围扫描 → 对每条匹配行,先对"被赋值列同时也是某索引列"的所有索引执行 `Index.delete(old_value, rowid)`(在 storage 改写前) → 调 `catalog.validate_update` 已校验过的 assignments 写回 `storage.update_row` → 再对每条受影响索引执行 `Index.insert(new_value, rowid)`(在 storage 改写后) → 任一步索引维护失败回滚 storage write 并 rethrow `IndexMaintenanceError`。
  - `DELETE ... WHERE`:先 WP04 既定的全表扫描或(若 access-path 命中索引)rowid 范围扫描 → 对每条匹配行,先按"被 WHERE 命中的列 + 被改写列"取所有相关索引的列值,执行 `Index.delete(value, rowid)`(在 storage 删除前) → 调 `storage.delete_row` → 任一步索引维护失败回滚 storage delete 并 rethrow。
  - access-path 命中索引时,WHERE 谓词的下推顺序与回退路径保证命中行集合相同(WP04 的 `evaluate_where` 仍是最终判定入口),索引命中只是"先用 rowid 集合缩小待扫描行集"。
- access-path 选择子层:`executor` 在 SELECT / UPDATE / DELETE 入口处调用 `try_pick_index_access_path(where_expr, table_schema, index_registry) -> Optional[IndexAccessPlan]`,只在以下两个形态之一返回非 `None`:
  - `WHERE <indexed_column> = <literal>` 单个等值;
  - `WHERE <indexed_column> >= <literal> AND <indexed_column> <= <literal>` 或 `WHERE <indexed_column> [<=|>] <literal> AND <indexed_column> [<|<=] <literal>`(闭/开区间);`AND` 可继续追加任意额外节点(后续 row-evaluation 子层求这些剩余节点)。
  上述之外(OR、`<>` / `!=`、复杂表达式、`<indexed_column> [<|<=] <literal>` 单边无对侧界限等)返回 `None`,executor 回退到 WP04 既定全表扫描 + `evaluate_where`。索引不可用(`IndexMaintenanceError` 被抛出 / 索引损坏)同样回退到全表扫描,行为与 WP04 一致。
- 新增 `tinydb.index` 内部异常:`IndexNotFoundError`(索引名未注册)/ `IndexMaintenanceError`(B-tree 节点分页失败 / storage 索引页写入失败 / 索引唯一键冲突等);继承 `Exception`,不继承 `TinyDBError`,不进入包根公共导出,由 `_EXECUTOR_ERROR_MAP` 翻译为公共 `ConstraintError`,`__cause__` 保留。
- `Database.execute(sql)` 错误映射扩展:`_EXECUTOR_ERROR_MAP` 新增 `IndexNotFoundError → ConstraintError` / `IndexMaintenanceError → ConstraintError`;`_map_unsupported_statement` 不再把 `CREATE INDEX` / `DROP INDEX` 列为 `UnsupportedOperationError`,这两类语句进入合法语句集合;parser `SQLDiagnostic`(CREATE / DROP INDEX 语法错误或列名 / 类型校验失败)→ `InputError`;`__cause__` 始终保留。
- 边界与依赖方向更新:`tinydb.parser` 仅依赖 Python 标准库,不导入 `executor` / `catalog` / `storage` / `index` / `transaction` / `cli` / `Database`;`tinydb.catalog` 不导入 `parser` / `storage` / `executor` / `index` / `transaction` / `cli` / `Database`;`tinydb.storage` 不导入 `parser` / `catalog` / `executor` / `index` / `transaction` / `cli` / `Database`(原 WP03 边界不变);`tinydb.index` 不导入 `parser` / `catalog` / `storage` / `executor` / `transaction` / `cli` / `Database` / 包根(只导入 Python 标准库);`tinydb.executor` 在 WP05 阶段新增 `import tinydb.index` 与 `import tinydb.catalog`(索引注册表查询),更新 architecture 文档中"executor does not import index"的现状声明为"executor may import parser, catalog, storage, index, errors";`tinydb.database` 仅扩展错误映射表与 supported statements 集合,不修改 `Database.open` / 上下文管理器 / `__init__`。
- 公共 API 与 zero-runtime-dependency 不变:`Database` / `QueryResult` / `TinyDBError` 公共面不动;`CREATE INDEX` / `DROP INDEX` 与索引加速路径在调用方只表现为"新合法语句 + 可选的 WHERE 谓词下放",返回 `QueryResult(columns=(), rows=(), affected_rows=0)` 或 `QueryResult(命中列, 命中行, 0)`;`tinydb.index` 模块与其值对象 / 异常 / B-tree 节点类型不进入包根公共导出;Python 依赖仍为零三方。
- 新增 / 扩展测试:`tests/test_index_engine.py`(B-tree search / range / insert / delete / 空 B-tree / 重复 key 处理 / 重复 rowid / 单页分裂);`tests/test_index_storage_persistence.py`(index leaf / internal / metadata page 持久化 + reopen 后重建 + 旧 WP03/WP04 文件兼容打开);`tests/test_index_ddl_execution.py`(`CREATE INDEX` / `DROP INDEX` 合法与非法路径);`tests/test_index_access_paths.py`(`SELECT WHERE = <literal>` 命中索引 / 范围命中索引 / 命中行集合与全表扫描一致 / 无索引时回退 / `UPDATE WHERE` / `DELETE WHERE` 索引同步);扩展 `tests/test_module_boundaries.py`(新增 `tinydb.index` 不导入既定模块、executor 在 WP05 阶段可导入 `index` 与 `catalog`)、`tests/test_api_contract.py`(`CREATE INDEX` / `DROP INDEX` 返回 `QueryResult(shape)`、索引加速 SELECT 不修改 `.db`)、`tests/test_documentation.py`(README / architecture 描述新 `tinydb.index` 与可达能力、明确不可达能力清单)。
- 更新 `docs/architecture.md`:扩展 `index` 段落为已落地的"node structure / search / insert / delete / range / 不接触 storage 页 / 不解析 SQL / 不拥有事务"声明;`executor` 的"may import"清单改为 `parser, catalog, storage, index, errors`(transaction 仍不在内,留给 WP06);deferred clauses 把"B-tree 索引"移除并标注 WP05 实现,新增"B-tree 索引维护的非事务性"(留给 WP06 事务 + WAL 整合)。更新 `README.md` 描述当前可达的 `CREATE INDEX` / `DROP INDEX` / 单列索引加速 SELECT/UPDATE/DELETE 的 WHERE 等值与闭区间谓词,继续明确不可达的事务 / CLI / 并发 / `JOIN` / `ALTER TABLE` / 视图 / 触发器 / 外键 / 子查询 / 参数化 / 多语句批量 / 索引提示 / 多列索引 / 表达式索引 / 哈希 / GiST / WAL。

**Non-Goals:**

- 不实现事务 / `BEGIN` / `COMMIT` / `ROLLBACK` 执行(留给 WP06);索引维护只在单条 INSERT/UPDATE/DELETE 内回滚,跨语句不一致仍可能在 process crash / 异常退出后出现,但 WP05 接受该语义(与 `tinydb-proposal.md` 中"事务与回滚留给后续 change"一致)。
- 不实现 CLI / REPL(留给 WP07);不实现 `ALTER TABLE` / 视图 / 触发器 / 外键 / `JOIN` / 子查询 / `INSERT INTO ... SELECT` / 参数化语句或多语句批量。
- 不实现并发控制、文件锁、多进程 / 多线程安全或网络服务;`.db` 文件仍为单进程顺序写。
- 不实现 UNIQUE 索引(WP05 阶段索引不强制唯一);`PRIMARY KEY` / `UNIQUE` 约束在 WP02 既定入口由 catalog 校验,与索引无关。
- 不实现多列(组合)索引 / 表达式索引 / 函数索引 / 索引提示 / 索引统计与代价估算;access-path 选择子层按硬编码规则匹配,不引入代价模型。
- 不实现哈希索引 / GiST / GIN / BRIN / partial index / covering index / bitmap index 等其他访问方法;WP05 仅 B-tree。
- 不修改 catalog 既有 `validate_insert` / `validate_update` 入口;不修改 parser / executor 既有 SELECT / WHERE / ORDER BY / LIMIT / OFFSET / GROUP BY / 聚合子句语义;不引入新 storage API 给 data page 路径(`storage.iter_rows` / `append_row` / `update_row` / `delete_row` 接口不变)。
- 不修改 `Database` 公共 API 形态与 zero-runtime-dependency;`SELECT` / `UPDATE` / `DELETE` 走索引路径时对外仍表现为相同语句形态 + 相同 `QueryResult` 形状。
- 索引维护的"写时一致性"仅在单条 INSERT / UPDATE / DELETE 内通过 try/except 强制回滚(storage 回滚 + rethrow `IndexMaintenanceError`),不引入 WAL / shadow paging;索引维护失败时 storage 已经写下的行会被 `delete_row` 反向删除,但 storage 与 index 在异常路径中"已部分写入"的状态在 WP05 阶段不可回滚(留给 WP06)。

## Decisions

### 1. B-tree 的 fanout 与节点布局

B-tree 的"order"在 WP05 阶段定义为 32(即每页最多存 31 个键 + 32 个子指针,落在 4 KB 固定页面里)。`INDEX_LEAF_PAGE` 的数据区定长条目 `(key_bytes(N) + rowid(4))`,slot directory 给出每个槽位的 `(key_length, rowid, payload_offset)`:`key_bytes(N)` 在 WP05 阶段把 INT/FLOAT/TEXT/BOOL 按各类型固定长度规整化(INT → 8 字节带符号 long long,FLOAT → 8 字节 IEEE 754 double,BOOL → 1 字节(`\x00` / `\x01`) + 7 字节 pad,TEXT 前 32 字节 inline,超过 32 字节的 TEXT 字段需拆分 —— WP05 阶段只支持 inline key,TEXT 列长度 ≤ 32 字节纳入索引范围;超过 32 字节的 TEXT 值不进索引条目,但存储层仍记录 rowid 引用),payload 在 slot 头部排开。`INDEX_INTERNAL_PAGE` 同样定长条目 `(key_bytes(N) + child_page_id(4))`,slot directory 与 leaf page 复用同套规则(`header.type = INDEX_INTERNAL`,无 rowid 字段,只在 child pointer 上)。每页 header 含 `page_type` / `tree_id`(`index metadata page id`)/ `parent_page_id`(根页的 parent = 0)/ `key_type`(`INT` / `FLOAT` / `TEXT` / `BOOL`)/ `slot_count` / `first_free_slot_offset`,沿用 WP03 的 page header 大小扩展但保留 page type tag;索引节点不自描述 storage 字节布局,**索引节点布局细节由 `tinydb.index` 模块解释**(`tinydb.storage` 仅按 `INDEX_*_PAGE` type 把字节写入并读出,不做 key / child pointer 解析)。

替代方案:不设 fanout 上限,直接用变长 key 与变长 child pointer,需要为每页维护 free-space bitmap,实现复杂度高,且不影响 WP05 阶段的索引调试/测试性,故不采用。

### 2. 索引键的排序编码

`IndexKey.value` 在 WP05 阶段被规整化为定长字节 `bytes(N)`:
- `INT`:8 字节有符号大端;`None` / NULL 在 WP05 阶段不进索引条目。
- `FLOAT`:8 字节 IEEE 754 double 的位模式(`struct.pack('>d', value)`);正负号按位模式排序,与浮点数的"实际大小"一致(负数更小);`None` / NULL 不进索引条目。
- `BOOL`:1 字节(`\x00` = False / `\x01` = True)+ 7 字节 pad;`None` / NULL 不进索引条目。
- `TEXT`:UTF-8 编码后最多 32 字节;长度不足时右填 `\x00`,超过 32 字节的 TEXT 值在 `Index.insert` 阶段**静默跳过**,不写入索引条目,索引扫描对该 rowid 不可见,全表扫描仍能命中(`WHERE TEXT_col = '长字符串'` 在 WP05 阶段回退到全表扫描)。`IndexRegistry.register_index` 对声明长度超过 32 字节的 TEXT 列直接拒绝,以避免对同一索引列长期混合进 / 不进索引的歧义。`_encode_key` 自身不对超过 32 字节的 TEXT 抛错——它由 `Index.insert` 调用方在拿到键之前决定是否跳过。

比较函数 `_compare_bytes(left, right, key_type) -> int` 在 `tinydb.index` 内部:对 `INT` / `BOOL` 按字节大端字典序比较,对 `FLOAT` 按 IEEE 754 字节位模式比较(等价于浮点排序),对 `TEXT` 按字典序(inline 部分);返回值 `-1` / `0` / `+1`,与 WP04 既定的 `compare_values_for_order` 在 INT/FLOAT/BOOL 上的行为一致(因为我们已经把整数"规整化为 8 字节 + 用同套字节序";TEXT 字典序与 lexicographic order 一致)。

替代方案:把 NULL 作为索引条目(例如用 `\xff` 前缀)。会让索引条目里混进"代表 NULL 的特殊键",而且空集合 / 部分 NULL 行处理会复杂得多,与本阶段"索引不索引 NULL"的简化目标不符,故不采用。

### 3. Storage 内三类 index page 的元数据 layout

`INDEX_METADATA_PAGE` 是索引的"根元数据"页,内容固定大小:
- `index_name`(32 字节,右填空白)
- `table_name`(32 字节)
- `column_name`(32 字节)
- `column_type_token`(1 字节:0 = INT, 1 = FLOAT, 2 = TEXT, 3 = BOOL)
- `tree_height`(2 字节 u16,初始 1 即只有 leaf root)
- `first_leaf_page_id`(4 字节 u32)
- `root_leaf_page_id_or_root_internal_page_id`(4 字节 u32,初始等于 `first_leaf_page_id`)
- `next_metadata_page_id`(4 字节 u32,链入下一条索引的 metadata page;无下条 = 0)
- `metadata_entry_count`(2 字节 u16,即该索引已注册条目数,无索引条目数严格上限,只是统计)
- 数据区其余字节写 `\x00` 填充

`tinydb.storage` 的 `allocate_index_pages(index_metadata_id, n)` 返回连续 n 个未被使用的 page id,`release_index_pages(index_metadata_id)` 把这些 page id 链回 free list(沿用 WP03 既定的 free list 策略)。每个 INDEX_LEAF_PAGE / INDEX_INTERNAL_PAGE 的字节在 storage 层被 `read_index_page(page_id)` / `write_index_page(page_id, bytes)` 整体读写,storage 不解释槽位。

替代方案:让 metadata 嵌入 catalog snapshot 的 index registry section,不给每条索引单独的 metadata page。会要求每次索引操作都重写整个 catalog snapshot,放大 catalog 写入开销;且 WP05 阶段索引页数量不多(单 B-tree 一个 metadata page 即可),单独页面更干净,故不采用。

### 4. Catalog 索引注册表的数据模型

`tinydb.catalog` 在原 `TableSchema` 注册表之外,引入 `IndexRegistry`:
- `IndexDefinition(name: str, table_name: str, column_name: str, column_type: ColumnType, root_page_id: int)`:不可变 dataclass,与 `ColumnDefinition` 同款(frozen=True)。
- `IndexRegistry` 内部状态:`Dict[str, IndexDefinition]`(按索引名索引)+ `Dict[str, Tuple[str, ...]]`(按表名索引到该表的全部索引名)+ 已分配但尚未注册的"幽灵"索引名集合(用于 `CREATE INDEX` 失败时回滚)。
- 入口:
  - `register_index(name, table_name, column_name) -> IndexDefinition`:校验列存在 + 列类型可索引 + 索引名唯一 → 调用 `index.Index.build(table_name, column_name, column_type, storage_iter_rows_callback)` 构造一棵新 B-tree(遍历 `storage.iter_rows(table_name)` 逐行计算列值、调 `Index.insert`,拿到 `root_page_id`),持久化到 storage 的 INDEX_METADATA_PAGE,把 `IndexDefinition` 写回 registry。`build` 失败回滚任何已分配的索引页(`storage.release_index_pages`)。
  - `drop_index(name) -> None`:定位 `IndexDefinition` → 调 `Index.drop()` 释放其 B-tree 节点页与 metadata page(`storage.release_index_pages`)→ 从 registry 删除该 `IndexDefinition`。
  - `get_index(name) -> Optional[IndexDefinition]` / `list_indexes(table_name) -> Tuple[IndexDefinition, ...]`。

替代方案:把索引元数据塞进 `TableSchema`。会让 schema 与索引耦合,且 schema 在 `CREATE INDEX` 后需要变,与原 WP02 的"schema 不可变"约定冲突,故不采用。

### 5. Parser 增量:`CREATE INDEX` / `DROP INDEX` 语法与 AST 节点

parser 新增:
- `CreateIndexStatement(AstNode)`:字段 `name: Identifier` / `table_name: Identifier` / `column_name: Identifier`,frozen dataclass。
- `DropIndexStatement(AstNode)`:字段 `name: Identifier`,frozen dataclass。
- grammar 增量:在 SELECT/UPDATE/DELETE/INSERT/CREATE TABLE/DROP TABLE 派发之后追加两条顶层语句派发,`statement := ... | create_index | drop_index`;`create_index := "CREATE" "INDEX" <name> "ON" <table> "(" <column> ")"`;`drop_index := "DROP" "INDEX" <name>`;不接受 `UNIQUE` 关键字;不接受 `IF NOT EXISTS` / `IF EXISTS`;不接受 `WHERE`;不接受多列;若列名是关键字或包含未识别的 token,parser 抛 `SQLDiagnostic(category="syntax")`。
- parser 既有的"不支持子句"拒绝错误不再触发于本 change 引入的语句;`CREATE INDEX` / `DROP INDEX` 走 parser 派发后由 executor 走 CREATE INDEX / DROP INDEX handler,与 `CREATE TABLE` / `DROP TABLE` 同款。

替代方案:把 CREATE INDEX 的语法扩展为允许 `UNIQUE`。会让 WP05 阶段多一套"唯一约束"语义(唯一性 = catalog 层校验 + B-tree 拒绝重复条目),与本阶段"不引入 UNIQUE 索引"的承诺冲突,故不采用。

### 6. B-tree 操作算法

`tinydb.index.Index` 类封装单棵 B-tree 操作:
- `search(key) -> Tuple[int, ...]`:从 metadata page 的 `root_*_page_id` 起按 `_compare_bytes` 向下二查,直到 leaf,顺序扫描该 leaf page 内所有等于 `key` 的 slot,合并 rowid 集合(同一 rowid 可在 key 相等的多个 leaf slot 出现,WP05 阶段不去重,调用方保证一次 INSERT 写入一条索引条目);返回 `Tuple[int, ...]`(`ORDER BY` 不在此处处理,索引只返回 rowid 集合,排序由上层 access-path 子层完成)。
- `range(lo, hi, inclusive_lo, inclusive_hi) -> Tuple[int, ...]`:从 `first_leaf_page_id` 顺序遍历 leaf 链表,逐 leaf page 顺序扫描满足 `_compare_bytes(key, lo) >= 0` / `<= 0` 等条件的 slot,合并 rowid 集合(允许重复 rowid,调用方 / row-evaluation 子层负责唯一)。
- `insert(key, rowid)`:从 root 下行,找到应插入的 leaf page,若该 leaf 页未满则就地写入 slot 并 `write_index_page`;若已满则触发 split:把 31 个键 + 32 个 child pointer 按中位数(第 16 个键)分裂为左/右两个 leaf page,中位数键上升至新分配的 `INDEX_INTERNAL_PAGE` 作为根;递归向上分裂直至 root,root 分裂时新分配一个 `INDEX_INTERNAL_PAGE` 作为新根并把 `metadata.first_leaf_page_id` / `metadata.root_*_page_id` 同步更新。分裂过程中任何 `storage.allocate_index_pages` / `write_index_page` 失败抛 `IndexMaintenanceError`,已分配页在 catch 路径调 `storage.release_index_pages` 回滚(若 storage 已部分写入则保留,标记索引为"损坏",下次 search/range 命中时由 access-path 子层回退到全表扫描)。
- `delete(key, rowid)`:从 root 下行,找到 leaf page 中匹配 (key, rowid) 的 slot,标记 slot 为 `deleted` 并 `write_index_page`;若该 leaf 页 `deleted` slot 占比超过阈值(本阶段阈值 = 50%),则与左右 sibling leaf 做 rebalance(选兄弟 + 旋转键);若仍紧张则与兄弟合并(merge),递归向上。若删除使 root 内部页只剩一个 child,root 退化(删除 root 内部页 + 把唯一 child 提升为新 root)。rebalance / merge 过程中 `storage.write_index_page` 失败抛 `IndexMaintenanceError`,已写下的 partial state 由 caller(INSERT/UPDATE/DELETE handler)回滚 storage 行后 rethrow。
- `Index.build(table_name, column_name, column_type, *, page_io, iter_rows) -> Index`:CREATE INDEX 时从已有数据重建 B-tree 的入口。该入口由 catalog `IndexRegistry.register_index` 调用:
  1. 调 `page_io.allocate_index_pages(2)` 拿到 metadata page id + 初始 root leaf page id;在 metadata page 内写入索引名 / 表名 / 列名 / column_type_token / `tree_height=1` / `first_leaf_page_id=root_leaf_page_id` / `root_leaf_or_internal_page_id=root_leaf_page_id` / `next_metadata_page_id=0` / `metadata_entry_count=0`。
  2. 迭代 `iter_rows(table_name)`,对每行解出 row image,取 `column_name` 对应值;若 `value is None` 跳过;若 column_type 是 TEXT 且 UTF-8 长度 > 32 也跳过;否则调 `Index.insert(value, rowid)`。
  3. 任何一次 `Index.insert` 抛出 `IndexMaintenanceError`:build 路径记录所有 build 阶段新分配的 page id,在 catch 路径调 `page_io.release_index_pages(所有已分配 page id)`,然后 rethrow。
  4. 全部成功后,build 把 metadata page 与最终 root leaf 写回(`Index.insert` 内部已经做了 `write_index_page`,build 只需要保证 metadata page 已经持久化),返回新 `Index` 实例。
  该入口只读 `iter_rows`、不修改任何 storage 行;`Index.__init__(self, *, index_definition, metadata_page_id, page_io)` 在 WP05 阶段只接收已校验的 `IndexDefinition`,**不重新校验 column_type**,**不在构造时调用 page_io**(所有 page IO 推迟到 search/range/insert/delete/build/drop)。
- `Index.drop() -> None`:DROP INDEX 时释放 B-tree 所有页面的入口。该入口由 catalog `IndexRegistry.drop_index` 调用:
  1. 从 metadata page 读出 `first_leaf_page_id` 与 `root_leaf_or_internal_page_id`。
  2. 沿 leaf 链(`first_leaf_page_id` 起,每页 `next_leaf_page_id` 字段,末尾 0)收集所有 leaf page id。
  3. 若 `tree_height > 1`,从 root internal page 起递归遍历 child pointer 收集所有 internal page id;否则不遍历。
  4. 收集到的 leaf + internal page id 与 metadata page id 合并,**metadata page id 放最后**(以避免遍历中读到无效指针——即使遍历过程中出错,metadata 仍是单一权威记录)。
  5. 任何 `page_io.read_index_page` 在遍历中抛错:已成功枚举的 page id 立即 `page_io.release_index_pages`,然后抛 `IndexMaintenanceError`。
  6. 全部成功枚举后,一次性 `page_io.release_index_pages(所有 page id)`,DROP INDEX 流程结束,`IndexRegistry.drop_index` 把 `IndexDefinition` 从 registry 删除。
- B-tree 操作不调用 parser / executor / catalog / cli / database / package root;只调用 `tinydb.storage` 提供 `read_index_page` / `write_index_page` / `allocate_index_pages` / `release_index_pages`(以及 `storage.iter_rows(table_name)` 用于初始 build)接口。

替代方案:用 skip list / 红黑树代替 B-tree。让索引页持久化退化为"序列化整棵内存树",在 `INSERT` / `UPDATE` / `DELETE` 时需要序列化整棵并写一个 page,效率反而不如 B-tree;且教学价值 B-tree 更强,故不采用。

### 7. Access-path 选择子层规则

`executor` 内新增 `try_pick_index_access_path(where_expr, table_schema, index_registry) -> Optional[IndexAccessPlan]`:
- 接收 WP04 既定的 `WHERE Expression`,递归下降解析:
  - 若 `where_expr` 是 `BinaryExpression(op="=" AND lIdent=ident AND rLiteral=lit)`,且 `ident` 是 `table_schema.column_name`,`index_registry.list_indexes(table_name)` 中存在 `IndexDefinition(column_name=ident, ...)`(且 column_type 可索引),返回 `IndexAccessPlan(kind="EQ", index_name, column_name, literal=lit)`;否则继续下钻。
  - 若 `where_expr` 是 `BinaryExpression(op="AND")`:
    - 递归 `lExpr` / `rExpr`,只有同时存在一棵子树能命中索引时,才合并为 range plan:形如 `Binary(op=">=") AND Binary(op="<=")`(左右均是对同一列 `ident` 的比较),`rExpr` 必须有 `lo` / `hi` 至少一个且属于 `[[>=|>] x, [<|<=] y]`;返回 `IndexAccessPlan(kind="RANGE", index_name, column_name, lo, hi, inclusive_lo, inclusive_hi)`。
    - 若左右子树中至少一棵是命中索引的(等值 / 范围),其余子树仍由 row-evaluation 子层求值,access-path 子层返回 `IndexAccessPlan` 并附 `residual_expr`(剩余 AND 节点)。
  - 不接受 `OR` / `IN` / `LIKE` / `BETWEEN` / 子查询 / `<>` 或 `!=`:`try_pick_index_access_path` 直接返回 `None`,SELECT/UPDATE/DELETE 走 WP04 既定全表扫描 + `evaluate_where`。
- 在 SELECT handler / UPDATE handler / DELETE handler 入口:
  - `access_plan = try_pick_index_access_path(...)` 为非 `None` 时,改走"用 `Index.search` 或 `Index.range` 取 rowid 集合 → 按 rowid 单点 `read_row`(storage 新增 `read_row(table_name, rowid) -> bytes`,但 WP05 阶段复用 `iter_rows` 的迭代器逻辑,把 rowid 等于该值的行逐行返回)→ 用 WP04 既定 `evaluate_where(residual_expr, row_values, schema)` 过滤剩余 AND 节点 → 走原 SELECT / UPDATE / DELETE 主体流程"。
  - `access_plan` 为 `None` 时,走原 SELECT / UPDATE / DELETE handler(WP04 既定全表扫描 + `evaluate_where`)。

替代方案:基于代价估算的优化器。需要统计信息(每列基数 / 唯一值数),与"WP05 阶段不引入统计信息"承诺冲突;且对教学价值无增益,故不采用。

### 8. INSERT/UPDATE/DELETE 索引维护与回滚顺序

`executor.execute_insert` 的固定顺序:

1. 在 catalog `validate_insert` 通过后,调 `storage.append_row(table_name, row_bytes)` 得到新 `rowid`。
2. 若成功,枚举 `index_registry.list_indexes(table_name)`,对每条索引计算列值(`evaluate_expression` 或直接 `row_values[column_index]`):
   - 若列值为 `None`(NULL),跳过该索引。
   - 否则 `index.insert(value, rowid)`;若该 `Index.insert` 抛出 `IndexMaintenanceError`,在 catch 路径调 `storage.delete_row(table_name, rowid)`(回滚 storage append)再 rethrow。
3. 若所有索引维护成功,返回 `QueryResult(columns=(), rows=(), affected_rows=1)`;失败路径沿用既有 `_EXECUTOR_ERROR_MAP` 翻译为公共 `ConstraintError`。

`executor.execute_update` 的固定顺序(命中行集合由 WP04 WHERE 过滤或本 change 的 access-path 选择):

1. 对每条匹配行,先按"被赋值列同时也是某索引列"的所有索引收集 `(index_defn, old_value)`;若有,逐一 `index.delete(old_value, rowid)`;任何 `Index.delete` 抛 `IndexMaintenanceError`,在 catch 路径对所有已处理的索引 `index.insert(old_value, rowid)`(回滚已删除的索引条目)+ 回滚所有已更新的 storage 行 + rethrow。
2. 写回 `storage.update_row(table_name, rowid, new_row_bytes)`(catalog 已校验类型);`storage.update_row` 抛错则同上回滚。
3. 再按"被赋值列同时也是某索引列 + 该列是某索引列"对每条索引 `index.insert(new_value, rowid)`;抛 `IndexMaintenanceError` 则需要再次回滚(本次重新调 `index.delete(new_value, rowid)` + 把已写回的 storage 行改回原值 + rethrow)。
4. 全部成功 → 更新受影响行计数,返回 `QueryResult`。

`executor.execute_delete` 的固定顺序:

1. 对每条匹配行,先按"被 WHERE 命中列(若有) + 该表所有索引列"收集 `(index_defn, value)`;逐一 `index.delete(value, rowid)`;任何 `Index.delete` 抛 `IndexMaintenanceError` → 回滚已 `delete` 的索引条目(用 `index.insert`)+ 跳过该行的 storage delete 并 rethrow。
2. `storage.delete_row(table_name, rowid)`;失败同上回滚。
3. 全部成功 → 返回 `QueryResult`。

替代方案:把 storage 和 index 写入合并为单一"事务"(WAL 或 shadow paging)。属于 WP06 范畴;本阶段在单条 INSERT/UPDATE/DELETE 内部 try/except 顺序回滚,跨语句不一致留给 WP06。

### 9. 文件格式演进与旧文件兼容

- file header page 完全沿用 WP03:`magic=TINYDB\x00\x01`, `version=1`, `page_size=4096`, `total_page_count`, `catalog_root_page_id`;不新增 magic / 不新增 version。
- WP03 的 catalog snapshot 在 WP05 阶段扩展:`catalog_root_page` 内追加"index registry section"(slot-from-end 编码,放在 tables section 之后),记录每条索引的 `(name, table_name, column_name, column_type_token, root_metadata_page_id)`。`CREATE INDEX` 在 storage 内被持久化到 `index_metadata_page` + 在 catalog snapshot 的 index registry section 追加记录。
- 旧 WP03/WP04 数据库文件打开时:storage load catalog root page → tables section 可读 → index registry section 为空(旧文件没有该 section,被 storage 视为 0 entries);不需要迁移。`CREATE INDEX` 在旧文件上第一次会调 `storage.allocate_index_pages` 拿新 page id(从 `total_page_count` 起递增)并 `write_index_page`。
- file format version 字段在 WP05 阶段保持 `1`;catalog snapshot schema 字段长度由 page size 4096 与 slot-from-end 编码自动适应(WP03 的 catalog snapshot 已用 page 大小作为隐式上限,index registry section 在新文件内写入,旧文件无该 section)。

替代方案:升级 version 到 2。需要 cat_version 兼容性与迁移代码,增大 WP05 阶段体积,与"零迁移 + 旧文件直接可被 WP05 storage 打开"目标不符,故不采用。

### 10. 错误分类与翻译

`Database.execute(sql)` 在 WP04 已确立的 `_map_internal_errors` 通道上扩展:
- 新增 `_EXECUTOR_ERROR_MAP`:
  - `IndexNotFoundError → ConstraintError`
  - `IndexMaintenanceError → ConstraintError`
- parser `SQLDiagnostic`(CREATE / DROP INDEX 语法错误、列名不存在的早期拒绝等)→ `InputError`,走 `_map_parser_errors`。
- `_map_unsupported_statement`:WP04 已不再把 `SELECT` 列入;WP05 改为:`CREATE INDEX` / `DROP INDEX` 不再列入,`BEGIN` / `COMMIT` / `ROLLBACK` / `ALTER TABLE` 仍列入。
- 所有翻译保留原始内部异常作为 `__cause__`。

### 11. 边界与依赖方向

- `tinydb.parser`:仅依赖 Python 标准库;不导入 `executor` / `catalog` / `storage` / `index` / `transaction` / `cli` / `Database`;本 change 新增的 `CreateIndexStatement` / `DropIndexStatement` AST 节点不进入包根公共导出。
- `tinydb.catalog`:不导入 `parser` / `storage` / `executor` / `index` / `transaction` / `cli` / `Database`;本 change 新增的 `IndexDefinition` 值对象不进入包根公共导出。
- `tinydb.storage`:不导入 `parser` / `catalog` / `executor` / `index` / `transaction` / `cli` / `Database`(原 WP03 不变);本 change 新增的 `INDEX_*_PAGE` type 字节读写原语不进入包根公共导出。
- `tinydb.index`:仅依赖 Python 标准库;不导入 `parser` / `catalog` / `storage` / `executor` / `transaction` / `cli` / `Database` / 包根;但通过接口 + 调用约定使用 `tinydb.storage` 提供 `read_index_page` / `write_index_page` / `allocate_index_pages` / `release_index_pages` / `iter_rows`(后者供 `Index.build` 用);为避免循环导入,`tinydb.storage` 与 `tinydb.index` 各自的入口应**只在类型注解 + 公开函数签名上交叉引用**,运行时通过调用方(executor / catalog)在编排层注入依赖(`Index` 构造时拿 `PageIO` 接口)。
- `tinydb.executor`:WP05 阶段 `import tinydb.index` + `import tinydb.catalog`(索引注册表查询);更新 architecture 文档 "may import" 清单为 `parser, catalog, storage, index, errors`。
- `tinydb.database`:仅扩展 `_EXECUTOR_ERROR_MAP` 与 `_map_unsupported_statement` 分支;不修改 `Database.open` / 上下文管理器 / `__init__`。
- 测试:`tests/test_module_boundaries.py` 在 WP05 阶段新增 `tinydb.index` 边界用例(不导入 parser / storage / executor / transaction / cli / database / 包根),更新 executor 导入清单断言(parser / catalog / storage / index / errors),parser / catalog / storage 边界用例不变。

替代方案:让 `tinydb.index` 调用 `tinydb.storage` 的具体函数(直接 `import tinydb.storage as _storage`)。会引发 storage → index 的反向依赖风险(storage 不能 import index,但 index import storage 后两者仍是单向);为避免未来 storage 引入索引读写时不知情地破坏边界,本阶段引入一个 `tinydb._pageio` 接口层(`tinydb.index` 与 `tinydb.storage` 之间共享),由 `executor` / `database` 装配时把 storage 实例注入 index 实例 —— 但这会增加额外的装配复杂度。故折中:让 `tinydb.index` 在模块层不 import `tinydb.storage` 的具体模块,**只在类型注解上引用 `tinydb.storage.Storag***`,运行时由 `Index.__init__(self, ..., page_io: Any)` 接收注入的 page_io 实例,annotation 内 `page_io` 类型用 `Protocol`-style 接口 `tinydb.index._IndexPageIO`(protocol),由 `tinydb.storage.Storage` 在 `__init__` 时实现该 protocol。这样 `tinydb.index` 不 import `tinydb.storage`,而 `tinydb.storage` 也不需要 import `tinydb.index`,依赖注入发生在更上层(executor / database 装配层)。

### 12. 公共 API 与 zero-runtime-dependency 不变

- `Database` / `QueryResult` / `TinyDBError` 公共面不动;`CREATE INDEX` / `DROP INDEX` 成功路径首次返回 `QueryResult(columns=(), rows=(), affected_rows=0)`;`SELECT ... WHERE ...` 走索引路径时仍返回 `QueryResult(命中列, 命中行, 0)`,`.db` 文件字节不变(索引维护产生的 storage 写入属于"INSERT-UPDATE-DELETE 写路径",不在 SELECT 路径上发生)。
- 新增内部异常(`IndexNotFoundError` / `IndexMaintenanceError`)继承 `Exception`,不进入包根公共导出。
- Python 依赖仍为零三方;`tinydb.index` 模块与 `tinydb.storage` 的新 page 类型仅使用 Python 标准库(struct / typing / dataclasses)。

## Risks / Trade-offs

- [B-tree 在分裂 / rebalance 期间的 partial state 在 process crash 后留下"已部分写入"索引] → 文档明示该语义留给 WP06 WAL;`open()` 时 storage 检测到孤儿索引页(无 metadata page 引用的 `INDEX_LEAF_PAGE` / `INDEX_INTERNAL_PAGE`)会被 storage 加入 free list,索引本身在 reopen 后由 metadata page 重建(rebuild via `storage.iter_rows`);WP05 阶段不实现自动 rebuild,只实现"孤儿页清理"。
- [access-path 选择子层只支持等值 + 双边闭/开区间,OR / `IN` / `LIKE` / `BETWEEN` / 子查询 / `<>` 等直接回退到 WP04 全表扫描] → 命中行集合与 `QueryResult` 形状与 WP04 完全一致;文档明示"不支持 OR / `IN` 等复杂 WHERE 谓词的索引下推"。
- [TEXT 列超过 32 字节不进索引条目但 storage 仍记录 rowid 引用] → TEXT 长 key 不进索引但 rowid 也不写入(等价于长 key 完全脱离索引扫描),因此 `WHERE TEXT列 = '超长字符串'` 在 WP05 阶段会回退到全表扫描;文档明示该限制。
- [NULL 列不进索引条目] → `WHERE TEXT列 IS NULL` / `WHERE TEXT列 IS NOT NULL` 在 WP05 阶段回退到全表扫描(因为 NULL 不在索引中);与 SQLite / PostgreSQL 的 `IS NULL` 部分索引语义有差异,文档明示。
- [索引维护的非事务性(单条 INSERT/UPDATE/DELETE 内 try/except 回滚,跨语句不一致仍可能)] → 与 `tinydb-proposal.md` 中"事务与回滚留给后续 change"一致;跨语句一致性留给 WP06 WAL。
- [B-tree order 32 是固定值,不依据 key 类型自适应] → 简化实现与测试;若 INT 8 字节 + rowid 4 字节 = 12 字节/条目,4 KB 页可容纳 ~340 条;若 TEXT 32 字节 + rowid 4 字节 = 36 字节/条目,~115 条。文档明示该 order 是固定常量,后续如需自适应可作为 WP 后扩展点。
- [索引页不复用 data page 的 per-row slot directory] → index internal / leaf page 的 slot directory 是定长 `(key_length, payload_offset)` 而非变长 data row(`VariableLengthRecord`),与 data page 的 layout 不兼容;storage 内引入两类 page slot 编码(`DATA_ROW_SLOT` 与 `INDEX_ENTRY_SLOT`),`read_index_page` / `write_index_page` 与既有 data row 路径解耦;增加 storage 内 layout 复杂度,文档明示。
- [storage 与 index 通过 Protocol-style 接口在 runtime 注入依赖,而不是 module-level import] → 装配关系在 executor / catalog 层显式(`Index(page_io=storage_instance)`);`tests/test_module_boundaries.py` 仍然断言 `tinydb.index` 不导入 `tinydb.storage`,从而把"模块图与装配图"分两套验证;若未来引入新 page type 则只需在 `Protocol` 中扩展。
- [`tinydb.storage` 与 `tinydb.index` 通过 protocol 解耦带来的额外虚函数调用开销] → 单条 search/range 调用 `read_index_page` / `write_index_page` 各一次 protocol dispatch,与直接函数调用相比开销在纳秒级,远小于 storage 的 `read` / `write` I/O 开销,可接受。
- [catalog 与 index 之间存在双向协作(`register_index` 需要 `Index.build` + `IndexRegistry`,`Index.drop` 需要释放 metadata page 后从 registry 移除)] → 把装配逻辑放在 catalog 的 `register_index` / `drop_index` 入口内,`tinydb.index` 不反向依赖 catalog;`Index` 只接收 protocol 接口 + `IndexDefinition` 参数,不持有 catalog 引用。
- [并发读与单进程顺序写仍受 WP00 Out of Scope 约束] → 同一进程内单线程访问由 buffer pool + FIFO 顺序 flush + WP04 既定的 read-only `iter_rows` 路径 + WP05 新增的 read-only `Index.search` / `Index.range` 路径共同保证基本安全。
- [如果 B-tree 的 split 触发 `IndexMaintenanceError`,该 partial state 在下次 SELECT 命中此索引时会被 access-path 子层检测到并回退到全表扫描;但 `Index` 对象本身在内存中仍持有旧 root_page_id 引用,在 executor 跨多次 execute 时可能仍被错误使用] → executor 在每个 `execute()` 入口从 catalog registry 重新解析 `IndexDefinition.root_page_id` 并构造 `Index` 实例,跨 `execute()` 调用不缓存旧 `Index` 对象;`Index` 实例只在单条 SELECT/UPDATE/DELETE handler 内生存,handler 退出后被 GC。

## Migration Plan

本 change 为新增能力,既存 `.db` 文件无需迁移(WP03/WP04 旧文件可被 WP05 storage 打开并视为空索引注册表)。交付顺序:

1. 在 `tinydb.storage` 内新增 `INDEX_INTERNAL_PAGE` / `INDEX_LEAF_PAGE` / `INDEX_METADATA_PAGE` 三类 page type 与 `allocate_index_pages` / `release_index_pages` / `read_index_page` / `write_index_page` 持久化原语;扩展 catalog snapshot 持久化为"tables section + index registry section";`storage.iter_rows` 接口不变。
2. 在 `tinydb.catalog` 内新增 `IndexDefinition` 值对象与 `IndexRegistry`,暴露 `register_index` / `drop_index` / `get_index` / `list_indexes` 入口(暂不调用 `Index.build`,只把 `IndexDefinition` 写入内存注册表与 catalog snapshot)。
3. 在 `tinydb.index` 内定义 `Index` 类的接口 + B-tree 算法骨架(search / range / insert / delete / split / rebalance)与 `IndexMaintenanceError` / `IndexNotFoundError`;`Index` 接收 protocol 风格的 `page_io` 接口(由 storage 在 runtime 提供);`Index.build(table_name, column_name, column_type, iter_rows_callback)` 完整实现。
4. 在 `tinydb.parser` 内增加 `CreateIndexStatement` / `DropIndexStatement` AST 节点 + grammar 增量(只接受单一列名 + 不接受 UNIQUE / IF EXISTS / 表达式)。
5. 在 `tinydb.executor` 内:
   - 新增 `execute_create_index(database, statement)` / `execute_drop_index(database, statement)`,通过 `_EXECUTOR_ERROR_MAP` 把异常映射到公共 `ConstraintError`;成功路径返回 `QueryResult(columns=(), rows=(), affected_rows=0)`。
   - 在 `execute_insert` 的 storage append 之后调用每条索引的 `index.insert`,失败回滚 storage append。
   - 在 `execute_update` / `execute_delete` 维护索引(在 storage 改写 / 删除前后调 `Index.delete` / `Index.insert` / `Index.delete`,失败回滚)。
   - 在 `execute_select` / `execute_update` / `execute_delete` 入口处调用 `try_pick_index_access_path`,命中索引时改走"索引 search / range → rowid 单点 read_row → `evaluate_where` 求剩余 AND 节点";未命中回退到 WP04 既定全表扫描 + `evaluate_where`。
6. 在 `tinydb.database` 内扩展 `_EXECUTOR_ERROR_MAP`(`IndexNotFoundError` / `IndexMaintenanceError` → `ConstraintError`)+ `_map_unsupported_statement`(移除 `CREATE INDEX` / `DROP INDEX` 触发)+ 顶层语句派发分支加入 CREATE INDEX / DROP INDEX。
7. 新增 `tests/test_index_engine.py`(B-tree 算法)、`tests/test_index_storage_persistence.py`(索引页持久化 + reopen 重建 + 旧 WP03/WP04 文件兼容)、`tests/test_index_ddl_execution.py`(`CREATE INDEX` / `DROP INDEX` 正负路径)、`tests/test_index_access_paths.py`(索引加速 SELECT/UPDATE/DELETE + 无索引回退);扩展 `tests/test_module_boundaries.py` / `tests/test_api_contract.py` / `tests/test_documentation.py`。
8. 更新 `docs/architecture.md`(扩展 `index` 边界 + 更新 executor "may import" 清单 + 移除 deferred clauses 中的"B-tree 索引" + 新增"B-tree 索引维护非事务性"留给 WP06)与 `README.md`(描述新 `tinydb.index` 边界 + 可达与不可达能力)。

回滚策略:删除 `tinydb.index` 模块与新增 page type;catalog `IndexRegistry` / 索引注册表持久化 section 移除,Executor `execute_create_index` / `execute_drop_index` 与 `try_pick_index_access_path` 子层移除,`execute_insert` / `execute_update` / `execute_delete` 回到 WP04 既定路径(无索引维护);parser 移除 `CreateIndexStatement` / `DropIndexStatement` 与 grammar 增量;`Database.execute` 把 `CREATE INDEX` / `DROP INDEX` 重新列回 `UnsupportedOperationError`;旧 WP03/WP04 `.db` 文件无副作用,索引注册表 section 的解析在旧文件上自然为空。parser / catalog / storage / 错误分类 / `QueryResult` 与公共 API 契约均不修改。

## Open Questions

无。

### 13. DROP TABLE 与 IndexRegistry 的级联行为

`IndexRegistry` 在 WP05 阶段独立于 `TableSchema`(Decision 4),这意味着 DROP TABLE 不主动清索引会留下指向不存在表的孤儿 `IndexDefinition`。executor 在 WP05 阶段必须显式级联:

- `executor.execute_drop_table(name)`:在调 `catalog.drop_table(name)` 之前,先枚举 `IndexRegistry.list_indexes(name)`,对每条索引:
  1. 调 `Index.drop()`(Decision 6 的 page-release 流程),释放 B-tree 全部 page;
  2. 调 `IndexRegistry.drop_index(name)`,把 `IndexDefinition` 从注册表移除;
  3. 任一步抛 `IndexMaintenanceError`:已 drop 的索引不可回滚(WP05 不引入事务),catalog registry 可能处于"索引元数据已删但 B-tree page 已释放"的不一致状态——文档明示该窗口存在,留给 WP06 WAL 整合;异常继续向上抛,由 `_EXECUTOR_ERROR_MAP` 翻译为 `ConstraintError`。
- 级联顺序固定为"先释放 B-tree 页面,再删除 registry 条目":若反过来,在 B-tree 尚未释放时 catalog 内已无对应 `IndexDefinition`,任何 SELECT/UPDATE/DELETE 命中残留 B-tree 页面会读到无效指针。
- 级联后 `catalog.drop_table(name)` 触发 storage `unregister_table(name)`(WP03 既定行为),并把 catalog snapshot 的"index registry section"与 tables section 一并写回。

### 14. 主 spec delta 映射

本 change 直接修改的 5 个 main spec Requirement 一一对应如下,作为后续 `/opsx:continue` 生成 delta spec 时的输入清单:

- `sql-parser-ast` →
  - `Supported lexical grammar` Requirement:词法层识别 `INDEX` / `ON` 两个新关键字。
  - `DDL statement ASTs` Requirement:AST 层新增 `CreateIndexStatement(name, table_name, column_name)` 与 `DropIndexStatement(name)` 两个 frozen positioned 节点;`CREATE INDEX` / `DROP INDEX` 进入 parser 顶层派发;`UNIQUE` / `IF NOT EXISTS` / `IF EXISTS` / 多列 / 表达式 / `WHERE` 一律以 `SQLDiagnostic(category="syntax")` 拒绝。

- `storage-engine` →
  - `Page type model` Requirement:从三类(catalog / data / free)扩展为六类(追加 `INDEX_INTERNAL_PAGE` / `INDEX_LEAF_PAGE` / `INDEX_METADATA_PAGE`)。
  - `Catalog snapshot persistence` Requirement:catalog snapshot 在 tables section 之后追加"index registry section",记录 `(index_name, table_name, column_name, column_type_token, root_index_metadata_page_id)`。

- `basic-dml-execution` →
  - `Executor dependency direction` Requirement:`tinydb.index` 从禁列移到允许列(`tinydb.transaction` / `tinydb.cli` / `tinydb.database` / 包根仍保持禁列)。
  - `INSERT execution` Requirement:在 storage append 之后同步对每个已注册索引 insert(key, rowid),索引维护失败回滚 storage append。
  - `Supported DDL and DML statement set` Requirement:追加 `CREATE INDEX` / `DROP INDEX` 两条合法语句入口。

- `query-execution` →
  - `Executor row-evaluation sublayer` Requirement 与 `Query execution dependency direction` Requirement:`tinydb.index` 从两个禁列同时移到允许列;row-evaluation 子层在 WP05 阶段继续只接收 `(row image, target schema)` 对,不直接调用 `tinydb.index`——放宽仅为支持 executor 顶层 SELECT/UPDATE/DELETE handler 通过 access-path 子层访问 `Index`。
  - `SELECT execution pipeline` / `UPDATE execution with optional WHERE` / `DELETE execution with optional WHERE` Requirements:三条 handler 入口处插入 access-path 选择子层,无合适索引时回退到 WP04 既定全表扫描 + `evaluate_where`,两边命中行集合与 `QueryResult.shape` 一致。

- `database-api-contract` →
  - `Database execution entry point` Requirement:`execute(sql)` 对合法 `CREATE INDEX` / `DROP INDEX` 返回 `QueryResult(columns=(), rows=(), affected_rows=0)`;`SELECT` / `UPDATE` / `DELETE` 在有索引时仍返回合法 `QueryResult` 且 `.db` 文件字节不变。
  - `Query execution error translation` Requirement:翻译表追加 `IndexMaintenanceError → ConstraintError` 与 `IndexNotFoundError → ConstraintError`,`__cause__` 保留。
  - `WHERE-driven UPDATE and DELETE execution contract` Requirement:声明索引同步维护保证——索引命中路径下 `UPDATE` / `DELETE` 在 storage 改写 / 删除前后同步维护所有受影响索引。

除上述 5 个 modified 之外,本 change 新增 `index-engine` 与 `index-ddl-execution` 两个 new capability,前者(`index-engine`)已作为 `specs/index-engine/spec.md` 落地,后者(`index-ddl-execution`)覆盖 parser / catalog / executor / storage / database 五个模块的 DDL 增量并以独立 delta spec 形式落地。`CREATE INDEX` / `DROP INDEX` / 单列 B-tree / access-path 选择子层(等值 + 双边闭/开区间谓词)/ INSERT-UPDATE-DELETE 索引维护顺序 / storage 内 index 页持久化 / 文件格式兼容性(不升级 version)/ 接口注入式 storage-index 解耦 / executor 错误翻译扩展在 design 与 proposal 内已固定;`Database.execute("CREATE INDEX ...")` 与 `"DROP INDEX ..."` 的 `QueryResult(columns=(), rows=(), affected_rows=0)` 形状、access-path 选择子层对 OR / `IN` / `LIKE` / `BETWEEN` / `<>` 等复杂 WHERE 谓词的回退规则、索引维护的"单条 INSERT/UPDATE/DELETE 内回滚,跨语句不一致留给 WP06"语义均已写入 design 与 proposal;事务 / `BEGIN` / `COMMIT` / `ROLLBACK` 执行 / CLI / REPL / 并发控制 / `ALTER TABLE` / `JOIN` / 视图 / 触发器 / 外键 / 子查询 / `INSERT INTO ... SELECT` / 参数化查询 / 多语句批量 / 索引提示 / 表达式索引 / 多列索引 / `UNIQUE` 索引 / 哈希 / GiST / WAL / 跨语句回滚在本 change 内明确不可达。
