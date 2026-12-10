# 期市链条 · 商品温度看板

期货产业链热度看板：62 个品种的日线 / 60 分钟 / 30 分钟技术状态、家族强弱、原油产业链对照。
数据源为新浪财经期货接口，页面是纯静态 HTML + ECharts，由 GitHub Actions 定时重建并部署到 GitHub Pages。

- 站点：https://Tttst00001.github.io/futures-dashboard/
- 构建状态明细：https://Tttst00001.github.io/futures-dashboard/build-info.json

## 目录

```
scripts/                取数与生成脚本（market_dashboard.py 为入口）
web/dashboard_template.html  页面模板（数据以 __DATA_JSON__ 占位注入）
web/vendor/echarts.min.js    图表库
seed/data-market.tar.gz      行情缓存种子（缓存未命中时用于冷启动）
```

## 更新节奏

时间均为北京时间，周一至周五：

| 周期 | 触发时间 | 更新内容 |
| --- | --- | --- |
| 30 / 60 分钟 | 10:05 / 11:20 / 14:20 / 15:05 / 22:05 / 23:05 | 分钟线（日线当日已入库则跳过） |
| 日线 | 17:05 | 收盘后日线 |

定时由 `.github/workflows/ticker.yml` 的**自续调度链**执行：GitHub 的 `schedule` 事件在本仓库实测 0 次生效（高负载会被丢弃），所以改成 job 睡到目标时刻后用仓库自带 `GITHUB_TOKEN` 调 `workflow_dispatch` 触发构建，再把下一棒 dispatch 给自己（单 job 最多睡 5 小时，跨夜靠交棒续上）。`pages.yml` 里的 cron 只作兜底，不作为主要依赖。

是否重新抓取由缓存 TTL 决定：日线一天一次（16:00 之后才允许刷新当日 bar），分钟线 30 分钟 TTL；主力合约识别 6 小时一次。

## 本地运行

```bash
pip install numpy "MyTT==2.9.3"
python scripts/market_dashboard.py --workers 8          # 增量更新
python scripts/market_dashboard.py --workers 8 --force  # 忽略缓存全量重抓
python scripts/market_dashboard.py --serve --port 8080  # 生成后本地起服务
```

产物为 `web/index.html` 与 `data/market/snapshot.json`；工作流把 `web/index.html` 与 `web/vendor/` 打包成 Pages 产物，并额外输出 `build-info.json` 便于线上核对抓取时间与异常条数。

## 说明

- 新浪分钟线的 `v`（成交量）字段不代表真实区间成交量，量能判断一律用日线。
- 新浪 60/30 分钟线按**区间结束时刻**打戳，正在走的那根一开盘就带着"未来"时间（10:05 抓到的最后一根标的是 11:15）。快照只保留已收完的 K：头部「60 分钟」显示的是**上一根已收完**的最后时间，盘中不会出现晚于当前时刻的时间；未收完那根也不进 KDJ/RSI、图表和涨跌幅。
- 分钟线夜盘（22:00 / 23:00）记在当晚日历日，与日线交易日口径不同。
- 页面内嵌快照，正常浏览不请求行情；只有点「重试」时才由浏览器直连新浪补抓单项。
- 抓取失败会自动补抓：`update_market` 对失败/过期的 symbol+周期再单独重试两轮，主力合约识别失败也再跑一次，仍失败的才写进 `status.errors`。
- 页面顶部「更新」按钮只比对 `build-info.json`；数据异常条里的「重试」针对单个失败项：浏览器直连新浪拉该合约该周期，用与 `market_indicators.py` 相同的 KDJ(21,21,21)/RSI(10)/周线合成口径复算信号块（点阵、价差、交叉、弹层 K 线），只改本页显示并存在 localStorage，写不回服务器缓存；日线失败不提供按钮，等 17:05 全量构建。
- 弹层三张 K 线（30 分钟 / 1 小时 / 日线）只有蜡烛与成交量两张子图，不展示 KDJ、RSI 数值与曲线。
- 弹层 K 线背景按 KDJ 的 K 与 D 关系着色：K>D 浅红，K≤D 浅绿。
- 弹层的 1 小时与日线图在最近一次信号转换（K/D 翻转）那根 bar 上标注：该 bar 收盘价画蓝色横线，并在该 bar 上方标一个蓝色圆点。
- KDJ(21,21,21) 的预热口径与文华/博易一致：**从挂牌首根起递推**，数据不足 21 根时窗口取已有全部（第 1 根自己跟自己比），**K/D 初值取 50**。不能先攒满 21 根再算——那样新合约少算上市头 20 根，D 偏高，临界金叉会被推迟（i2705 曾因此把 12-07 的转多推到 12-09）。
- 周线由主力合约的**全量**日线合成（挂牌首日到最新，不截断）。初值固定 50 且不能用首根 RSV 当种子：2701 合约只有 45 根周K，K/D 要十几根才收敛，截断日线或用首根 RSV 当种子都会让周线方向随样本抖动（i2701 / sf2701 / sm2701 都曾因此判反）。明细抽屉的「周线样本」一行会写明周K 根数与来源日线根数。
