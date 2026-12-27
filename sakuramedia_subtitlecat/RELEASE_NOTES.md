# Release Notes / 发布说明

## 0.3.4 — Bilingual UI and documentation update

### 中文
- 新增简体中文（zh-CN）和英文（en）语言包。
- 插件名称、简介、配置项标题及任务帮助支持按宿主语言显示。
- 将任务进度文本接入 SakuraMedia 插件国际化接口。
- 补充中英文 README、发布说明和许可证说明。
- 保留原插件 ID、任务 key、配置结构、抓取状态数据库及原始许可证文本。

### English
- Added Simplified Chinese (zh-CN) and English (en) locale catalogs.
- Localized the plugin name, description, settings titles, and task help.
- Routed task progress messages through SakuraMedia's plugin i18n API.
- Added bilingual README, release notes, and a license guide.
- Preserved the plugin ID, task keys, settings structure, fetch-state database, and original license text.

### Compatibility / 兼容性
No database migration is performed by this documentation and localization update. Existing plugin settings and data/fetch_state.sqlite3 are retained.
