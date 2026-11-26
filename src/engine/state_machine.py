"""
State Machine for Checkpoint Recording & Dynamic 'Goal Trigger' (Section 5).
Pure Python logic (zero external I/O dependencies) designed for deterministic
unit testing and JSONB persistence in `matches.tracking_state`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# Pre-match checkpoints (minutes before kickoff)
PREMATCH_CHECKPOINTS: Tuple[Tuple[str, int], ...] = (
    ("PRE_5H", 300),
    ("PRE_1H", 60),
    ("PRE_30M", 30),
    ("PRE_10M", 10),
)

# Live baseline checkpoints
FIRST_HALF_LIVE_BASELINES: Tuple[Tuple[str, int], ...] = (
    ("LIVE_M1", 1),
    ("LIVE_M10", 10),
    ("LIVE_M20", 20),
)

HARD_CUTOFF_MINUTE: int = 50


@dataclass
class DynamicGoalCheckpoint:
    """Represents a scheduled `GOAL_{N}_INSTANT`, `PLUS_10`, or `PLUS_15` checkpoint."""

    tag: str
    goal_number: int
    target_minute: int
    half_created: int  # 1 for First Half (1..45), 2 for Second Half (46..50)
    is_instant: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tag": self.tag,
            "goal_number": self.goal_number,
            "target_minute": self.target_minute,
            "half_created": self.half_created,
            "is_instant": self.is_instant,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DynamicGoalCheckpoint":
        return cls(
            tag=str(data["tag"]),
            goal_number=int(data["goal_number"]),
            target_minute=int(data["target_minute"]),
            half_created=int(data.get("half_created", 1)),
            is_instant=bool(data.get("is_instant", False)),
        )


@dataclass
class MatchTrackingState:
    """
    Persistent state stored in `matches.tracking_state` (JSONB) and `matches.status`.
    Resilient across worker restarts.
    """

    status: str = "scheduled"  # scheduled, live, awaiting_ft, finished, cancelled
    completed_checkpoints: List[str] = field(default_factory=list)
    cancelled_checkpoints: List[str] = field(default_factory=list)
    pending_baselines: List[str] = field(
        default_factory=lambda: [
            "PRE_5H",
            "PRE_1H",
            "PRE_30M",
            "PRE_10M",
            "LIVE_M1",
            "LIVE_M10",
            "LIVE_M20",
            "LIVE_HT",
            "LIVE_M50",
        ]
    )
    active_goal_schedule: List[DynamicGoalCheckpoint] = field(default_factory=list)
    last_score_home: int = 0
    last_score_away: int = 0
    goal_count: int = 0
    current_half: int = 1

    # -------------------------------------------------------------------------
    # Serialization for `matches.tracking_state` JSONB column
    # -------------------------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "completed_checkpoints": list(self.completed_checkpoints),
            "cancelled_checkpoints": list(self.cancelled_checkpoints),
            "pending_baselines": list(self.pending_baselines),
            "active_goal_schedule": [g.to_dict() for g in self.active_goal_schedule],
            "last_score_home": self.last_score_home,
            "last_score_away": self.last_score_away,
            "goal_count": self.goal_count,
            "current_half": self.current_half,
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]], status: str = "scheduled") -> "MatchTrackingState":
        if not data:
            state = cls(status=status)
            return state
        return cls(
            status=str(data.get("status", status)),
            completed_checkpoints=list(data.get("completed_checkpoints", [])),
            cancelled_checkpoints=list(data.get("cancelled_checkpoints", [])),
            pending_baselines=list(
                data.get(
                    "pending_baselines",
                    [
                        "PRE_5H",
                        "PRE_1H",
                        "PRE_30M",
                        "PRE_10M",
                        "LIVE_M1",
                        "LIVE_M10",
                        "LIVE_M20",
                        "LIVE_HT",
                        "LIVE_M50",
                    ],
                )
            ),
            active_goal_schedule=[
                DynamicGoalCheckpoint.from_dict(item)
                for item in data.get("active_goal_schedule", [])
            ],
            last_score_home=int(data.get("last_score_home", 0)),
            last_score_away=int(data.get("last_score_away", 0)),
            goal_count=int(data.get("goal_count", 0)),
            current_half=int(data.get("current_half", 1)),
        )

    # -------------------------------------------------------------------------
    # Helper State Mutators
    # -------------------------------------------------------------------------

    def _cancel_checkpoint(self, tag: str) -> None:
        if tag in self.pending_baselines:
            self.pending_baselines.remove(tag)
        self.active_goal_schedule = [g for g in self.active_goal_schedule if g.tag != tag]
        if tag not in self.completed_checkpoints and tag not in self.cancelled_checkpoints:
            self.cancelled_checkpoints.append(tag)

    def _cancel_active_goal_schedule(self) -> None:
        for item in list(self.active_goal_schedule):
            if item.tag not in self.completed_checkpoints and item.tag not in self.cancelled_checkpoints:
                self.cancelled_checkpoints.append(item.tag)
        self.active_goal_schedule.clear()

    def mark_checkpoint_completed(self, tag: str) -> None:
        """Record that a checkpoint snapshot has been successfully captured."""
        if tag in self.pending_baselines:
            self.pending_baselines.remove(tag)
        self.active_goal_schedule = [g for g in self.active_goal_schedule if g.tag != tag]
        if tag not in self.completed_checkpoints:
            self.completed_checkpoints.append(tag)

    # -------------------------------------------------------------------------
    # Pre-Match Checkpoint Evaluation
    # -------------------------------------------------------------------------

    def get_due_prematch_checkpoints(self, minutes_until_kickoff: float) -> List[str]:
        """
        Return pre-match checkpoint tags that are due given `minutes_until_kickoff`.
        Once kickoff is reached (`minutes_until_kickoff <= 0`), no pre-match checkpoints fire.
        If a match is discovered late (e.g. at H-45m), earlier missed checkpoints (`PRE_5H`, `PRE_1H`)
        are skipped/cancelled and only the nearest current window (`PRE_1H` or `PRE_30M`) is triggered.
        """
        if self.status not in ("scheduled",) or minutes_until_kickoff <= 0:
            return []

        due: List[str] = []
        for tag, threshold_min in PREMATCH_CHECKPOINTS:
            if tag not in self.pending_baselines:
                continue
            if minutes_until_kickoff <= threshold_min:
                due.append(tag)

        # If multiple pre-match checkpoints became due simultaneously (e.g. late discovery),
        # cancel the older ones and trigger only the most recent one (smallest threshold_min).
        if len(due) > 1:
            for older_tag in due[:-1]:
                self._cancel_checkpoint(older_tag)
            return [due[-1]]
        return due

    # -------------------------------------------------------------------------
    # Goal Detection & Dynamic Goal-Trigger Rules (Section 5.B)
    # -------------------------------------------------------------------------

    def on_goal_detected(
        self,
        minute: int,
        new_score_home: int,
        new_score_away: int,
        half: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        Handle score increase (`new_score_home + new_score_away > last_score_home + last_score_away`)
        at match `minute` (T).
        Returns a list of newly detected goal event dicts for `goal_events` table.
        """
        old_total = self.last_score_home + self.last_score_away
        new_total = new_score_home + new_score_away
        if new_total <= old_total:
            return []

        if half is not None:
            self.current_half = half
        elif minute > 45 and self.current_half == 1:
            self.current_half = 2

        home_diff = max(0, new_score_home - self.last_score_home)
        away_diff = max(0, new_score_away - self.last_score_away)

        goal_events: List[Dict[str, Any]] = []
        running_h = self.last_score_home
        running_a = self.last_score_away

        for _ in range(home_diff):
            running_h += 1
            self.goal_count += 1
            goal_events.append(
                {
                    "goal_number": self.goal_count,
                    "scoring_side": "home",
                    "minute_scored": minute,
                    "score_after": f"{running_h}-{running_a}",
                }
            )
        for _ in range(away_diff):
            running_a += 1
            self.goal_count += 1
            goal_events.append(
                {
                    "goal_number": self.goal_count,
                    "scoring_side": "away",
                    "minute_scored": minute,
                    "score_after": f"{running_h}-{running_a}",
                }
            )

        self.last_score_home = new_score_home
        self.last_score_away = new_score_away

        # Apply Section 5.B Goal-Trigger rules for the latest goal number N at minute T
        self._apply_goal_trigger_rules(goal_number=self.goal_count, minute=minute)
        return goal_events

    def _apply_goal_trigger_rules(self, goal_number: int, minute: int) -> None:
        """
        Execute Section 5.B rules when goal `goal_number` occurs at `minute` (T):
        1. Hard Cutoff (T > 50):
           - If an active +10/+15 cycle from an earlier goal (45 < T_prev <= 50) is running,
             cancel all remaining recordings immediately and set status = 'awaiting_ft'.
           - Otherwise ignore the goal completely (no new recordings) and close if > 50.
        2. Goal at T <= 50:
           - Cancel any pending pre-match checkpoints.
           - Cancel any unfinished +10/+15 cycle from a previous goal.
           - If First Half (1 <= T <= 45 and current_half == 1):
             * Cancel remaining First Half baseline checkpoints (LIVE_M1, LIVE_M10, LIVE_M20).
             * Retain LIVE_HT and LIVE_M50.
           - If Early Second Half (45 < T <= 50 or current_half == 2 with T <= 50):
             * Cancel LIVE_M50 baseline checkpoint.
           - Schedule GOAL_{N}_INSTANT (at T), GOAL_{N}_PLUS_10 (at T+10), GOAL_{N}_PLUS_15 (at T+15).
        """
        # Ensure any leftover pre-match tags are cancelled once live
        for pre_tag, _ in PREMATCH_CHECKPOINTS:
            if pre_tag in self.pending_baselines:
                self._cancel_checkpoint(pre_tag)

        # Rule 1: Hard Cutoff T > 50
        if minute > HARD_CUTOFF_MINUTE:
            if self.active_goal_schedule:
                self._cancel_active_goal_schedule()
            for tag in list(self.pending_baselines):
                self._cancel_checkpoint(tag)
            self.status = "awaiting_ft"
            return

        # Rule 3c: Cancel any unfinished cycle from a previous goal (T_new <= 50)
        if self.active_goal_schedule:
            self._cancel_active_goal_schedule()

        # Determine whether goal is in First Half (1 <= T <= 45) or Early Second Half (45 < T <= 50)
        is_first_half_goal = (minute <= 45 and self.current_half == 1)

        if is_first_half_goal:
            # Rule 3a: Cancel remaining First Half baseline checkpoints (LIVE_M1, LIVE_M10, LIVE_M20)
            for tag, _ in FIRST_HALF_LIVE_BASELINES:
                if tag in self.pending_baselines:
                    self._cancel_checkpoint(tag)
            half_created = 1
        else:
            # Rule 3b: Goal in Early Second Half (45 < T <= 50) -> cancel LIVE_M50
            self.current_half = 2
            for tag, _ in FIRST_HALF_LIVE_BASELINES:
                if tag in self.pending_baselines:
                    self._cancel_checkpoint(tag)
            if "LIVE_HT" in self.pending_baselines:
                self._cancel_checkpoint("LIVE_HT")
            if "LIVE_M50" in self.pending_baselines:
                self._cancel_checkpoint("LIVE_M50")
            half_created = 2

        # Schedule GOAL_{N}_INSTANT, GOAL_{N}_PLUS_10, GOAL_{N}_PLUS_15
        self.active_goal_schedule = [
            DynamicGoalCheckpoint(
                tag=f"GOAL_{goal_number}_INSTANT",
                goal_number=goal_number,
                target_minute=minute,
                half_created=half_created,
                is_instant=True,
            ),
            DynamicGoalCheckpoint(
                tag=f"GOAL_{goal_number}_PLUS_10",
                goal_number=goal_number,
                target_minute=minute + 10,
                half_created=half_created,
                is_instant=False,
            ),
            DynamicGoalCheckpoint(
                tag=f"GOAL_{goal_number}_PLUS_15",
                goal_number=goal_number,
                target_minute=minute + 15,
                half_created=half_created,
                is_instant=False,
            ),
        ]

    # -------------------------------------------------------------------------
    # Live Tick Progression & Checkpoint Trigger Evaluation
    # -------------------------------------------------------------------------

    def evaluate_live_tick(
        self,
        match_minute: int,
        score_home: int,
        score_away: int,
        is_halftime: bool = False,
         AutoCompleteDue: bool = False,
    ) -> Tuple[List[str], List[Dict[str, Any]]]:
        """
        Process a live monitoring tick (every 20-30s):
        1. Transitions match status from 'scheduled' to 'live' and cancels unrecorded pre-match tags.
        2. Detects any new goals and applies Goal-Trigger scheduling/cancellation rules.
        3. Handles Halftime boundary:
           - Cancels any remaining First Half `GOAL_{N}_PLUS_10` / `PLUS_15` that spilled into Halftime.
           - Triggers `LIVE_HT` if pending.
        4. Evaluates due baseline checkpoints (`LIVE_M1`, `LIVE_M10`, `LIVE_M20`, `LIVE_M50`)
           and due dynamic goal checkpoints (`GOAL_{N}_INSTANT`, `PLUS_10`, `PLUS_15`).
        5. Applies Hard Cutoff (minute > 50): if no active goal schedule remains and `LIVE_M50`
           is no longer pending, transitions status to `'awaiting_ft'`.

        Returns `(due_checkpoint_tags, newly_detected_goal_events)`.
        """
        if self.status in ("awaiting_ft", "finished", "cancelled"):
            return [], []

        if self.status == "scheduled":
            self.status = "live"

        # Cancel any leftover pre-match checkpoints once match is live
        for pre_tag, _ in PREMATCH_CHECKPOINTS:
            if pre_tag in self.pending_baselines:
                self._cancel_checkpoint(pre_tag)

        if is_halftime:
            self.current_half = 1
        elif match_minute > 45:
            self.current_half = 2

        # 1. Check if a goal occurred on this tick
        half_for_goal = 1 if (match_minute <= 45 and not (self.current_half == 2 and match_minute > 45)) else 2
        goal_events = self.on_goal_detected(
            minute=match_minute,
            new_score_home=score_home,
            new_score_away=score_away,
            half=half_for_goal,
        )

        # If hard cutoff already moved status to awaiting_ft, stop immediately
        if self.status == "awaiting_ft":
            return [], goal_events

        due_tags: List[str] = []

        # 2. Halftime handling (Section 5.B.3.a):
        #    "Jika jadwal T+10 atau T+15 melewati peluit akhir Babak 1, hentikan sisa jadwal gol
        #     Babak 1 tersebut saat memasuki jeda. LIVE_HT tetap dipertahankan dan wajib direkam."
        if is_halftime:
            for item in list(self.active_goal_schedule):
                if item.half_created == 1:
                    if item.tag not in self.completed_checkpoints and item.tag not in self.cancelled_checkpoints:
                        self.cancelled_checkpoints.append(item.tag)
                    self.active_goal_schedule.remove(item)

            # Also cancel any unrecorded First Half baseline checkpoints
            for tag, _ in FIRST_HALF_LIVE_BASELINES:
                if tag in self.pending_baselines:
                    self._cancel_checkpoint(tag)

            if "LIVE_HT" in self.pending_baselines:
                due_tags.append("LIVE_HT")

            if AutoCompleteDue:
                for t in due_tags:
                    self.mark_checkpoint_completed(t)
            return due_tags, goal_events

        # If we entered Second Half (match_minute > 45) without seeing is_halftime=True,
        # still clean up any leftover First-Half-only goal schedules that overflowed > 45
        if self.current_half == 2 or match_minute > 45:
            for item in list(self.active_goal_schedule):
                if item.half_created == 1:
                    if item.tag not in self.completed_checkpoints and item.tag not in self.cancelled_checkpoints:
                        self.cancelled_checkpoints.append(item.tag)
                    self.active_goal_schedule.remove(item)
            for tag, _ in FIRST_HALF_LIVE_BASELINES:
                if tag in self.pending_baselines:
                    self._cancel_checkpoint(tag)
            if "LIVE_HT" in self.pending_baselines:
                self._cancel_checkpoint("LIVE_HT")

        # 3. Check due First-Half Baseline checkpoints (LIVE_M1, LIVE_M10, LIVE_M20)
        if self.current_half == 1 and match_minute <= 45:
            for tag, target_min in FIRST_HALF_LIVE_BASELINES:
                if tag in self.pending_baselines and match_minute >= target_min:
                    due_tags.append(tag)

        # 4. Check due Dynamic Goal checkpoints (GOAL_{N}_INSTANT, PLUS_10, PLUS_15)
        for item in list(self.active_goal_schedule):
            # In 1st half, do not fire if target_minute > 45 (will be cancelled at HT)
            if item.half_created == 1 and item.target_minute > 45 and match_minute > 45:
                continue
            if match_minute >= item.target_minute:
                due_tags.append(item.tag)

        # 5. Check LIVE_M50 baseline checkpoint
        if "LIVE_M50" in self.pending_baselines and match_minute >= 50:
            due_tags.append("LIVE_M50")

        if AutoCompleteDue:
            for t in due_tags:
                self.mark_checkpoint_completed(t)

        # 6. Check Hard Cutoff transition to `awaiting_ft` (Section 5.B.1):
        #    When match_minute > 50 (or == 50 after LIVE_M50 is completed) and no pending
        #    active_goal_schedule or due_tags remain, close odds tracking (`awaiting_ft`).
        remaining_due = [t for t in due_tags if t not in self.completed_checkpoints]
        if (
            match_minute > HARD_CUTOFF_MINUTE
            and not self.active_goal_schedule
            and "LIVE_M50" not in self.pending_baselines
            and not remaining_due
        ):
            self.status = "awaiting_ft"

        return due_tags, goal_events

    def check_and_finalize_cutoff(self, match_minute: int) -> bool:
        """
        Call after completing due checkpoints at `match_minute` to transition to
        `awaiting_ft` if minute >= 50 and no active goal schedule or LIVE_M50 remains.
        """
        if (
            match_minute >= HARD_CUTOFF_MINUTE
            and not self.active_goal_schedule
            and "LIVE_M50" not in self.pending_baselines
            and self.status == "live"
        ):
            if match_minute > HARD_CUTOFF_MINUTE or "LIVE_M50" in self.completed_checkpoints:
                self.status = "awaiting_ft"
                return True
        return False
