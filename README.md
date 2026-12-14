# ⚡ AI选股器 · A-Share Quantitative Screening & Validation Workbench

面向 A 股短波段交易者的轻量级量化选股、次日开盘核验、结构止损与多端推送工作台。  
单机 2 核 2G 服务器即可流畅运行全市场 5,000+ 只 A 股日线计算（DuckDB + FastAPI + Vue 3 + ECharts）。

> **免责声明**：本项目仅用于量化技术形态研究、数据可视化与交易复盘学习，不构成任何投资建议。股市有风险，入市需谨慎。

---

## 核心特性

### 1. 实证驱动的选股漏斗（DuckDB 内存可控）
- **三态大盘市况**：基于全市场站上 MA20 占比自动切换 `进攻 (OFFENSE)` / `震荡 (NEUTRAL)` / `防守 (DEFENSE)`。
- **双核心形态策略**（基于 200+ 交易日盲测消融验证）：
  - **底背离（`DIV_BOTTOM`）**：捕捉超跌后的 MACD/RSI 底背离温和收阳，对大周期 `EMA20/60` 多头回踩底背离额外加权；
  - **强股缩量 N 字回踩（`N_PULLBACK`）**：结合反向分段前高贴合度评分、跌破前高惩罚、个股 `EMA12/50 != BEAR` 空头过滤及市场恐慌日熔断；
  - 默认暂停高追高亏损的 `BREAKOUT` 突破追涨策略。
- **结构止损与 1R 仓位护栏**：
  - 所有候选标的自动计算结构止损位 `struct_stop` 并夹逼至 `[2.5%, 6.5%]` 合理风险带，K 线主图直接绘制红色虚线止损位，支持一键复制；
  - 内置 1R 风险预算仓位计算器与交易笔记。

### 2. 个股牛熊状态机 & 动态 RSI 止盈提示
- K 线顶部实时展示个股 `EMA20/60` 多头态 / 震荡态 / 空头态与 `RSI14`：
  - **多头态**：动态放宽超买止盈门槛至 `RSI14 ≥ 82`（防止主升浪过早下车）；
  - **震荡 / 空头态**：维持 `RSI14 ≥ 75` 逢高兑现。

### 3. 次日开盘验证 & 历史信号追踪闭环
- **09:26 早盘自动验盘**：集合竞价结束后通过极速批量行情校验昨日候选股开盘价，自动标注开盘形态（`💧 微幅低开` / `➖ 平开` / `📈 微幅高开` / `⬇️ 深低开` / `🚀 中高开`）与交易判定（`🟢 符合买点 [-1.8%, +1.5%]`、`🟡 谨慎观察`、`🔴 高开/破位放弃`）。
- **按日折叠成绩单**：以 T+1 真实开盘价为基准成本自动回填 `T+1 / T+3 / T+5` 收益、自侦测以来累计涨幅与 5 日触及止损状态，支持按日手风琴折叠与策略/判定筛选。

### 4. 全自动定时调度 & 多端推送
- 工作日自动运行：`09:26` 开盘核验 → `14:30` 停盘前 30 分钟尾盘预演 → `15:35 / 15:45 / 16:10` 盘后正式入库与复盘。
- 支持 **Bark（iOS 原生强推送）** 与 **WxPusher（微信扫码订阅，安卓/苹果免装 App 全机型必达）** 双路并发推送，内置「🔔 微信订阅」动态二维码弹窗。

### 5. 桌面端 + 手机端双端自适应
- 桌面端左右分栏键盘快捷切股（`↑/↓` 切股、`F` 收藏）；
- 手机端自动切换为底部常驻导航栏 + 卡片流 + 全屏个股详情页。

---

## 技术栈

- **后端**：Python 3.10+ · FastAPI · DuckDB · APScheduler · AKShare · Pandas / NumPy
- **前端**：Vue 3 · Vite · ECharts · Axios

---

## 快速启动

### 1. 克隆并安装后端依赖

```bash
git clone git@github.com:96980754/ai-stock-screener.git
cd ai-stock-screener

python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 2. 配置环境变量（可选）

```bash
cp .env.example .env
# 按需填入 ASHARE_BARK_URL / ASHARE_WXPUSHER_APP_TOKEN 等推送参数
```

### 3. 构建前端

```bash
cd frontend
npm install
npm run build
cd ..
```

### 4. 初始化数据库并启动服务

```bash
# 首次运行可自动初始化演示数据，或通过 CLI 拉取真实全市场历史数据：
python -m app.cli init-db
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

打开浏览器访问 `http://127.0.0.1:8000/` 即可使用。

---

## 运行测试

```bash
pytest -v
```

---

## 目录结构

```text
├── app/
│   ├── api/routes.py          # FastAPI 业务接口（选股、K线、追踪、推送信息）
│   ├── engine/
│   │   ├── indicators.py      # 均线/MACD/RSI 及个股牛熊状态机
│   │   ├── funnel.py          # 选股漏斗、打分、结构止损与恐慌日熔断
│   │   ├── tracking.py        # T+1 开盘形态核验与历史收益回填
│   │   └── backtest.py        # 样本内外切分回测引擎
│   ├── etl/
│   │   ├── pipeline.py        # 盘后三阶段 ETL 管线
│   │   └── alerts.py          # Bark + WxPusher 双路推送与动态二维码
│   ├── scheduler.py           # 工作日全自动定时任务（09:26/14:30/15:35/16:10）
│   ├── config.py              # Pydantic 环境变量配置
│   └── db.py                  # 单进程线程安全 DuckDB 连接管理器
├── frontend/                  # Vue 3 + Vite + ECharts 响应式前后端分离界面
├── sql/schema.sql             # DuckDB 表结构定义
├── tests/                     # Pytest 单元测试
└── pyproject.toml
```

## License

[MIT](./LICENSE)
