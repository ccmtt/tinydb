## 1. Python 工程基础

- [x] 1.1 创建可安装的 `tinydb` 包、独立测试目录和标准库测试入口，并配置包元数据为零运行时外部依赖
- [x] 1.2 添加包导入与元数据契约测试，验证干净环境无需第三方运行时包即可导入，且未声明外部运行时依赖

## 2. 公共 API 契约

- [x] 2.1 定义 `TinyDBError` 公共基类及 `InputError`、`StateError`、`ConstraintError`、`StorageError`、`UnsupportedOperationError`、`InternalError` 分类，并验证统一捕获和分类捕获行为
- [x] 2.2 定义包含 `columns`、`rows` 和非负 `affected_rows` 的不可变 `QueryResult`，将列与行规范化为只读有序序列，并测试查询型、修改型和拒绝变更场景
- [x] 2.3 定义无构造副作用的 `Database` 门面及 `execute(sql)` 签名，使当前所有调用明确抛出 `UnsupportedOperationError`，且不解析 SQL、不返回伪造结果、不创建或修改文件
- [x] 2.4 在 `tinydb` 包根仅重导出规定的 `Database`、`QueryResult` 和公共错误类型，并添加测试防止内部模块类型进入公共导出面

## 3. 内部模块边界

- [x] 3.1 建立 `parser`、`catalog`、`storage`、`executor`、`index`、`transaction` 和 `cli` 的包结构与职责说明，仅保留边界声明，不加入任何数据库行为
- [x] 3.2 建立并验证单向依赖约束：`Database` 作为组合根，`executor` 为协调层，底层模块不反向依赖门面、CLI 或 executor，parser 和 storage 不跨越其禁止边界
- [x] 3.3 验证 `cli` 边界只依赖公共 `Database` API，且导入包、构造公共值对象或构造 `Database` 均不会加载 CLI、启动事务或产生磁盘副作用

## 4. 基础文档

- [x] 4.1 编写安装与测试说明，记录标准库测试命令、零运行时外部依赖约束及当前可用的公共 API 契约
- [x] 4.2 编写架构说明，记录各内部模块职责、允许的依赖方向以及未来内部异常跨越 `Database` 边界时映射为公共错误并保留异常原因的规则
- [x] 4.3 明确记录 SQL 解析与执行、数据库文件与持久化、DDL/DML、类型和约束、索引、事务及 CLI 行为均未实现，且不提供可成功运行 SQL 的示例

## 5. 契约与范围验收

- [x] 5.1 运行完整 foundation 契约测试，验证公共导入、错误层次、结果不可变性、`execute` 的不支持行为、模块边界和无磁盘副作用
- [x] 5.2 在仅安装项目运行时依赖的干净环境中重复安装、导入和测试流程，确认无需外部运行时包
- [x] 5.3 检查交付内容不存在 SQL parser、catalog 变更、存储读写、DDL/DML、查询处理、B-tree、事务处理、CLI 交互、临时内存数据库或模拟执行路径

## 6. Verify 问题修复

- [x] 6.1 先为 `QueryResult` 的非字符串列名和行宽不匹配场景添加契约测试，并确认测试在修复前失败
- [x] 6.2 实现 `QueryResult` 列名与行宽校验，使非法结构抛出 `InputError`，并运行对应测试
- [x] 6.3 先为 `Database._map_internal_errors(category)` 添加契约测试，覆盖公共错误原样传播、非公共异常转换为指定类别及 `__cause__` 保留，并确认测试在修复前失败
- [x] 6.4 使用标准库实现私有错误上下文边界并同步架构说明，不连接 SQL dispatch 或任何内部数据库模块，然后运行对应测试
- [x] 6.5 将模块职责测试强化为逐模块期望映射，同时验证模块 docstring 与架构文档中的具体职责
- [x] 6.6 运行全部 foundation 与回归测试、干净 wheel 安装测试、Python 编译、范围审计和 OpenSpec 校验
