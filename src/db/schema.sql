-- ============================================================================
-- PROJECT SPECIFICATION: Football Odds Movement Tracker & Rule-Based Predictor
-- Supabase (PostgreSQL) Migration Schema — 4 Core Tables
-- ============================================================================

-- 1. Tabel matches (Master Pertandingan & State Perekaman)
CREATE TABLE IF NOT EXISTS public.matches (
    const_id BIGINT PRIMARY KEY,
    prematch_game_id BIGINT,
    live_game_id BIGINT,
    league_id BIGINT,
    league_name TEXT NOT NULL,
    country_name TEXT,
    home_team TEXT NOT NULL,
    away_team TEXT NOT NULL,
    kickoff_ts TIMESTAMPTZ NOT NULL,
    events_count INTEGER,
    weather_summary JSONB,
    status TEXT NOT NULL DEFAULT 'scheduled'
        CHECK (status IN ('scheduled', 'live', 'awaiting_ft', 'finished', 'cancelled')),
    tracking_state JSONB NOT NULL DEFAULT '{}'::jsonb,
    final_score_home INTEGER,
    final_score_away INTEGER,
    score_source TEXT
        CHECK (score_source IS NULL OR score_source IN ('external_api', '1xbet_fallback')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_matches_status_kickoff
    ON public.matches (status, kickoff_ts);

-- Trigger otomatis untuk memperbarui kolom updated_at pada tabel matches
CREATE OR REPLACE FUNCTION public.set_matches_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_matches_updated_at ON public.matches;
CREATE TRIGGER trg_matches_updated_at
    BEFORE UPDATE ON public.matches
    FOR EACH ROW
    EXECUTE FUNCTION public.set_matches_updated_at();


-- 2. Tabel odds_snapshots (Time-Series Pergerakan Odds — 3 Baris per Snapshot)
CREATE TABLE IF NOT EXISTS public.odds_snapshots (
    id BIGSERIAL PRIMARY KEY,
    const_id BIGINT NOT NULL REFERENCES public.matches(const_id) ON DELETE CASCADE,
    captured_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    checkpoint_tag TEXT NOT NULL,
    phase TEXT NOT NULL CHECK (phase IN ('pre_match', 'live')),
    match_minute INTEGER,
    score_home INTEGER NOT NULL DEFAULT 0,
    score_away INTEGER NOT NULL DEFAULT 0,
    market_source TEXT NOT NULL CHECK (market_source IN ('std_hdp', 'asian_hdp', 'synthetic_0.5')),
    handicap_line NUMERIC(5,2) NOT NULL,
    odds_home NUMERIC(8,4) NOT NULL,
    odds_away NUMERIC(8,4) NOT NULL,
    odds_diff NUMERIC(8,4) NOT NULL,
    margin_pct NUMERIC(6,2) NOT NULL,
    prob_home_novig NUMERIC(6,4) NOT NULL,
    is_main_balanced BOOLEAN NOT NULL DEFAULT FALSE,
    market_balance_label TEXT NOT NULL CHECK (market_balance_label IN ('balanced', 'skewed')),
    live_stats JSONB
);

-- Index Wajib sesuai spesifikasi Bagian 6.2
CREATE INDEX IF NOT EXISTS idx_odds_snapshots_const_captured
    ON public.odds_snapshots (const_id, captured_at);

CREATE INDEX IF NOT EXISTS idx_odds_snapshots_checkpoint_tag
    ON public.odds_snapshots (checkpoint_tag);


-- 3. Tabel goal_events (Log Kejadian Gol)
CREATE TABLE IF NOT EXISTS public.goal_events (
    id BIGSERIAL PRIMARY KEY,
    const_id BIGINT NOT NULL REFERENCES public.matches(const_id) ON DELETE CASCADE,
    goal_number INTEGER NOT NULL,
    scoring_side TEXT NOT NULL CHECK (scoring_side IN ('home', 'away')),
    minute_scored INTEGER NOT NULL,
    score_after TEXT NOT NULL,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (const_id, goal_number)
);

CREATE INDEX IF NOT EXISTS idx_goal_events_const_id
    ON public.goal_events (const_id);


-- 4. Tabel rule_evaluations (Fondasi Fase 2 — Rule Engine & Backtesting)
CREATE TABLE IF NOT EXISTS public.rule_evaluations (
    id BIGSERIAL PRIMARY KEY,
    const_id BIGINT NOT NULL REFERENCES public.matches(const_id) ON DELETE CASCADE,
    rule_name TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    triggered_checkpoint TEXT NOT NULL,
    predicted_side TEXT NOT NULL CHECK (predicted_side IN ('home', 'away')),
    line_at_trigger NUMERIC(5,2) NOT NULL,
    odds_at_trigger NUMERIC(8,4) NOT NULL,
    outcome TEXT NOT NULL DEFAULT 'pending'
        CHECK (outcome IN ('win', 'half_win', 'push', 'half_lose', 'lose', 'pending')),
    analysis_factors JSONB,
    evaluated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_rule_evaluations_const_rule
    ON public.rule_evaluations (const_id, rule_name);

-- 5. Grant Privileges to Supabase API Roles (service_role, authenticated, anon)
ALTER TABLE public.matches DISABLE ROW LEVEL SECURITY;
ALTER TABLE public.odds_snapshots DISABLE ROW LEVEL SECURITY;
ALTER TABLE public.goal_events DISABLE ROW LEVEL SECURITY;
ALTER TABLE public.rule_evaluations DISABLE ROW LEVEL SECURITY;

GRANT USAGE ON SCHEMA public TO postgres, anon, authenticated, service_role;
GRANT ALL PRIVILEGES ON TABLE public.matches TO postgres, anon, authenticated, service_role;
GRANT ALL PRIVILEGES ON TABLE public.odds_snapshots TO postgres, anon, authenticated, service_role;
GRANT ALL PRIVILEGES ON TABLE public.goal_events TO postgres, anon, authenticated, service_role;
GRANT ALL PRIVILEGES ON TABLE public.rule_evaluations TO postgres, anon, authenticated, service_role;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO postgres, anon, authenticated, service_role;

