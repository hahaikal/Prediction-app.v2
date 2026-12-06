-- ============================================================================
-- Cross-Bookmaker Zeus vs 1xBet Extension Schema (Supabase / PostgreSQL)
-- Jalankan 1 kali di SQL Editor Supabase (Primary & Backup jika digunakan).
-- Aman diulang (idempotent) dan TIDAK menyentuh tabel produksi 1xBet.
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.zeus_odds_snapshots (
    id BIGSERIAL PRIMARY KEY,
    const_id BIGINT NOT NULL REFERENCES public.matches(const_id) ON DELETE CASCADE,
    zeus_event_id BIGINT NOT NULL,
    captured_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    checkpoint_tag TEXT NOT NULL,
    phase TEXT NOT NULL CHECK (phase IN ('pre_match', 'live')),
    capture_delta_ms INTEGER,
    match_similarity NUMERIC(5,2),
    tournament_size TEXT,
    zeus_match_minute INTEGER,
    zeus_score_home INTEGER NOT NULL DEFAULT 0,
    zeus_score_away INTEGER NOT NULL DEFAULT 0,
    ox_score_home INTEGER NOT NULL DEFAULT 0,
    ox_score_away INTEGER NOT NULL DEFAULT 0,
    score_synced BOOLEAN NOT NULL DEFAULT TRUE,
    zeus_raw_point NUMERIC(5,2) NOT NULL,
    handicap_line_remaining NUMERIC(5,2) NOT NULL,
    handicap_line_full NUMERIC(5,2) NOT NULL,
    odds_home_indo NUMERIC(8,4),
    odds_away_indo NUMERIC(8,4),
    odds_home NUMERIC(8,4) NOT NULL,
    odds_away NUMERIC(8,4) NOT NULL,
    odds_diff NUMERIC(8,4) NOT NULL,
    margin_pct NUMERIC(6,2) NOT NULL,
    prob_home_novig NUMERIC(6,4) NOT NULL,
    is_main_balanced BOOLEAN NOT NULL DEFAULT FALSE,
    market_balance_label TEXT NOT NULL CHECK (market_balance_label IN ('balanced', 'skewed')),
    ox_main_handicap_line NUMERIC(5,2),
    ox_main_odds_home NUMERIC(8,4),
    ox_main_odds_away NUMERIC(8,4),
    voor_diff_main NUMERIC(5,2),
    same_line_ox_odds_home NUMERIC(8,4),
    same_line_ox_odds_away NUMERIC(8,4),
    odds_home_diff NUMERIC(8,4),
    odds_away_diff NUMERIC(8,4),
    prob_home_novig_diff NUMERIC(7,4),
    margin_diff_pct NUMERIC(6,2),
    zeus_meta JSONB
);

CREATE INDEX IF NOT EXISTS idx_zeus_snapshots_const_captured
    ON public.zeus_odds_snapshots (const_id, captured_at);

CREATE INDEX IF NOT EXISTS idx_zeus_snapshots_checkpoint_tag
    ON public.zeus_odds_snapshots (checkpoint_tag);

CREATE INDEX IF NOT EXISTS idx_zeus_snapshots_zeus_event
    ON public.zeus_odds_snapshots (zeus_event_id);

ALTER TABLE public.zeus_odds_snapshots
    ADD COLUMN IF NOT EXISTS odds_home_indo NUMERIC(8,4);

ALTER TABLE public.zeus_odds_snapshots
    ADD COLUMN IF NOT EXISTS odds_away_indo NUMERIC(8,4);

ALTER TABLE public.zeus_odds_snapshots DISABLE ROW LEVEL SECURITY;

GRANT USAGE ON SCHEMA public TO postgres, anon, authenticated, service_role;
GRANT ALL PRIVILEGES ON TABLE public.zeus_odds_snapshots TO postgres, anon, authenticated, service_role;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO postgres, anon, authenticated, service_role;
