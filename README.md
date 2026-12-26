# B 站弹幕采集与规则 Agent

个人课程项目：输入 B 站视频链接或 BV 号，自动完成视频信息获取、弹幕采集、去重入库、采集决策记录、Excel 导出和基础可视化。

当前范围聚焦**公开接口爬虫、规则 Agent、SQLite 存储、采集对照实验、数据质量统计与词云/时间分布可视化**，不包含在线情感模型和情绪曲线服务。

## 快速开始

建议 Python 3.10+，当前开发环境为 Windows + Python 3.13。

```powershell
pip install -r requirements.txt
python -m src.storage.init_db
```

运行 Agent：

```powershell
# 交互模式
python -m src.agent.local_agent

# 单次采集
python -m src.agent.local_agent "https://www.bilibili.com/video/BVxxxx"

# 强制刷新缓存
python -m src.agent.local_agent BVxxxx --refresh

# 允许本机 .env 中的 SESSDATA 做历史日期补采
python -m src.agent.local_agent BVxxxx --allow-history

# 采集后生成/不生成图表
python -m src.agent.local_agent BVxxxx --visualize
python -m src.agent.local_agent BVxxxx --no-visualize
```

导出数据和生成图表：

```powershell
python -m src.storage.export_data
python -m src.analysis.visualization --all
```

运行采集策略基准和离线测试：

```powershell
python -m src.evaluation.collection_benchmark
python -m unittest discover -s tests -v
```

## Agent 工作流

```text
BV/URL 解析
  → 本地缓存判断
  → 视频元数据与 cid 获取
  → 弹幕池 XML 探测
  → 采集模式判断（无弹幕 / 池即可 / 分段补充）
  → 分段请求、重试与低增益停止
  → 可选本机登录态历史补采
  → dmid 去重与 SQLite 入库
  → 决策日志、采集日志写入
  → 可选词云和时间分布图
```

Agent 是确定性的规则编排器，不是自由调用工具的 LLM。每次关键判断会写入 `agent_decisions`，接口执行事件写入 `crawl_logs`。

## 数据存储

数据库：`data/raw/danmaku_system.db`。

核心表：

- `videos`：BV、cid、标题、UP 主、时长、页面弹幕数和采集时间；
- `raw_danmaku`：弹幕正文、视频时间、发送时间、首次入库来源；
- `segments`：分段接口采集状态；
- `agent_decisions`：Agent 输入、候选动作、最终动作和原因；
- `crawl_logs`：请求、解析、重试、停止和可视化事件；
- `danmaku_issues`、`danmaku_labels`、`analysis_results`：为后续扩展保留。

`raw_danmaku` 通过 `UNIQUE(bvid, dmid)` 去重。`source` 表示该弹幕**第一次入库**的通道（`pool` / `segment` / `history`），重复接口返回不会更新该字段。

## 主要目录

```text
config/             采集、缓存、历史补采和可视化阈值
data/raw/           SQLite 数据库
data/exports/       Excel 导出
docs/               数据结构、复现步骤和代码审查记录
experiments/        采集基准实验结果
reports/figures/    词云和时间分布图
src/collector/      B 站接口、压缩处理、XML/Protobuf 解析
src/agent/          规则决策与采集编排
src/storage/        建表、读写和 Excel 导出
src/analysis/       分词、词云和时间分布可视化
src/evaluation/     采集策略对照基准
tests/              离线单元测试
```

## 登录态与合规边界

- 默认只访问无需登录的公开视频信息、弹幕池和分段接口。
- 历史日期接口需要登录时，仅支持用户在本机 `.env` 自行配置 `BILIBILI_SESSDATA`。
- 不实现多用户登录、公网 Cookie 收集或凭证中转。
- 凭证不得写入代码、数据库、日志、截图、导出文件或对话。
- 控制请求频率，仅采集课程研究所需的公开弹幕文本和时间字段，不保存发送者 UID、昵称等身份信息。

更多复现细节见 `docs/replication.md`。
