# SakuraMedia 多源字幕聚合 / Multi-Source Subtitles

版本 / Version: **0.3.4**  
插件 ID / Plugin ID: **sakuramedia_subtitlecat**  
Host API: **20**

## 中文说明

本插件为 SakuraMedia 提供多源字幕搜索与自动导入能力。支持迅雷、SubtitleCat、AVSubtitles 三个来源，可独立启用并行检索；单个来源失败不会阻断其他来源。

### 功能
- 多来源并行搜索，按影片番号匹配候选字幕。
- 简体中文强制保留，可选繁体中文、英语、日语、韩语及未知语言。
- 校验字幕内容格式，过滤网页错误页和无效内容。
- 按内容 SHA-256 去重，并限制每来源结果数和每部影片导入数量。
- 使用 SakuraMedia 原生字幕导入接口完成登记和落盘。
- 手动单片抓取，以及每天 03:00 扫描已订阅影片的定时任务。
- 只有至少一份字幕成功导入或识别为重复时，才写入本轮抓取完成状态。

### 配置
- **请求超时 / 重试次数**：控制外部字幕源请求。
- **定时补抓影片月龄上限**：用于订阅影片任务的老片跳过策略。
- **字幕源**：分别启用或停用迅雷、SubtitleCat、AVSubtitles。
- **字幕语言筛选**：简体中文始终开启；其他语言按需开启。
- **每个来源最多下载结果数 / 每部影片最多导入字幕数**：控制单次任务的处理规模。

### 任务
- **sakuramedia_subtitlecat_fetch / fetch-subtitlecat**：手动搜索并导入指定影片字幕，参数为 movie_number。
- **sakuramedia_subtitlecat_fetch_subscribed / fetch-subscribed-subtitlecat**：按默认 cron 0 3 * * * 搜索已订阅影片。

### 数据与升级
抓取状态保存在插件数据目录的 fetch_state.sqlite3。升级时请保留插件 data/ 目录；不要删除或重建该 SQLite 文件。插件 ID、任务 key 和既有配置字段保持兼容。

### 故障排查
检查各字幕源是否启用、影片番号是否正确，以及任务日志中的来源错误。某个来源不可用时，其他来源仍会继续工作。

## English

This plugin adds multi-source subtitle search and automatic import to SakuraMedia. It supports Xunlei, SubtitleCat, and AVSubtitles. Sources can be enabled independently and searched in parallel; a failure from one provider does not stop the others.

### Features
- Parallel provider searches with movie-number matching.
- Simplified Chinese is always retained; Traditional Chinese, English, Japanese, Korean, and unknown-language subtitles are optional.
- Subtitle content validation rejects HTML error pages and invalid subtitle payloads.
- SHA-256 content deduplication and configurable per-provider/per-movie result limits.
- Imports subtitles through SakuraMedia's native subtitle import API.
- Manual single-movie fetch and a scheduled task for subscribed movies (default: 03:00 daily).
- Fetch completion state is recorded only after at least one subtitle is imported or detected as a duplicate.

### Configuration
- **Request timeout / retries** control outbound provider requests.
- **Maximum release age** controls the scheduled task's old-release skip policy.
- **Subtitle sources** independently enable Xunlei, SubtitleCat, and AVSubtitles.
- **Language filter** always keeps Simplified Chinese; other languages are opt-in.
- **Result limits** cap provider results and imports per movie.

### Tasks
- **sakuramedia_subtitlecat_fetch / fetch-subtitlecat**: manually search and import subtitles for movie_number.
- **sakuramedia_subtitlecat_fetch_subscribed / fetch-subscribed-subtitlecat**: search subscribed movies using the default cron 0 3 * * *.

### Data and upgrades
Fetch state is stored in data/fetch_state.sqlite3 under the plugin data directory. Preserve the plugin data/ directory and SQLite file during upgrades. The plugin ID, task keys, and existing configuration fields are retained for compatibility.

### Troubleshooting
Check that providers are enabled, verify the movie number, and inspect task logs for provider errors. Other providers continue even if one provider is unavailable.
