# 复现步骤

## 1. 环境准备

建议 Python 3.10 或以上版本。

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 2. 初始化数据库

```powershell
python -m src.storage.init_db
```

执行后会生成：`data/raw/danmaku_system.db`。

## 3. 验证配置读取

```powershell
python -m src.utils.config
```

若输出“配置加载成功”，说明 YAML 配置可正常读取。

## 4. 采集单个视频弹幕池

```powershell
python -m src.collector.fetch_video "https://www.bilibili.com/video/BVxxxx"
```

也可以直接传入 BV 号：

```powershell
python -m src.collector.fetch_video BVxxxx
```

当前采集链路：

1. 从 URL 或文本中提取 BV 号；
2. 请求公开视频信息并获取 `cid`；
3. 请求弹幕池 XML；
4. 解析弹幕时间、发送时间和 `dmid`；
5. 写入 `videos`、`raw_danmaku` 和 `crawl_logs` 表；
6. 基于 `(bvid, dmid)` 去重。

说明：该命令实现弹幕池 XML 采集。

## 5. 采集分段弹幕

网页端分段接口约 6 分钟一包，返回 Protobuf 数据。可先测试一个分段：

```powershell
python -m src.collector.fetch_segments BV1n21Ez9EQs --max-segments 1
```

确认无误后采集全部分段：

```powershell
python -m src.collector.fetch_segments BV1n21Ez9EQs --interval 1.2
```

分段记录会写入 `segments` 表，弹幕仍写入 `raw_danmaku`，并通过 `(bvid, dmid)` 与弹幕池数据去重。

## 6. 可选：按日期采集历史弹幕

历史日期索引和 `history/seg.so` 接口需要登录态。本项目只支持在本机通过 `.env` 使用你自己的凭证，不支持多用户登录或公网凭证收集。

先复制配置模板：

```powershell
Copy-Item .env.example .env
```

然后在 `.env` 中填写：

```env
BILIBILI_SESSDATA=你自己的SESSDATA
```

不要把真实凭证发到聊天、截图、日志或数据库中。`.env` 已加入 `.gitignore`。

查看某个月有历史弹幕的日期：

```powershell
python -m src.collector.fetch_history BV1n21Ez9EQs --month 2025-01 --list-only
```

采集指定日期：

```powershell
python -m src.collector.fetch_history BV1n21Ez9EQs --date 2025-01-08
```

采集某个月前 5 个有记录的日期：

```powershell
python -m src.collector.fetch_history BV1n21Ez9EQs --month 2025-01 --fetch-all --max-dates 5
```

历史弹幕写入 `raw_danmaku`，`source` 为 `history`，仍按 `(bvid, dmid)` 去重。

## 7. 运行本地采集 Agent

交互模式：

```powershell
python -m src.agent.local_agent
```

单次分析：

```powershell
python -m src.agent.local_agent "视频链接或BV号"
```

忽略缓存有效期并重新探测弹幕池：

```powershell
python -m src.agent.local_agent BVxxxx --refresh
```

显式允许本机登录态历史补采（默认关闭）：

```powershell
python -m src.agent.local_agent BVxxxx --allow-history
```

Agent 会依次执行缓存判断、弹幕池探测、采集模式选择、分段低增益停止、历史补采决策和可选可视化，并将关键决策写入 `agent_decisions` 表。

默认在弹幕数达到 `config/collection.yaml` 的 `visualization.min_danmaku` 阈值后生成词云和时间分布图。也可以显式控制：

```powershell
# 即使弹幕较少或使用缓存，也尝试生成图表
python -m src.agent.local_agent BVxxxx --visualize

# 本次关闭图表生成
python -m src.agent.local_agent BVxxxx --no-visualize
```

采集策略对照基准（只做内存统计，不写入弹幕主表）：

```powershell
python -m src.evaluation.collection_benchmark
```

结果输出到 `experiments/collection/`，包含 CSV、JSON 和 Markdown 明细表。

## 8. 导出弹幕与生成图表

将弹幕明细、视频汇总、来源统计、Agent 决策和采集日志导出为 Excel：

```powershell
python -m src.storage.export_data
```

只导出单个视频：

```powershell
python -m src.storage.export_data --bvid BV1n21Ez9EQs
```

导出文件位于 `data/exports/`。

对已有弹幕单独生成词云和播放时间分布直方图：

```powershell
python -m src.analysis.visualization --all
```

```powershell
python -m src.analysis.visualization --bvid BV1n21Ez9EQs
```

图片输出到 `reports/figures/`。词云只展示分词后的高频词；时间分布图使用非空 `video_time`，并在图注中说明空时间和越界记录数量。

离线测试不访问网络、不读取 Cookie：

```powershell
python -m unittest discover -s tests -v
```

## 9. 可选：情感分类数据准备（当前采集报告不依赖）

> 当前课程报告范围以采集、Agent 决策、存储、数据质量和简单可视化为主；以下情感分类数据准备仅作为早期可选实验保留。

本项目使用 MLF-TextComplexity 仓库中的 Bili 三分类评论语料作为本地 Baseline 数据。该数据是 B 站评论，不是带时间轴的弹幕，报告中需保留这一领域差异说明。

下载并校验原始文件：

```powershell
python -m src.data_prep.download_mlf_bili
```

清洗、映射标签并生成训练文件：

```powershell
python -m src.data_prep.prepare_bili
```

输出目录：`data/processed/sentiment/`。

标签映射：

| 原始标签 | 统一标签 |
|---:|---|
| 0 | `negative` |
| 1 | `neutral` |
| 2 | `positive` |

处理后划分为 train 4117 条、validation 458 条、test 1144 条；脚本会检查空文本、非法标签、划分内重复和跨划分泄漏。原始数据仅用于本地学术研究，不重新分发。

## 10. 当前采集报告建议顺序

1. 公开接口采集与压缩/Protobuf 解析；
2. 弹幕池、分段和历史补采的覆盖率/重叠对照；
3. 规则 Agent 的缓存、模式选择、低增益停止和历史补采决策；
4. SQLite 表结构、去重主键、来源口径和采集日志；
5. 数据质量统计：总量、空时间、越界时间、重复弹幕和来源分布；
6. Excel 导出、词云和弹幕时间分布可视化。

## 11. 可选依赖

如果本地机器资源允许，再取消 `requirements.txt` 中 PyTorch、Transformers、PEFT 等注释；资源不足时，先保留 TF-IDF + LR 基线和 LLM 零样本对照。
