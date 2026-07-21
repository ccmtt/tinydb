## Why

tinydb 需要先建立一个稳定、可测试且零运行时外部依赖的 Python 项目基础，使后续 SQL、存储、执行、索引和事务能力能够沿明确的模块边界独立演进。现在先固定公共 API 与工程契约，可以避免后续 change 重复定义入口、结果类型和错误语义。

## What Changes

- 建立 Python 包、测试和基础项目文档的目录与入口约定。
- 定义 `Database` 对象及 `db.execute(sql)` 公共接口契约，但不提供 SQL 执行能力。
- 定义统一查询结果对象，作为后续查询与数据修改结果的稳定边界。
- 定义公共错误类型体系，使调用方能够区分输入、状态、约束、存储和内部错误类别。
- 定义 `Database` 公共边界的错误转换契约，使未来内部异常映射为公共错误类别并保留原始异常链；本 change 只提供可测试的边界机制，不接入任何数据库操作。
- 固定 parser、catalog、storage、executor、index、transaction 与 CLI 的模块职责和依赖边界。
- 约束 Python 包的运行时使用标准库、零外部依赖；开发和测试工具不属于运行时依赖。
- 明确本 change 只搭建基础结构与契约，不实现 SQL parser、数据存储、DDL/DML、B-tree、事务或 CLI 行为。

## Capabilities

### New Capabilities

- `python-project-foundation`: 定义 Python 包结构、核心模块边界、测试目录与入口、零运行时外部依赖约束及基础项目文档要求。
- `database-api-contract`: 定义 `Database`、`execute(sql)`、统一查询结果对象和公共错误类型体系的可观察接口契约，不承诺具体数据库操作已经实现。

### Modified Capabilities

无。

## Impact

- 新增 tinydb Python 包与测试的基础结构，以及安装、测试和架构说明等基础文档。
- 建立后续 parser、catalog、storage、executor、index、transaction 和 CLI changes 必须遵守的模块边界。
- 建立后续功能实现所依赖的公共 Python API、结果对象、错误类型及跨边界错误转换契约。
- 不产生数据库文件格式，不处理 SQL，不持久化数据，也不提供 DDL、DML、索引、事务或 CLI 功能。
