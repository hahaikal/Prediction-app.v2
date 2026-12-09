"""Worker (b): Concurrent Pre-match & Full Live Checkpoint Tracker with Goal-Trigger Polling & Safety Timeout."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from src.config import AppConfig
from src.db.repository import (
    DATASET_COMPLETENESS_FULL,
    DATASET_COMPLETENESS_PARTIAL,
    DatabaseRepository,
    compute_dataset_completeness_metadata,
)
from src.engine.state_machine import MatchTrackingState
from src.notifications.telegram_notifier import TelegramNotifier
from src.rules.live_alert_rules import (
    LIVE_ALERT_CHECKPOINT_G1,
    LIVE_ALERT_CHECKPOINT_G2_INSTANT,
    LIVE_ALERT_CHECKPOINT_G2_P10,
    LIVE_ALERT_CHECKPOINT_HT,
    LIVE_ALERT_CHECKPOINT_M20,
    LIVE_ALERT_CHECKPOINT_M50,
    LIVE_ALERT_EVAL_CHECKPOINTS,
    LIVE_MODE_DISABLED,
    LIVE_MODE_OPSI_D_ONLY,
    evaluate_live_alert_portfolio,
    parse_live_alert_mode,
    persist_live_portfolio_evaluations_idempotent,
    recover_prior_live_m20_summary,
)
from src.rules.prematch_alert_rules import (
    PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE,
    PORTFOLIO_DECISION_SINGLE_SIGNAL,
    PREMATCH_ALERT_TRIGGER_CHECKPOINT,
    PREMATCH_SNAPSHOT_QUERY_TAGS,
    REQUIRED_3PT_PREMATCH_CHECKPOINTS,
    evaluate_prematch_alert_portfolio,
    persist_portfolio_evaluations_idempotent,
)
from src.rules.zeus_support_rules import (
    attach_live_zeus_support,
    attach_prematch_zeus_support,
)
from src.scraper.parser import (
    extract_live_score_and_minute,
    is_handicap_market_blocked,
    is_live_match_started,
    is_valid_football_match,
    parse_game_events_snapshot,
    unwrap_games_feed,
)
from src.scraper.session import OneXBetSessionManager
from src.scraper.zeus_client import (
    ZeusClient,
    ZeusUnauthenticatedError,
    parse_zeus_odds_snapshot,
    redact_zeus_token,
)
from src.workers.ft_settlement_worker import compute_team_similarity

logger = logging.getLogger(__name__)

_REQUIRED_PREMATCH_SET: frozenset[str] = frozenset(
    {"PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"}
)


def _extract_feed_team_names(game: Dict[str, Any]) -> Tuple[str, str]:
    opp1 = game.get("opponent1") if isinstance(game.get("opponent1"), dict) else {}
    opp2 = game.get("opponent2") if isinstance(game.get("opponent2"), dict) else {}
    home = str(
        opp1.get("fullName")
        or opp1.get("name")
        or game.get("O1E")
        or game.get("O1")
        or ""
    ).strip()
    away = str(
        opp2.get("fullName")
        or opp2.get("name")
        or game.get("O2E")
        or game.get("O2")
        or ""
    ).strip()
    return home, away


class CheckpointTrackerWorker:
    """
    Executes scheduled pre-match checkpoints (`PRE_5H`, `PRE_1H`, `PRE_30M`, `PRE_10M`)
    and live checkpoints (`LIVE_M1`, `LIVE_M10`, `LIVE_M20`, `LIVE_HT`, `LIVE_M50`, plus
    `GOAL_{N}_INSTANT`, `GOAL_{N}_PLUS_10`, `GOAL_{N}_PLUS_15` up to minute 50).

    Architecture upgrades:
    - Independent concurrent loops (`_run_live_loop` every ~22s + `_run_prematch_loop` every 30s)
      via `asyncio.gather` so pre-match batches never block live goal/minute detection.
    - Parallel `gameEvents` snapshot execution bounded by `asyncio.Semaphore(8)` per loop
      plus per-match `asyncio.Lock` isolation.
    - Full Live Feed compatibility (`LiveFeed/Get1x2_VZip` + `main-live-feed/v3/games1x2`),
      supporting `SC.FS.S1`/`S2`, `SC.TS`, `SC.CPS`, and 3-tier match linking (`constId`/`CI`,
      `live_game_id`, and league+kickoff+team fallback when `CI` is omitted on VZip live items).
    - Automatic `dataset_completeness` labeling (`full_complete`, `prematch_only`, `partial`)
      and 130-minute Safety Timeout so matches never remain stuck in `scheduled` or `live`.
    """

    def __init__(
        self,
        config: AppConfig,
        session: OneXBetSessionManager,
        repository: DatabaseRepository,
        notifier: Optional[TelegramNotifier] = None,
        zeus_client: Optional[ZeusClient] = None,
    ) -> None:
        self.config = config
        self.session = session
        self.repository = repository
        self.notifier = (
            notifier if notifier is not None else TelegramNotifier.from_config(config)
        )
        self.zeus_client: Optional[ZeusClient] = (
            zeus_client
            if zeus_client is not None
            else (ZeusClient(config) if config.is_zeus_ready else None)
        )
        concurrency = max(1, int(self.config.worker_concurrency))
        self._live_semaphore = asyncio.Semaphore(concurrency)
        self._prematch_semaphore = asyncio.Semaphore(concurrency)
        self._match_locks: Dict[int, asyncio.Lock] = {}
        self._zeus_alert_lock = asyncio.Lock()
        self._zeus_last_token_alert_mono: float = 0.0
        self._zeus_unauthenticated_active: bool = False
        self._recent_ox_captures: Dict[
            Tuple[int, str], Tuple[float, List[Dict[str, Any]], Dict[str, Any]]
        ] = {}

    def _get_match_lock(self, const_id: int) -> asyncio.Lock:
        lock = self._match_locks.get(const_id)
        if lock is None:
            lock = asyncio.Lock()
            self._match_locks[const_id] = lock
        return lock

    @staticmethod
    def _parse_kickoff(kickoff_ts: str | datetime) -> datetime:
        if isinstance(kickoff_ts, datetime):
            return kickoff_ts if kickoff_ts.tzinfo else kickoff_ts.replace(tzinfo=timezone.utc)
        text = str(kickoff_ts).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    @staticmethod
    def _finalize_live_completeness(state: MatchTrackingState) -> Dict[str, Any]:
        """
        Compute `dataset_completeness` metadata when a match finishes its live tracking cycle
        (`LIVE_M50` / `GOAL_*` cycle / Hard Cutoff `T > 50`) and moves to `awaiting_ft`.
        """
        completed_set = set(state.completed_checkpoints)
        has_all_pre = _REQUIRED_PREMATCH_SET.issubset(completed_set)
        has_any_live = any(
            t.startswith("LIVE_") or t.startswith("GOAL_") for t in completed_set
        )
        if has_all_pre and has_any_live:
            return {
                "dataset_completeness": DATASET_COMPLETENESS_FULL,
                "usable_for_models": ["prematch", "live"],
                "exclude_from_live_models": False,
            }
        return {
            "dataset_completeness": DATASET_COMPLETENESS_PARTIAL,
            "usable_for_models": [],
            "exclude_from_live_models": True,
        }

    def sweep_stale_matches(self, now: Optional[datetime] = None) -> int:
        """
        Safety Timeout: Move any `scheduled` or `live` match past
        `kickoff_ts + ft_settlement_delay_minutes` (default 130 minutes) to `awaiting_ft`,
        labeling `dataset_completeness` (`full_complete`, `prematch_only`, or `partial`).
        """
        current_time = now or datetime.now(timezone.utc)
        cutoff_delta = timedelta(minutes=self.config.ft_settlement_delay_minutes)
        active_matches = self.repository.list_matches_by_status(["scheduled", "live"])
        swept_count = 0

        for match in active_matches:
            kickoff_dt = self._parse_kickoff(match["kickoff_ts"])
            if current_time < kickoff_dt + cutoff_delta:
                continue

            const_id = int(match["const_id"])
            prev_status = str(match.get("status") or "scheduled")
            existing_raw = dict(match.get("tracking_state") or {})
            state = MatchTrackingState.from_dict(existing_raw, status=prev_status)

            # Cancel any remaining pending baselines and unfinished goal schedules
            state._cancel_active_goal_schedule()
            for tag in list(state.pending_baselines):
                state._cancel_checkpoint(tag)
            state.status = "awaiting_ft"

            # If status was already 'live' (e.g. attempted live polling before dropping out),
            # treat `has_any_live_snapshot` according to completed live tags OR live entry:
            completed_live = any(
                t.startswith("LIVE_") or t.startswith("GOAL_")
                for t in state.completed_checkpoints
            )
            completeness_meta = compute_dataset_completeness_metadata(
                state.completed_checkpoints,
                has_any_live_snapshot=(prev_status == "live" and completed_live),
            )
            # If match entered `live` without completing `LIVE_M50`/`GOAL_*` and had live activity,
            # ensure cut-off live matches are marked `partial` rather than `prematch_only` when live snapshots exist.
            if prev_status == "live" and completed_live and completeness_meta["dataset_completeness"] != DATASET_COMPLETENESS_FULL:
                completeness_meta = {
                    "dataset_completeness": DATASET_COMPLETENESS_PARTIAL,
                    "usable_for_models": [],
                    "exclude_from_live_models": True,
                }

            merged_state: Dict[str, Any] = {
                **existing_raw,
                **state.to_dict(),
                **completeness_meta,
                "safety_timeout_at": current_time.isoformat(),
                "safety_timeout_from_status": prev_status,
            }
            self.repository.update_match_state(
                const_id=const_id,
                status="awaiting_ft",
                tracking_state=merged_state,
            )
            swept_count += 1
            logger.info(
                "Safety timeout moved stale match const_id=%d (%s -> awaiting_ft, completeness=%s)",
                const_id,
                prev_status,
                completeness_meta["dataset_completeness"],
            )

        return swept_count

    async def capture_checkpoint_snapshot(
        self,
        const_id: int,
        game_id: int,
        checkpoint_tag: str,
        phase: str,
        is_instant_goal: bool = False,
    ) -> bool:
        """
        Fetch `gameEvents` for `game_id` and save the 3 balanced handicap rows.
        For `GOAL_{N}_INSTANT`, retries every `instant_goal_retry_sec` (5-10s) up to
        `instant_goal_max_wait_sec` (2-3 min) while the bookmaker locks markets (`blocked: true`).
        """
        is_live = phase == "live"
        elapsed = 0.0
        retry_step = self.config.instant_goal_retry_sec
        max_wait = self.config.instant_goal_max_wait_sec if is_instant_goal else 0.0

        while True:
            payload = await self.session.fetch_game_events(game_id=game_id, is_live=is_live)
            if is_instant_goal and is_handicap_market_blocked(payload) and elapsed < max_wait:
                logger.info(
                    "Market blocked after goal for const_id=%d (%s). Retrying in %.1fs...",
                    const_id,
                    checkpoint_tag,
                    retry_step,
                )
                await asyncio.sleep(retry_step)
                elapsed += retry_step
                continue

            rows, meta = parse_game_events_snapshot(
                payload,
                const_id=const_id,
                checkpoint_tag=checkpoint_tag,
                phase=phase,
                config=self.config,
            )
            ox_done_mono = time.monotonic()
            if not rows:
                logger.warning(
                    "No valid unblocked handicap lines found for const_id=%d at %s",
                    const_id,
                    checkpoint_tag,
                )
                return False

            self._recent_ox_captures[(const_id, checkpoint_tag)] = (
                ox_done_mono,
                rows,
                meta,
            )
            await asyncio.to_thread(self.repository.save_odds_snapshot_rows, rows)
            logger.info(
                "Saved %d snapshot rows for const_id=%d at checkpoint=%s",
                len(rows),
                const_id,
                checkpoint_tag,
            )
            return True

    def _mark_zeus_healthy(self) -> None:
        """Reset token-alert state once a subsequent Zeus call succeeds."""
        if self._zeus_unauthenticated_active:
            self._zeus_unauthenticated_active = False
            logger.info("Zeus session token recovered and returned valid data.")

    async def _handle_zeus_unauthenticated(self, reason: str) -> None:
        """
        Emit at most ONE Telegram warning per `zeus_token_alert_cooldown_sec` when
        `ZEUS_TOKEN` returns `UNAUTHENTICATED`, never leaking the token string.
        """
        async with self._zeus_alert_lock:
            now_mono = time.monotonic()
            cooldown = max(60.0, float(self.config.zeus_token_alert_cooldown_sec))
            should_alert = (not self._zeus_unauthenticated_active) or (
                now_mono - self._zeus_last_token_alert_mono >= cooldown
            )
            if not should_alert:
                return
            self._zeus_unauthenticated_active = True
            self._zeus_last_token_alert_mono = now_mono

        active_token = (
            self.zeus_client.config.zeus_token
            if self.zeus_client is not None
            else self.config.zeus_token
        )
        safe_reason = redact_zeus_token(reason, active_token)
        logger.warning(
            "Zeus collector received UNAUTHENTICATED (%s). Sending Telegram token notice; 1xBet tracking continues.",
            safe_reason,
        )
        try:
            await self.notifier.send_zeus_token_alert_async(
                api_url=self.config.zeus_api_url,
                reason=safe_reason,
            )
        except Exception as tg_exc:
            logger.warning("Isolated Telegram Zeus-token alert failure: %s", tg_exc)

    async def _prefetch_zeus_odds(
        self,
        match: Mapping[str, Any],
        is_live: bool,
        cached_zeus_id: Optional[int],
    ) -> Optional[Tuple[Dict[str, Any], float, List[Dict[str, Any]], float]]:
        """Resolve Zeus event ID and fetch `OddsQuery` (`priceStyle='Euro'`)."""
        if self.zeus_client is None:
            return None
        resolved = await self.zeus_client.resolve_event_for_match(
            match=match,
            is_live=is_live,
            cached_zeus_id=cached_zeus_id,
        )
        if resolved is None:
            return None
        zeus_event, similarity = resolved
        event_odds = await self.zeus_client.fetch_event_odds(
            zeus_event_id=int(zeus_event["id"]),
            is_live=is_live,
        )
        zeus_done_mono = time.monotonic()
        self._mark_zeus_healthy()
        return zeus_event, similarity, event_odds, zeus_done_mono

    async def _persist_zeus_capture(
        self,
        *,
        const_id: int,
        checkpoint_tag: str,
        phase: str,
        match: Mapping[str, Any],
        zeus_payload: Optional[Tuple[Dict[str, Any], float, List[Dict[str, Any]], float]],
        ox_capture: Optional[Tuple[float, List[Dict[str, Any]], Dict[str, Any]]],
        zeus_state_out: Dict[str, Any],
    ) -> int:
        """Align Zeus odds with 1xBet rows and persist to `zeus_odds_snapshots`."""
        if zeus_payload is None:
            return 0
        zeus_event, similarity, event_odds, zeus_done_mono = zeus_payload
        zeus_eid = int(zeus_event["id"])
        zeus_state_out["zeus_event_id"] = zeus_eid
        zeus_state_out["zeus_match_similarity"] = similarity

        if not event_odds:
            return 0

        if ox_capture is not None:
            ox_done_mono, ox_rows, ox_meta = ox_capture
            delta_ms: Optional[int] = int(round((zeus_done_mono - ox_done_mono) * 1000))
            ox_sh = int(ox_meta.get("score_home") or 0)
            ox_sa = int(ox_meta.get("score_away") or 0)
        else:
            ox_rows = await asyncio.to_thread(
                self.repository.list_odds_snapshots, [checkpoint_tag], [const_id]
            )
            delta_ms = None
            ox_sh = int(ox_rows[0].get("score_home") or 0) if ox_rows else 0
            ox_sa = int(ox_rows[0].get("score_away") or 0) if ox_rows else 0

        rows = parse_zeus_odds_snapshot(
            const_id=const_id,
            zeus_event=zeus_event,
            event_odds=event_odds,
            checkpoint_tag=checkpoint_tag,
            phase=phase,
            ox_rows=ox_rows,
            ox_score_home=ox_sh,
            ox_score_away=ox_sa,
            match_similarity=similarity,
            capture_delta_ms=delta_ms,
            config=self.config,
        )
        if not rows:
            return 0

        await asyncio.to_thread(self.repository.save_zeus_odds_snapshot_rows, rows)
        logger.info(
            "Saved %d Zeus snapshot rows for const_id=%d (zeus_id=%d, cp=%s, sim=%.1f%%, delta_ms=%s)",
            len(rows),
            const_id,
            zeus_eid,
            checkpoint_tag,
            similarity,
            delta_ms,
        )
        return len(rows)

    async def _run_checkpoint_with_zeus(
        self,
        *,
        const_id: int,
        game_id: int,
        checkpoint_tag: str,
        phase: str,
        is_instant_goal: bool,
        match: Mapping[str, Any],
        cached_zeus_id: Optional[int],
        zeus_state_out: Dict[str, Any],
    ) -> bool:
        """
        Execute 1xBet checkpoint capture and synchronized Zeus Opsi-A capture cleanly:
        - Normal checkpoints (`PRE_*`, `LIVE_*`): run 1xBet + Zeus concurrently via `asyncio.gather`.
        - `GOAL_*_INSTANT`: wait for 1xBet unlocked market first, then immediately fetch Zeus.
        Never allows any Zeus error to block or fail 1xBet checkpoint saving.
        """
        self._recent_ox_captures.pop((const_id, checkpoint_tag), None)
        is_live = phase == "live"
        ox_coro = self.capture_checkpoint_snapshot(
            const_id=const_id,
            game_id=game_id,
            checkpoint_tag=checkpoint_tag,
            phase=phase,
            is_instant_goal=is_instant_goal,
        )

        if self.zeus_client is None:
            saved = bool(await ox_coro)
            self._recent_ox_captures.pop((const_id, checkpoint_tag), None)
            return saved

        zeus_payload: Optional[Tuple[Dict[str, Any], float, List[Dict[str, Any]], float]] = None
        if not is_instant_goal:
            ox_res, z_res = await asyncio.gather(
                ox_coro,
                self._prefetch_zeus_odds(match, is_live=is_live, cached_zeus_id=cached_zeus_id),
                return_exceptions=True,
            )
            ox_capture = self._recent_ox_captures.pop((const_id, checkpoint_tag), None)
            if isinstance(ox_res, BaseException):
                raise ox_res
            saved = bool(ox_res)
            if isinstance(z_res, ZeusUnauthenticatedError):
                await self._handle_zeus_unauthenticated(str(z_res))
            elif isinstance(z_res, BaseException):
                logger.warning(
                    "Isolated Zeus fetch warning for const_id=%d (%s): %s",
                    const_id,
                    checkpoint_tag,
                    redact_zeus_token(str(z_res), self.config.zeus_token),
                )
            else:
                zeus_payload = z_res
        else:
            saved = bool(await ox_coro)
            ox_capture = self._recent_ox_captures.pop((const_id, checkpoint_tag), None)
            if saved:
                try:
                    zeus_payload = await self._prefetch_zeus_odds(
                        match, is_live=is_live, cached_zeus_id=cached_zeus_id
                    )
                except ZeusUnauthenticatedError as auth_exc:
                    await self._handle_zeus_unauthenticated(str(auth_exc))
                except Exception as z_exc:
                    logger.warning(
                        "Isolated Zeus goal fetch warning for const_id=%d (%s): %s",
                        const_id,
                        checkpoint_tag,
                        redact_zeus_token(str(z_exc), self.config.zeus_token),
                    )

        if saved and zeus_payload is not None:
            try:
                await self._persist_zeus_capture(
                    const_id=const_id,
                    checkpoint_tag=checkpoint_tag,
                    phase=phase,
                    match=match,
                    zeus_payload=zeus_payload,
                    ox_capture=ox_capture,
                    zeus_state_out=zeus_state_out,
                )
            except Exception as persist_exc:
                logger.warning(
                    "Isolated Zeus snapshot persist warning for const_id=%d (%s): %s",
                    const_id,
                    checkpoint_tag,
                    redact_zeus_token(str(persist_exc), self.config.zeus_token),
                )

        return saved

    async def _evaluate_and_dispatch_pre10m_alerts(
        self,
        match: Dict[str, Any],
        state: MatchTrackingState,
        existing_raw: Dict[str, Any],
        merged_state: Dict[str, Any],
        evaluated_at: datetime,
    ) -> None:
        """
        Single Trigger Hook at `PRE_10M` (`03_validasi_qa.md` §10.4 Mandates 1, 3, 4, 7, 10):
          1. Layer-1 RAM gate: skip immediately if `prematch_alert_evaluated` is already True
             or if `{"PRE_5H", "PRE_1H", "PRE_10M"}` is incomplete (`0` DB queries).
          2. Single indexed `list_odds_snapshots` fetch + single `evaluate_prematch_alert_portfolio`
             3-point evaluation (`PRE_30M` optional).
          3. Layer-2 DB idempotency check (`list_rule_evaluations`) before sending at most `1`
             Telegram alert (`0` on `OPPOSITE_SIDE_CONFLICT`) and plain-inserting audit rows.
          4. Piggybacks `prematch_alert_*` flags onto `merged_state` for atomic single-PATCH write.
        """
        if bool(existing_raw.get("prematch_alert_evaluated")):
            return

        completed_set = set(state.completed_checkpoints)
        if "PRE_10M" not in completed_set:
            return

        const_id = int(match["const_id"])

        # Mandate #1: Graceful skip in RAM when PRE_5H or PRE_1H was missed/cancelled (0 DB queries)
        if not REQUIRED_3PT_PREMATCH_CHECKPOINTS.issubset(completed_set):
            merged_state["prematch_alert_evaluated"] = True
            merged_state["prematch_alert_decision"] = "SKIPPED_INCOMPLETE_3PT"
            merged_state["prematch_alert_rules"] = []
            merged_state["prematch_alert_side"] = None
            merged_state["prematch_line_at_trigger_home"] = None
            merged_state["prematch_odds_at_trigger"] = None
            merged_state["prematch_telegram_sent"] = False
            logger.info(
                "Skipping PRE_10M alert evaluation for const_id=%d: incomplete 3-pt checkpoints (%s)",
                const_id,
                sorted(completed_set),
            )
            return

        snapshots = await asyncio.to_thread(
            self.repository.list_odds_snapshots,
            list(PREMATCH_SNAPSHOT_QUERY_TAGS),
            [const_id],
        )
        portfolio = evaluate_prematch_alert_portfolio(match, snapshots)

        if not portfolio.signals:
            merged_state["prematch_alert_evaluated"] = True
            merged_state["prematch_alert_decision"] = portfolio.decision
            merged_state["prematch_alert_rules"] = []
            merged_state["prematch_alert_side"] = None
            merged_state["prematch_line_at_trigger_home"] = None
            merged_state["prematch_odds_at_trigger"] = None
            merged_state["prematch_telegram_sent"] = False
            return

        if portfolio.should_send_telegram and hasattr(self.repository, "list_zeus_odds_snapshots"):
            try:
                zeus_snaps = await asyncio.to_thread(
                    self.repository.list_zeus_odds_snapshots,
                    ["PRE_10M"],
                    [const_id],
                )
                attach_prematch_zeus_support(portfolio, match, snapshots, zeus_snaps)
            except Exception as zeus_exc:
                logger.warning(
                    "Isolated Zeus Double Support check error for const_id=%d PRE_10M: %s",
                    const_id,
                    redact_zeus_token(str(zeus_exc), self.config.zeus_token),
                )

        # Layer-2 idempotency guard against mid-flight crash before `update_match_state`
        existing_evals: List[Dict[str, Any]] = []
        if hasattr(self.repository, "list_rule_evaluations"):
            existing_evals = await asyncio.to_thread(
                self.repository.list_rule_evaluations,
                [const_id],
            )

        prior_sent_row = next(
            (
                row
                for row in existing_evals
                if str(row.get("triggered_checkpoint") or PREMATCH_ALERT_TRIGGER_CHECKPOINT)
                == PREMATCH_ALERT_TRIGGER_CHECKPOINT
                and isinstance(row.get("analysis_factors"), dict)
                and bool(row["analysis_factors"].get("telegram_sent"))
            ),
            None,
        )
        already_sent_tg = prior_sent_row is not None

        if portfolio.should_send_telegram:
            if already_sent_tg and prior_sent_row is not None:
                pf = prior_sent_row["analysis_factors"]
                portfolio.apply_telegram_delivery_metadata(
                    telegram_sent=True,
                    telegram_message_id=pf.get("telegram_message_id"),
                    telegram_chat_id=pf.get("telegram_chat_id"),
                    telegram_sent_at=pf.get("telegram_sent_at"),
                    telegram_error=None,
                )
            else:
                await self.notifier.send_portfolio_alert_async(portfolio)
        else:
            portfolio.apply_telegram_delivery_metadata(telegram_sent=False)

        await asyncio.to_thread(
            persist_portfolio_evaluations_idempotent,
            self.repository,
            portfolio,
            existing_evals,
            evaluated_at,
        )

        any_tg_sent = already_sent_tg or any(
            bool(sig.analysis_factors.get("telegram_sent")) for sig in portfolio.signals
        )
        merged_state["prematch_alert_evaluated"] = True
        merged_state["prematch_alert_decision"] = portfolio.decision
        merged_state["prematch_alert_rules"] = list(portfolio.triggered_rules)
        merged_state["prematch_alert_side"] = portfolio.predicted_side
        merged_state["prematch_line_at_trigger_home"] = portfolio.line_at_trigger_home
        merged_state["prematch_odds_at_trigger"] = portfolio.odds_at_trigger
        merged_state["prematch_telegram_sent"] = bool(any_tg_sent)
        merged_state["prematch_zeus_support_confirmed"] = bool(
            (portfolio.zeus_support or {}).get("confirmed")
        )
        if portfolio.zeus_support_signals:
            merged_state["prematch_zeus_support_rules"] = [
                s.rule_name for s in portfolio.zeus_support_signals
            ]
        if portfolio.conflict_suppressed:
            merged_state["prematch_conflict_suppressed"] = True

        logger.info(
            "Evaluated PRE_10M alerts for const_id=%d: decision=%s rules=%s zeus_support=%s telegram_sent=%s",
            const_id,
            portfolio.decision,
            portfolio.triggered_rules,
            merged_state["prematch_zeus_support_confirmed"],
            any_tg_sent,
        )

    async def _evaluate_and_dispatch_live_alerts(
        self,
        match: Dict[str, Any],
        state: MatchTrackingState,
        checkpoint_tag: str,
        merged_state: Dict[str, Any],
        evaluated_at: datetime,
        first_goal_minute: Optional[int] = None,
    ) -> None:
        """
        Isolated Live Checkpoint Alert Hook for `LIVE_M20` and `GOAL_1_INSTANT`
        (`03_validasi_qa.md` §12.5 Mandates 3, 4, 5, 6, 7):

          1. RAM Fast-Skip (`0` DB queries) when:
             - `checkpoint_tag` already in `live_alert_evaluated_checkpoints`, OR
             - `telegram_live_mode == 'DISABLED'`, OR
             - `telegram_live_mode == 'OPSI_D_ONLY'` on `LIVE_M20`, OR
             - `'PRE_10M'` not in `completed_checkpoints`, OR
             - `telegram_live_mode == 'OPSI_D_ONLY'` on `GOAL_1_INSTANT` with non-valid `PRE_10M`.
          2. Anti-VAR-Leak (`cid = 397207802`): Reads `(score_home, score_away, match_minute)`
             STRICTLY from saved `odds_snapshots` rows (`gameEvents` post-retry), NEVER from
             pre-retry `LiveFeed` variables.
          3. Layer-2 Idempotency STRICTLY isolated by `row.get("triggered_checkpoint") == checkpoint_tag`
             so `PRE_10M` & `LIVE_M20` Telegram sends never block `GOAL_1_INSTANT`.
          4. Piggybacks `live_alert_*` metadata onto `merged_state` for single atomic PATCH without
             touching any `prematch_alert_*` keys.
        """
        if checkpoint_tag not in LIVE_ALERT_EVAL_CHECKPOINTS:
            return

        def _mark_cp_evaluated() -> None:
            eval_cps = list(merged_state.get("live_alert_evaluated_checkpoints") or [])
            if checkpoint_tag not in eval_cps:
                eval_cps.append(checkpoint_tag)
            merged_state["live_alert_evaluated_checkpoints"] = eval_cps
            merged_state.setdefault("live_alert_rules", [])

        existing_eval_cps = list(merged_state.get("live_alert_evaluated_checkpoints") or [])
        if checkpoint_tag in existing_eval_cps:
            return

        live_mode = parse_live_alert_mode(self.config.telegram_live_mode)
        if live_mode == LIVE_MODE_DISABLED:
            _mark_cp_evaluated()
            return

        if live_mode == LIVE_MODE_OPSI_D_ONLY and checkpoint_tag != LIVE_ALERT_CHECKPOINT_G1:
            _mark_cp_evaluated()
            return

        completed_set = set(state.completed_checkpoints)
        if checkpoint_tag == LIVE_ALERT_CHECKPOINT_G1:
            if PREMATCH_ALERT_TRIGGER_CHECKPOINT not in completed_set:
                _mark_cp_evaluated()
                return
            snapshot_query_tags = [PREMATCH_ALERT_TRIGGER_CHECKPOINT, checkpoint_tag]
            zeus_query_tags = [checkpoint_tag, "LIVE_M20", "LIVE_M10"]
            zeus_from_tag: Optional[str] = None
        elif checkpoint_tag == LIVE_ALERT_CHECKPOINT_G2_P10:
            if LIVE_ALERT_CHECKPOINT_G2_INSTANT not in completed_set:
                _mark_cp_evaluated()
                return
            snapshot_query_tags = [LIVE_ALERT_CHECKPOINT_G2_INSTANT, LIVE_ALERT_CHECKPOINT_G2_P10]
            zeus_query_tags = [LIVE_ALERT_CHECKPOINT_G2_INSTANT, LIVE_ALERT_CHECKPOINT_G2_P10]
            zeus_from_tag = LIVE_ALERT_CHECKPOINT_G2_INSTANT
        elif checkpoint_tag == LIVE_ALERT_CHECKPOINT_M50:
            if LIVE_ALERT_CHECKPOINT_HT not in completed_set:
                _mark_cp_evaluated()
                return
            snapshot_query_tags = [LIVE_ALERT_CHECKPOINT_HT, LIVE_ALERT_CHECKPOINT_M50]
            zeus_query_tags = [LIVE_ALERT_CHECKPOINT_HT, LIVE_ALERT_CHECKPOINT_M50]
            zeus_from_tag = LIVE_ALERT_CHECKPOINT_HT
        else:
            if PREMATCH_ALERT_TRIGGER_CHECKPOINT not in completed_set:
                _mark_cp_evaluated()
                return
            snapshot_query_tags = [PREMATCH_ALERT_TRIGGER_CHECKPOINT, checkpoint_tag]
            zeus_query_tags = [checkpoint_tag]
            zeus_from_tag = None

        valid_pm_decisions = (
            PORTFOLIO_DECISION_SINGLE_SIGNAL,
            PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE,
        )
        pm_decision_in_state = merged_state.get("prematch_alert_decision")
        if (
            live_mode == LIVE_MODE_OPSI_D_ONLY
            and checkpoint_tag == LIVE_ALERT_CHECKPOINT_G1
            and "prematch_alert_decision" in merged_state
            and pm_decision_in_state not in valid_pm_decisions
        ):
            _mark_cp_evaluated()
            return

        const_id = int(match["const_id"])
        snapshots = await asyncio.to_thread(
            self.repository.list_odds_snapshots,
            snapshot_query_tags,
            [const_id],
        )

        # Layer-2 fallback lookup ONLY for in-flight pre-upgrade matches where
        # `prematch_alert_decision` is valid but `prematch_alert_side` was not yet cached in RAM.
        prefetched_evals: Optional[List[Dict[str, Any]]] = None
        needs_pm_side_fallback = (
            checkpoint_tag == LIVE_ALERT_CHECKPOINT_G1
            and pm_decision_in_state in valid_pm_decisions
            and merged_state.get("prematch_alert_side") not in ("home", "away")
        )
        if needs_pm_side_fallback and hasattr(self.repository, "list_rule_evaluations"):
            prefetched_evals = await asyncio.to_thread(
                self.repository.list_rule_evaluations,
                [const_id],
            )

        goal_events_for_eval: Optional[List[Dict[str, Any]]] = (
            [{"const_id": const_id, "goal_number": 1, "minute_scored": int(first_goal_minute)}]
            if first_goal_minute is not None
            else None
        )

        portfolio = evaluate_live_alert_portfolio(
            match=match,
            checkpoint_tag=checkpoint_tag,
            snapshots=snapshots,
            mode=live_mode,
            goal_events=goal_events_for_eval,
            tracking_state=merged_state,
            existing_rule_evaluations=prefetched_evals,
            prior_live_m20_alert=merged_state.get("live_alert_summary_m20"),
        )

        if not portfolio.signals:
            _mark_cp_evaluated()
            return

        if portfolio.should_send_telegram and hasattr(self.repository, "list_zeus_odds_snapshots"):
            try:
                zeus_snaps = await asyncio.to_thread(
                    self.repository.list_zeus_odds_snapshots,
                    zeus_query_tags,
                    [const_id],
                )
                attach_live_zeus_support(
                    portfolio,
                    match,
                    snapshots,
                    zeus_snaps,
                    from_tag=zeus_from_tag,
                )
            except Exception as zeus_exc:
                logger.warning(
                    "Isolated Zeus Double Support check error for const_id=%d (%s): %s",
                    const_id,
                    checkpoint_tag,
                    redact_zeus_token(str(zeus_exc), self.config.zeus_token),
                )

        existing_evals: List[Dict[str, Any]]
        if prefetched_evals is not None:
            existing_evals = prefetched_evals
        elif hasattr(self.repository, "list_rule_evaluations"):
            existing_evals = await asyncio.to_thread(
                self.repository.list_rule_evaluations,
                [const_id],
            )
        else:
            existing_evals = []

        # Crash-recovery: restore prior LIVE_M20 summary on GOAL_1_INSTANT if missing from RAM
        if (
            checkpoint_tag == LIVE_ALERT_CHECKPOINT_G1
            and portfolio.prior_live_m20_alert is None
            and existing_evals
        ):
            recovered_m20 = recover_prior_live_m20_summary(
                tracking_state=merged_state,
                existing_rule_evaluations=existing_evals,
            )
            if recovered_m20 is not None:
                portfolio.attach_prior_live_m20_alert(recovered_m20)

        # MANDATE #5: STRICT per-checkpoint Layer-2 idempotency guard!
        prior_sent_row = next(
            (
                row
                for row in existing_evals
                if str(row.get("triggered_checkpoint") or "") == checkpoint_tag
                and isinstance(row.get("analysis_factors"), dict)
                and bool(row["analysis_factors"].get("telegram_sent"))
            ),
            None,
        )
        already_sent_tg = prior_sent_row is not None

        if portfolio.should_send_telegram:
            if already_sent_tg and prior_sent_row is not None:
                pf = prior_sent_row["analysis_factors"]
                portfolio.apply_telegram_delivery_metadata(
                    telegram_sent=True,
                    telegram_message_id=pf.get("telegram_message_id"),
                    telegram_chat_id=pf.get("telegram_chat_id"),
                    telegram_sent_at=pf.get("telegram_sent_at"),
                    telegram_error=None,
                )
            else:
                await self.notifier.send_live_portfolio_alert_async(portfolio)
        else:
            portfolio.apply_telegram_delivery_metadata(telegram_sent=False)

        await asyncio.to_thread(
            persist_live_portfolio_evaluations_idempotent,
            self.repository,
            portfolio,
            existing_evals,
            evaluated_at,
        )

        any_tg_sent = already_sent_tg or any(
            bool(sig.analysis_factors.get("telegram_sent")) for sig in portfolio.signals
        )
        _mark_cp_evaluated()

        live_rules = list(merged_state.get("live_alert_rules") or [])
        for r_name in portfolio.triggered_rules:
            if r_name not in live_rules:
                live_rules.append(r_name)
        merged_state["live_alert_rules"] = live_rules

        if portfolio.zeus_support_signals:
            zeus_live_rules = list(merged_state.get("live_zeus_support_rules") or [])
            for zs in portfolio.zeus_support_signals:
                if zs.rule_name not in zeus_live_rules:
                    zeus_live_rules.append(zs.rule_name)
            merged_state["live_zeus_support_rules"] = zeus_live_rules

        sent_cps = list(merged_state.get("live_telegram_sent_checkpoints") or [])
        if any_tg_sent and checkpoint_tag not in sent_cps:
            sent_cps.append(checkpoint_tag)
        if sent_cps:
            merged_state["live_telegram_sent_checkpoints"] = sent_cps

        if checkpoint_tag == LIVE_ALERT_CHECKPOINT_M20:
            m20_sum = portfolio.to_m20_summary_dict(telegram_sent=any_tg_sent)
            if m20_sum is not None:
                merged_state["live_alert_summary_m20"] = m20_sum

        logger.info(
            "Evaluated LIVE alerts for const_id=%d (%s, mode=%s): decision=%s rules=%s zeus_support=%s telegram_sent=%s",
            const_id,
            checkpoint_tag,
            live_mode,
            portfolio.decision,
            portfolio.triggered_rules,
            bool((portfolio.zeus_support or {}).get("confirmed")),
            any_tg_sent,
        )

    async def _process_single_prematch(
        self,
        match: Dict[str, Any],
        current_time: datetime,
    ) -> int:
        const_id = int(match["const_id"])
        game_id = match.get("prematch_game_id")
        if not game_id:
            return 0

        kickoff_dt = self._parse_kickoff(match["kickoff_ts"])
        minutes_until_kickoff = (kickoff_dt - current_time).total_seconds() / 60.0
        if minutes_until_kickoff <= 0:
            return 0

        # Quick check before acquiring semaphore/lock
        preview_state = MatchTrackingState.from_dict(
            match.get("tracking_state"), status=match.get("status", "scheduled")
        )
        if not preview_state.get_due_prematch_checkpoints(minutes_until_kickoff):
            return 0

        async with self._prematch_semaphore:
            async with self._get_match_lock(const_id):
                fresh = await asyncio.to_thread(self.repository.get_match, const_id) or match
                if fresh.get("status") != "scheduled":
                    return 0
                existing_raw = dict(fresh.get("tracking_state") or {})
                state = MatchTrackingState.from_dict(existing_raw, status="scheduled")
                due_tags = state.get_due_prematch_checkpoints(minutes_until_kickoff)
                if not due_tags:
                    return 0

                local_triggered = 0
                raw_z_id = existing_raw.get("zeus_event_id")
                cached_zeus_id = int(raw_z_id) if raw_z_id is not None else None
                zeus_state_out: Dict[str, Any] = {}
                for tag in due_tags:
                    try:
                        saved = await self._run_checkpoint_with_zeus(
                            const_id=const_id,
                            game_id=int(game_id),
                            checkpoint_tag=tag,
                            phase="pre_match",
                            is_instant_goal=False,
                            match=fresh,
                            cached_zeus_id=zeus_state_out.get("zeus_event_id") or cached_zeus_id,
                            zeus_state_out=zeus_state_out,
                        )
                        if saved:
                            state.mark_checkpoint_completed(tag)
                            local_triggered += 1
                        else:
                            state._cancel_checkpoint(tag)
                    except Exception as exc:
                        logger.warning(
                            "Error capturing pre-match checkpoint %s for const_id=%d: %s",
                            tag,
                            const_id,
                            exc,
                        )

                merged_state = {**existing_raw, **zeus_state_out, **state.to_dict()}

                if "PRE_10M" in state.completed_checkpoints and not bool(
                    existing_raw.get("prematch_alert_evaluated")
                ):
                    try:
                        await self._evaluate_and_dispatch_pre10m_alerts(
                            match=fresh,
                            state=state,
                            existing_raw=existing_raw,
                            merged_state=merged_state,
                            evaluated_at=current_time,
                        )
                    except Exception as eval_exc:
                        logger.warning(
                            "Isolated PRE_10M alert evaluation error for const_id=%d: %s",
                            const_id,
                            eval_exc,
                        )

                await asyncio.to_thread(
                    self.repository.update_match_state,
                    const_id,
                    state.status,
                    merged_state,
                )
                return local_triggered

    async def process_prematch_checkpoints(self, now: Optional[datetime] = None) -> int:
        """
        Sweep any overdue (`>= 130m`) active matches, then process all due `PRE_*`
        checkpoints concurrently using `asyncio.Semaphore(8)`.
        """
        current_time = now or datetime.now(timezone.utc)
        await asyncio.to_thread(self.sweep_stale_matches, current_time)

        scheduled_matches = await asyncio.to_thread(
            self.repository.list_matches_by_status, ["scheduled"]
        )
        if not scheduled_matches:
            return 0

        counts = await asyncio.gather(
            *(self._process_single_prematch(m, current_time) for m in scheduled_matches)
        )
        return sum(counts)

    def _resolve_tracked_match_for_live_game(
        self,
        game: Dict[str, Any],
        by_const_id: Dict[int, Dict[str, Any]],
        by_live_id: Dict[int, Dict[str, Any]],
        active_matches: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """
        Match a 1xBet live feed item (`v3/games1x2` or `LiveFeed/Get1x2_VZip`) to a tracked
        DB match using a 3-tier cascade:
          1. Exact `const_id` (`constId` / `mainConstId` / `CI`)
          2. Exact `live_game_id` (`id` / `I`)
          3. Fallback `(kickoff proximity <= 90m + fuzzy Home/Away similarity >= 85%)` for
             `LiveFeed/Get1x2_VZip` items that omit `CI` or suffer 1xBet live `constId` drift.
        """
        raw_cid = game.get("constId") or game.get("mainConstId") or game.get("CI")
        if raw_cid is not None:
            matched = by_const_id.get(int(raw_cid))
            if matched is not None:
                return matched

        raw_gid = game.get("id") or game.get("I")
        if raw_gid is not None:
            matched = by_live_id.get(int(raw_gid))
            if matched is not None:
                return matched

        g_home, g_away = _extract_feed_team_names(game)
        if not g_home or not g_away:
            return None

        g_start_ts = int(game.get("startTs") or game.get("S") or 0)
        liga = game.get("liga") if isinstance(game.get("liga"), dict) else {}
        g_lid: Optional[int] = None
        if liga.get("id") is not None:
            g_lid = int(liga["id"])
        elif game.get("LI") is not None:
            g_lid = int(game["LI"])

        best_match: Optional[Dict[str, Any]] = None
        best_score: Tuple[int, float, float] = (-1, -1.0, -1e9)

        for cand in active_matches:
            if g_start_ts > 0 and cand.get("kickoff_ts"):
                cand_ts = int(self._parse_kickoff(cand["kickoff_ts"]).timestamp())
                diff_min = abs(g_start_ts - cand_ts) / 60.0
                if diff_min > 90.0:
                    continue
            else:
                diff_min = 0.0

            sim_h = compute_team_similarity(str(cand.get("home_team") or ""), g_home)
            if sim_h < 85.0:
                continue
            sim_a = compute_team_similarity(str(cand.get("away_team") or ""), g_away)
            if sim_a < 85.0:
                continue

            same_league = (
                1
                if (
                    g_lid is not None
                    and cand.get("league_id") is not None
                    and int(cand["league_id"]) == g_lid
                )
                else 0
            )
            rank_key = (same_league, (sim_h + sim_a) / 2.0, -diff_min)
            if rank_key > best_score:
                best_score = rank_key
                best_match = cand

        return best_match

    async def _process_single_live_game(
        self,
        game: Dict[str, Any],
        match: Dict[str, Any],
    ) -> int:
        const_id = int(match["const_id"])
        live_game_id = int(game.get("id") or game.get("I"))

        scores = (
            game.get("scores")
            if isinstance(game.get("scores"), dict)
            else (game.get("SC") if isinstance(game.get("SC"), dict) else {})
        )
        score_home, score_away, raw_minute, is_halftime = extract_live_score_and_minute(
            scores, str(game.get("periodName") or game.get("PN") or "")
        )
        match_minute = raw_minute if raw_minute is not None else 1

        async with self._live_semaphore:
            async with self._get_match_lock(const_id):
                fresh = await asyncio.to_thread(self.repository.get_match, const_id) or match
                if fresh.get("status") in ("awaiting_ft", "finished", "cancelled"):
                    return 0

                existing_raw = dict(fresh.get("tracking_state") or {})
                state = MatchTrackingState.from_dict(
                    existing_raw, status=fresh.get("status", "live")
                )
                due_tags, goal_events = state.evaluate_live_tick(
                    match_minute=match_minute,
                    score_home=score_home,
                    score_away=score_away,
                    is_halftime=is_halftime,
                )

                first_goal_minute: Optional[int] = (
                    int(existing_raw["first_goal_minute"])
                    if existing_raw.get("first_goal_minute") is not None
                    else None
                )
                for ge in goal_events:
                    await asyncio.to_thread(
                        self.repository.insert_goal_event, {"const_id": const_id, **ge}
                    )
                    if (
                        int(ge.get("goal_number") or 0) == 1
                        and ge.get("minute_scored") is not None
                        and first_goal_minute is None
                    ):
                        first_goal_minute = int(ge["minute_scored"])

                local_triggered = 0
                captured_live_alert_tags: List[str] = []
                raw_z_id = existing_raw.get("zeus_event_id")
                cached_zeus_id = int(raw_z_id) if raw_z_id is not None else None
                zeus_state_out: Dict[str, Any] = {}
                for tag in due_tags:
                    is_instant = tag.endswith("_INSTANT")
                    try:
                        saved = await self._run_checkpoint_with_zeus(
                            const_id=const_id,
                            game_id=live_game_id,
                            checkpoint_tag=tag,
                            phase="live",
                            is_instant_goal=is_instant,
                            match=fresh,
                            cached_zeus_id=zeus_state_out.get("zeus_event_id") or cached_zeus_id,
                            zeus_state_out=zeus_state_out,
                        )
                        if saved:
                            state.mark_checkpoint_completed(tag)
                            local_triggered += 1
                            if tag in LIVE_ALERT_EVAL_CHECKPOINTS:
                                captured_live_alert_tags.append(tag)
                        else:
                            state._cancel_checkpoint(tag)
                    except Exception as exc:
                        logger.warning(
                            "Error capturing live checkpoint %s for const_id=%d: %s",
                            tag,
                            const_id,
                            exc,
                        )

                state.check_and_finalize_cutoff(match_minute)

                merged_state: Dict[str, Any] = {**existing_raw, **zeus_state_out, **state.to_dict()}
                if first_goal_minute is not None:
                    merged_state["first_goal_minute"] = first_goal_minute
                if state.status == "awaiting_ft":
                    merged_state.update(self._finalize_live_completeness(state))

                for alert_tag in captured_live_alert_tags:
                    try:
                        await self._evaluate_and_dispatch_live_alerts(
                            match=fresh,
                            state=state,
                            checkpoint_tag=alert_tag,
                            merged_state=merged_state,
                            evaluated_at=datetime.now(timezone.utc),
                            first_goal_minute=first_goal_minute,
                        )
                    except Exception as eval_exc:
                        logger.warning(
                            "Isolated live alert evaluation error for const_id=%d (%s): %s",
                            const_id,
                            alert_tag,
                            eval_exc,
                        )

                await asyncio.to_thread(
                    self.repository.update_match_state,
                    const_id,
                    state.status,
                    merged_state,
                    live_game_id,
                )
                return local_triggered

    async def process_live_feed_payload(
        self,
        live_feed_payload: Any,
        now: Optional[datetime] = None,
    ) -> int:
        """
        Process a 1xBet Live Football Feed (`fetch_full_live_feed`, `Get1x2_VZip`, or `v3/games1x2`) tick:
        - Prefetches active DB matches (`scheduled`, `live`) in a single query.
        - Links `live_game_id` (`id` / `I`) via `const_id`, `live_game_id`, or team+kickoff fallback.
        - Evaluates live checkpoints & Goal-Trigger state machine concurrently via `asyncio.Semaphore(8)`.
        - Automatically stamps `dataset_completeness` (`full_complete` or `partial`) upon `awaiting_ft`.
        """
        _ = now
        games = unwrap_games_feed(live_feed_payload)
        if not games:
            return 0

        active_matches = await asyncio.to_thread(
            self.repository.list_matches_by_status, ["scheduled", "live"]
        )
        if not active_matches:
            return 0

        by_const_id: Dict[int, Dict[str, Any]] = {
            int(m["const_id"]): m for m in active_matches if m.get("const_id") is not None
        }
        by_live_id: Dict[int, Dict[str, Any]] = {
            int(m["live_game_id"]): m for m in active_matches if m.get("live_game_id") is not None
        }

        matched_pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        claimed_const_ids: set[int] = set()

        for game in games:
            if not is_valid_football_match(game):
                continue
            if not is_live_match_started(game):
                continue

            match = self._resolve_tracked_match_for_live_game(
                game=game,
                by_const_id=by_const_id,
                by_live_id=by_live_id,
                active_matches=active_matches,
            )
            if match is None:
                continue

            cid = int(match["const_id"])
            if cid in claimed_const_ids:
                continue
            claimed_const_ids.add(cid)
            matched_pairs.append((game, match))

        if not matched_pairs:
            return 0

        counts = await asyncio.gather(
            *(self._process_single_live_game(g, m) for g, m in matched_pairs)
        )
        return sum(counts)

    async def _run_live_loop(self) -> None:
        """Dedicated Live polling loop (every 20-25s) isolated from Pre-Match work."""
        while True:
            try:
                live_games = await self.session.fetch_full_live_feed(
                    count=self.config.live_feed_vzip_count
                )
                await self.process_live_feed_payload(live_games)
            except Exception as exc:
                logger.error("CheckpointTrackerWorker live loop error: %s", exc)
            await asyncio.sleep(self.config.live_poll_interval_sec)

    async def _run_prematch_loop(self) -> None:
        """Dedicated Pre-Match checkpoint & safety-timeout loop (every 30s)."""
        while True:
            try:
                await self.process_prematch_checkpoints()
            except Exception as exc:
                logger.error("CheckpointTrackerWorker prematch loop error: %s", exc)
            await asyncio.sleep(self.config.prematch_poll_interval_sec)

    async def _run_zeus_heartbeat_loop(self) -> None:
        """Keep-alive background loop calling `/api/Auth/heartbeat` when auth headers are configured."""
        interval = max(30.0, float(self.config.zeus_heartbeat_interval_sec))
        logged_ok = False
        paused_creds: Optional[Tuple[str, str, str]] = None
        while True:
            if self.zeus_client is not None:
                self.zeus_client.maybe_reload_env_credentials()
                cfg = self.zeus_client.config
                if cfg.is_zeus_heartbeat_ready or cfg.is_zeus_token_refresh_ready:
                    current_creds = (
                        cfg.zeus_heartbeat_auth_header.strip(),
                        cfg.zeus_heartbeat_sid.strip(),
                        cfg.zeus_heartbeat_cookie.strip(),
                    )
                    if paused_creds is not None:
                        if paused_creds == current_creds:
                            await asyncio.sleep(interval)
                            continue
                        logger.info("Detected updated Zeus heartbeat credentials in .env; resuming heartbeat.")
                        paused_creds = None

                    try:
                        if cfg.is_zeus_heartbeat_ready:
                            await self.zeus_client.send_heartbeat()
                            if not logged_ok:
                                logger.info("Zeus keep-alive heartbeat OK (interval=%ds)", int(interval))
                                logged_ok = True
                        if cfg.is_zeus_token_refresh_ready:
                            refresh_interval = max(60.0, float(cfg.zeus_token_refresh_interval_sec))
                            last_ref = self.zeus_client._last_token_refresh_mono
                            if last_ref == 0.0 or (time.monotonic() - last_ref) >= refresh_interval:
                                await self.zeus_client.refresh_odds_token(force=True)
                                self._mark_zeus_healthy()
                    except ZeusUnauthenticatedError:
                        logged_ok = False
                        paused_creds = current_creds
                        logger.warning(
                            "Zeus auth/heartbeat returned 401 (auth/sid rotated or expired); "
                            "pausing heartbeat & auto-refresh until ZEUS_HEARTBEAT_AUTH_HEADER/SID is updated in .env"
                        )
                    except Exception as exc:
                        logged_ok = False
                        logger.warning(
                            "Isolated Zeus heartbeat/refresh warning: %s",
                            redact_zeus_token(
                                str(exc),
                                cfg.zeus_token,
                                cfg.zeus_heartbeat_cookie,
                                cfg.zeus_heartbeat_auth_header,
                                cfg.zeus_heartbeat_sid,
                            ),
                        )
            await asyncio.sleep(interval)

    async def run_forever(self) -> None:
        """Run independent concurrent Live, Pre-Match, and optional Zeus Heartbeat/Refresh loops."""
        tasks: List[Any] = [
            self._run_live_loop(),
            self._run_prematch_loop(),
        ]
        if self.zeus_client is not None and (
            self.config.is_zeus_heartbeat_ready or self.config.is_zeus_token_refresh_ready
        ):
            tasks.append(self._run_zeus_heartbeat_loop())
        await asyncio.gather(*tasks)
