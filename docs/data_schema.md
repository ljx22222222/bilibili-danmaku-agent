# 数据库表结构说明

数据库文件：`data/raw/danmaku_system.db`

## 1. videos：视频元数据

| 字段 | 类型 | 说明 |
|---|---|---|
| bvid | TEXT, PK | 视频 BV 号 |
| title | TEXT | 视频标题 |
| up_name | TEXT | UP 主公开昵称，仅作演示标识 |
| duration | INTEGER | 视频时长（秒） |
| tname | TEXT | 分区/类型 |
| pubdate | INTEGER | 发布时间戳 |
| danmaku_count | INTEGER | 页面展示弹幕数 |
| first_fetched_at | DATETIME | 首次采集时间 |
| last_checked_at | DATETIME | 最近检查缓存时间 |

## 2. raw_danmaku：原始弹幕

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER, PK | 自增主键 |
| bvid | TEXT | 所属视频 |
| dmid | TEXT | 弹幕 ID，缺失时使用内容哈希辅助去重 |
| content | TEXT | 弹幕原文 |
| send_time | INTEGER | 弹幕发送时间戳 |
| video_time | REAL | 视频内时间点（秒），用于曲线聚合 |
| source | TEXT | pool / segment |
| fetched_at | DATETIME | 入库时间 |

唯一约束：`(bvid, dmid)`。

## 3. segments：分段采集记录

| 字段 | 类型 | 说明 |
|---|---|---|
| bvid | TEXT | 视频 BV 号 |
| segment_index | INTEGER | 分段序号 |
| status | TEXT | success / failed / skipped |
| danmaku_count | INTEGER | 该分段弹幕数 |
| fetched_at | DATETIME | 采集时间 |

主键：`(bvid, segment_index)`。

## 4. agent_decisions：Agent 决策日志

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER, PK | 自增主键 |
| bvid | TEXT | 视频 BV 号 |
| decision_type | TEXT | mode / schedule / subtitle / stop / error |
| input_state | JSON | 决策时输入快照 |
| candidates | JSON | 候选动作 |
| chosen_action | TEXT | 最终选择动作 |
| reason | TEXT | 规则依据 |
| created_at | DATETIME | 决策时间 |

## 5. analysis_results：分析结果

| 字段 | 类型 | 说明 |
|---|---|---|
| bvid | TEXT | 视频 BV 号 |
| model_version | TEXT | 模型版本 |
| window_size | INTEGER | 曲线窗口（秒） |
| curve_json | JSON | 时间片情绪曲线 |
| events_json | JSON | 峰、谷、反转等事件 |
| created_at | DATETIME | 生成时间 |

主键：`(bvid, model_version)`。模型更新后不覆盖历史结果。

## 6. crawl_logs：采集日志

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER, PK | 自增主键 |
| bvid | TEXT | 视频 BV 号 |
| event | TEXT | 事件类型 |
| detail | JSON | 详细信息 |
| created_at | DATETIME | 记录时间 |

## 7. danmaku_issues：异常弹幕

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER, PK | 自增主键 |
| bvid | TEXT | 视频 BV 号 |
| dmid | TEXT | 弹幕 ID |
| issue_type | TEXT | empty / bad_time / duplicate / parse_failed |
| detail | JSON | 异常详情 |
| resolved | INTEGER | 是否已处理 |

## 8. danmaku_labels：标注数据

| 字段 | 类型 | 说明 |
|---|---|---|
| id | INTEGER, PK | 自增主键 |
| bvid | TEXT | 来源视频，开源数据集可为空 |
| dmid | TEXT | 弹幕 ID |
| content | TEXT | 弹幕文本 |
| sentiment | TEXT | positive / neutral / negative |
| irony_label | TEXT | irony / normal / unknown |
| source | TEXT | open_dataset / manual_review |
| annotator | TEXT | 复核人，开源数据集可留空 |
| note | TEXT | 备注 |
| created_at | DATETIME | 入库时间 |
