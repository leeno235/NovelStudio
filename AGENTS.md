# NovelStudio 项目指南

## 工作约定

- 修改前端代码后，运行前端测试和构建。修改后端代码后，运行后端测试。
- 在 `apps/web/` 目录使用 npm 安装前端依赖。
- 新增生产依赖前，先确认用户已同意。

## 仓库规范

- 创建拉取请求（PR）前，运行前端静态检查。
- 公共接口或工具的行为有变化时，同步更新 `docs/` 下的相关文档。

## 项目结构与数据保护

- React 前端位于 `apps/web/src/`，FastAPI 后端位于 `backend/app/`，作品资料保存在本地 SQLite 数据库中。
- AI 提取的设定须经作者确认后才能写入正式资料库。
- 写入和恢复测试只使用隔离的测试库。不要提交真实作品、数据库、备份或密钥。

## 常用命令

在仓库根目录打开 PowerShell，按需运行以下命令。

| 操作 | 命令 |
| --- | --- |
| 启动应用 | `.\start-mvp.cmd` |
| 前端测试 | `node --test "apps/web/tests/*.test.mjs"` |
| 前端静态检查 | `npm.cmd --prefix apps/web run lint` |
| 前端构建 | `npm.cmd --prefix apps/web run build` |
| 后端测试 | `.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests` |

## 需求与验收

- 新功能或涉及权限、持久化、跨模块行为的变更，优先复用现有任务与规格。用 OpenSpec 时，按 `openspec/config.yaml` 组织本轮规则、示例与验收证据。小修复可直接记录复现与预期。
- 按 [测试与验收流程及职责分工](docs/测试与验收流程及职责分工.md) 选择检查范围。关键行为先明确应发生和禁止发生的结果，再实现并验证。区分自查、独立复核和作者签收。
