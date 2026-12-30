-- DuckDB Schema for A-Share Post-Market Screening & Review Workbench

CREATE TABLE IF NOT EXISTS stock_basic (
    symbol          VARCHAR PRIMARY KEY,   -- e.g. '000001.SZ', '600519.SH'
    name            VARCHAR NOT NULL,
    market          VARCHAR NOT NULL,      -- 'SH' | 'SZ' | 'BJ'
    board           VARCHAR NOT NULL,      -- 'MAIN' | 'CHINEXT' | 'STAR' | 'BSE'
    sector_code     VARCHAR,
    sector_name     VARCHAR,
    list_date       DATE,
    is_st           BOOLEAN DEFAULT FALSE,
    is_delisting    BOOLEAN DEFAULT FALSE,
    float_mkt_cap   DOUBLE,
    risk_flags      JSON,                  -- e.g. ["NEAR_UNLOCK", "REGULATORY_WATCH"]
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS daily_bars (
    symbol          VARCHAR NOT NULL,
    trade_date      DATE NOT NULL,
    open            DOUBLE NOT NULL,
    high            DOUBLE NOT NULL,
    low             DOUBLE NOT NULL,
    close           DOUBLE NOT NULL,
    prev_close      DOUBLE,                -- Snapshot prev_close for Stage B ex-dividend check
    volume          DOUBLE NOT NULL,       -- Volume in shares
    amount          DOUBLE NOT NULL,       -- Turnover amount in RMB
    pct_chg         DOUBLE,
    turnover_rate   DOUBLE,
    is_suspended    BOOLEAN DEFAULT FALSE,
    limit_status    VARCHAR DEFAULT 'NONE',-- 'NONE' | 'LIMIT_UP' | 'LIMIT_DOWN' | 'ONE_WORD_UP' | 'ONE_WORD_DOWN'
    PRIMARY KEY (symbol, trade_date)
);

CREATE TABLE IF NOT EXISTS daily_indicators (
    symbol          VARCHAR NOT NULL,
    trade_date      DATE NOT NULL,
    ma5             DOUBLE,
    ma10            DOUBLE,
    ma20            DOUBLE,
    ma60            DOUBLE,
    ma20_slope      DOUBLE,
    avg_amount_5d   DOUBLE,
    vol_ratio       DOUBLE,
    boll_mid        DOUBLE,
    boll_upper      DOUBLE,
    boll_lower      DOUBLE,
    boll_width      DOUBLE,
    macd_dif        DOUBLE,
    macd_dea        DOUBLE,
    macd_hist       DOUBLE,
    rsi6            DOUBLE,
    rsi12           DOUBLE,
    PRIMARY KEY (symbol, trade_date)
);

CREATE TABLE IF NOT EXISTS market_sentiment (
    trade_date          DATE PRIMARY KEY,
    total_amount        DOUBLE NOT NULL,
    amount_delta        DOUBLE,
    amount_delta_pct    DOUBLE,
    up_count            INTEGER,
    down_count          INTEGER,
    flat_count          INTEGER,
    limit_up_count      INTEGER,
    limit_down_count    INTEGER,
    broken_board_count  INTEGER,
    broken_board_rate   DOUBLE,
    max_continuous_up   INTEGER,
    prev_limit_up_prem  DOUBLE,
    promote_2_to_3_rate DOUBLE,
    top_sectors         JSON,              -- [{"sector_code","sector_name","pct_chg","net_inflow","leader_symbol","leader_name"}]
    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS stock_capital_flow (
    symbol              VARCHAR NOT NULL,
    trade_date          DATE NOT NULL,
    main_net_inflow     DOUBLE,
    main_inflow_ratio   DOUBLE,
    is_lhb              BOOLEAN DEFAULT FALSE,
    lhb_inst_net_buy    DOUBLE,
    lhb_tags            JSON,
    PRIMARY KEY (symbol, trade_date)
);

CREATE TABLE IF NOT EXISTS strategy_signals (
    trade_date      DATE NOT NULL,
    symbol          VARCHAR NOT NULL,
    strategy_tag    VARCHAR NOT NULL,      -- 'BREAKOUT' | 'PULLBACK_MA20' | 'BOLL_SQUEEZE' | 'DIV_BOTTOM' | 'LEADER_BYPASS'
    base_score      DOUBLE NOT NULL,
    trigger_reason  VARCHAR NOT NULL,
    meta            JSON,
    PRIMARY KEY (trade_date, symbol, strategy_tag)
);

CREATE TABLE IF NOT EXISTS daily_picks (
    trade_date      DATE NOT NULL,
    symbol          VARCHAR NOT NULL,
    funnel_stage    INTEGER NOT NULL,
    is_bypass_trend BOOLEAN DEFAULT FALSE,
    is_tradable     BOOLEAN DEFAULT TRUE,
    tags            JSON NOT NULL,
    reasons         JSON NOT NULL,
    base_score      DOUBLE NOT NULL,
    bonus_score     DOUBLE NOT NULL,
    total_score     DOUBLE NOT NULL,
    close_at_signal     DOUBLE NOT NULL,
    struct_stop         DOUBLE,
    take_profit         DOUBLE,
    next_trade_date     DATE,
    next_open           DOUBLE,
    next_open_pct       DOUBLE,
    open_verdict        VARCHAR,
    open_verdict_reason VARCHAR,
    open_stop_dist_pct  DOUBLE,
    ret_1d              DOUBLE,
    ret_3d              DOUBLE,
    ret_5d              DOUBLE,
    max_up_5d           DOUBLE,
    hit_stop_5d         BOOLEAN,
    exit_status         VARCHAR,
    exit_date           DATE,
    exit_ret            DOUBLE,
    be_armed            BOOLEAN DEFAULT FALSE,
    effective_stop      DOUBLE,
    live_price          DOUBLE,
    live_pct            DOUBLE,
    live_updated_at     TIMESTAMP,
    PRIMARY KEY (trade_date, symbol)
);

CREATE TABLE IF NOT EXISTS favorites (
    symbol          VARCHAR PRIMARY KEY,
    note            VARCHAR,
    source_tag      VARCHAR,
    added_date      DATE,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE SEQUENCE IF NOT EXISTS seq_journal_id START 1;

CREATE TABLE IF NOT EXISTS trade_journal (
    id                  BIGINT PRIMARY KEY DEFAULT nextval('seq_journal_id'),
    symbol              VARCHAR NOT NULL,
    plan_date           DATE NOT NULL,
    plan_type           VARCHAR NOT NULL,  -- 'BUY_PLAN' | 'WATCH' | 'REVIEW'
    entry_price         DOUBLE,
    stop_loss_price     DOUBLE,
    target_price        DOUBLE,
    risk_reward_ratio   DOUBLE,
    thesis              VARCHAR,
    review_note         VARCHAR,
    status              VARCHAR DEFAULT 'PLANNED', -- 'PLANNED' | 'EXECUTED' | 'CANCELLED' | 'CLOSED'
    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS etl_job_runs (
    trade_date      DATE NOT NULL,
    stage           VARCHAR NOT NULL,      -- 'CALENDAR_GATE' | 'STAGE_A' | 'STAGE_B' | 'STAGE_C' | 'FUNNEL'
    status          VARCHAR NOT NULL,      -- 'PENDING' | 'RUNNING' | 'SUCCESS' | 'FAILED' | 'SKIPPED'
    attempt_count   INTEGER DEFAULT 0,
    affected_rows   INTEGER DEFAULT 0,
    duration_ms     INTEGER,
    error_message   VARCHAR,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, stage)
);

CREATE TABLE IF NOT EXISTS stock_fundamentals (
    symbol          VARCHAR PRIMARY KEY,
    holders         BIGINT,
    holder_chg_pct  DOUBLE,
    gdhs_ann_date   DATE,
    roe             DOUBLE,
    roe_ann         DOUBLE,
    bps             DOUBLE,
    profit_yoy      DOUBLE,
    gross_margin    DOUBLE,
    industry        VARCHAR,
    yjbb_report_date DATE,
    yjbb_ann_date   DATE,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
