"""Daily AI Cost Cap ($5 default), 30% single-run ceiling, and live Context Meter."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from trace24.time_utils import DEFAULT_TIMEZONE, local_date_str, to_iso, utc_now


@dataclass
class BudgetMeterSnapshot:
    """Real-time view of daily AI budget, 30% single-run ceiling, and context usage."""

    date_key: str
    daily_cap_usd: float
    daily_spent_usd: float
    daily_remaining_usd: float
    daily_pct_used: float
    single_run_cap_pct: float
    single_run_cap_usd: float
    current_run_spent_usd: float
    current_run_pct_of_daily: float
    projected_run_cost_usd: float
    projected_run_pct_of_daily: float
    projected_daily_total_usd: float
    projected_daily_pct: float
    context_tokens_used: int
    context_window_limit: int
    context_pct_used: float
    status: str  # ok | warn_single_run_cap | warn_daily_cap | cap_reached
    inform_before_moving: bool
    message: str
    updated_at: str = field(default_factory=lambda: to_iso(utc_now()) or "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "date_key": self.date_key,
            "daily_cap_usd": round(self.daily_cap_usd, 4),
            "daily_spent_usd": round(self.daily_spent_usd, 4),
            "daily_remaining_usd": round(self.daily_remaining_usd, 4),
            "daily_pct_used": round(self.daily_pct_used, 2),
            "single_run_cap_pct": round(self.single_run_cap_pct * 100.0, 1),
            "single_run_cap_usd": round(self.single_run_cap_usd, 4),
            "current_run_spent_usd": round(self.current_run_spent_usd, 4),
            "current_run_pct_of_daily": round(self.current_run_pct_of_daily, 2),
            "projected_run_cost_usd": round(self.projected_run_cost_usd, 4),
            "projected_run_pct_of_daily": round(self.projected_run_pct_of_daily, 2),
            "projected_daily_total_usd": round(self.projected_daily_total_usd, 4),
            "projected_daily_pct": round(self.projected_daily_pct, 2),
            "context_tokens_used": self.context_tokens_used,
            "context_window_limit": self.context_window_limit,
            "context_pct_used": round(self.context_pct_used, 2),
            "status": self.status,
            "inform_before_moving": self.inform_before_moving,
            "message": self.message,
            "updated_at": self.updated_at,
        }


class AIBudgetController:
    """Tracks daily AI cost cap, enforces <=30% single-run ceiling, and surfaces pre-flight warnings."""

    def __init__(self, cfg: dict[str, Any], persistent_store: Any) -> None:
        self.cfg = cfg
        self.store = persistent_store
        ai_cfg = cfg.get("ai", {})
        self.daily_cap_usd = max(0.0, float(ai_cfg.get("daily_cost_cap_usd", 5.00)))
        self.single_run_cap_pct = min(0.30, max(0.01, float(ai_cfg.get("max_single_run_pct_of_daily", 0.30))))
        self.context_window_limit = max(4096, int(ai_cfg.get("context_window_tokens", 128000)))
        self.input_cost_per_1m = max(0.0, float(ai_cfg.get("estimated_input_cost_per_1m_usd", 0.15)))
        self.output_cost_per_1m = max(0.0, float(ai_cfg.get("estimated_output_cost_per_1m_usd", 0.60)))
        self.tz_name = str(cfg.get("timezone", DEFAULT_TIMEZONE))
        self.current_run_spent_usd = 0.0
        self.current_run_tokens = 0

    def today_key(self, now: datetime | None = None) -> str:
        return local_date_str(now=now, tz_name=self.tz_name)

    def estimate_tokens(self, text: str) -> int:
        """Conservative token estimate (~3.8 chars/token)."""
        if not text:
            return 0
        return max(1, int(len(text) / 3.8) + 1)

    def estimate_call_cost_usd(self, input_tokens: int, output_tokens: int, is_zero_cost_provider: bool = False) -> float:
        if is_zero_cost_provider:
            return 0.0
        return (input_tokens / 1_000_000.0) * self.input_cost_per_1m + (
            output_tokens / 1_000_000.0
        ) * self.output_cost_per_1m

    def estimate_pipeline_run(
        self,
        candidate_count: int,
        avg_input_tokens_per_candidate: int = 2400,
        avg_output_tokens_per_candidate: int = 750,
        analysts_per_candidate: int = 3,
        is_zero_cost_provider: bool = False,
    ) -> dict[str, Any]:
        """Estimate total tokens and USD cost for analyzing `candidate_count` candidates."""
        total_in = candidate_count * analysts_per_candidate * avg_input_tokens_per_candidate
        total_out = candidate_count * analysts_per_candidate * avg_output_tokens_per_candidate
        est_cost = self.estimate_call_cost_usd(total_in, total_out, is_zero_cost_provider=is_zero_cost_provider)
        return {
            "candidate_count": candidate_count,
            "analysts_per_candidate": analysts_per_candidate,
            "estimated_input_tokens": total_in,
            "estimated_output_tokens": total_out,
            "estimated_total_tokens": total_in + total_out,
            "estimated_cost_usd": round(est_cost, 6),
        }

    def get_daily_spent_usd(self, now: datetime | None = None) -> float:
        return float(self.store.get_daily_ai_spend(self.today_key(now=now)))

    def preflight_check(
        self,
        projected_run_cost_usd: float,
        projected_context_tokens: int = 0,
        now: datetime | None = None,
    ) -> BudgetMeterSnapshot:
        """Evaluate whether a run can proceed safely or must inform the owner before moving."""
        day_key = self.today_key(now=now)
        daily_spent = self.get_daily_spent_usd(now=now)
        daily_cap = self.daily_cap_usd
        single_run_cap = daily_cap * self.single_run_cap_pct

        remaining = max(0.0, daily_cap - daily_spent)
        projected_daily_total = daily_spent + projected_run_cost_usd

        if daily_cap > 0:
            daily_pct = (daily_spent / daily_cap) * 100.0
            run_pct = (self.current_run_spent_usd / daily_cap) * 100.0
            proj_run_pct = (projected_run_cost_usd / daily_cap) * 100.0
            proj_daily_pct = (projected_daily_total / daily_cap) * 100.0
        else:
            daily_pct = 0.0 if daily_spent == 0 else 100.0
            run_pct = 0.0
            proj_run_pct = 0.0 if projected_run_cost_usd == 0 else 100.0
            proj_daily_pct = 0.0 if projected_daily_total == 0 else 100.0

        ctx_used = max(self.current_run_tokens, projected_context_tokens)
        ctx_pct = min(100.0, (ctx_used / self.context_window_limit) * 100.0)

        # Determine gate status & inform-before-moving flag
        if daily_cap > 0 and daily_spent >= daily_cap and projected_run_cost_usd > 0:
            status = "cap_reached"
            inform = True
            msg = (
                f"Daily AI cost cap reached (${daily_spent:.4f} / ${daily_cap:.2f}). "
                "Stopping before AI step; confirm override or use deterministic screening."
            )
        elif daily_cap == 0 and projected_run_cost_usd > 0:
            status = "cap_reached"
            inform = True
            msg = (
                f"Daily AI cost cap is $0.00 but run projects ${projected_run_cost_usd:.4f}. "
                "Inform owner before moving or switch to zero-cost local/deterministic provider."
            )
        elif daily_cap > 0 and projected_daily_total > daily_cap:
            status = "warn_daily_cap"
            inform = True
            msg = (
                f"Projected run (${projected_run_cost_usd:.4f}) would exceed the daily AI cost cap "
                f"(${projected_daily_total:.4f} > ${daily_cap:.2f}; remaining ${remaining:.4f}). "
                "Inform owner before proceeding."
            )
        elif daily_cap > 0 and projected_run_cost_usd > single_run_cap:
            status = "warn_single_run_cap"
            inform = True
            msg = (
                f"Projected run (${projected_run_cost_usd:.4f} = {proj_run_pct:.1f}% of daily cap) "
                f"exceeds the 30% single-run ceiling (${single_run_cap:.2f}). "
                "Reduce candidate count or confirm before proceeding."
            )
        else:
            status = "ok"
            inform = False
            msg = (
                f"Within budget: projected run ${projected_run_cost_usd:.4f} "
                f"({proj_run_pct:.1f}% of ${daily_cap:.2f} daily cap; single-run ceiling 30% = ${single_run_cap:.2f})."
            )

        return BudgetMeterSnapshot(
            date_key=day_key,
            daily_cap_usd=daily_cap,
            daily_spent_usd=daily_spent,
            daily_remaining_usd=remaining,
            daily_pct_used=daily_pct,
            single_run_cap_pct=self.single_run_cap_pct,
            single_run_cap_usd=single_run_cap,
            current_run_spent_usd=self.current_run_spent_usd,
            current_run_pct_of_daily=run_pct,
            projected_run_cost_usd=projected_run_cost_usd,
            projected_run_pct_of_daily=proj_run_pct,
            projected_daily_total_usd=projected_daily_total,
            projected_daily_pct=proj_daily_pct,
            context_tokens_used=ctx_used,
            context_window_limit=self.context_window_limit,
            context_pct_used=ctx_pct,
            status=status,
            inform_before_moving=inform,
            message=msg,
        )

    def can_spend_incremental(self, next_call_cost_usd: float, now: datetime | None = None) -> tuple[bool, BudgetMeterSnapshot]:
        """Mid-run guard: stop immediately before any call that breaches daily cap or 30% run cap."""
        projected_run = self.current_run_spent_usd + next_call_cost_usd
        snap = self.preflight_check(
            projected_run_cost_usd=projected_run,
            projected_context_tokens=self.current_run_tokens,
            now=now,
        )
        # Check cumulative daily with incremental delta (since current_run_spent is already logged in store)
        daily_spent = self.get_daily_spent_usd(now=now)
        single_run_cap = self.daily_cap_usd * self.single_run_cap_pct
        if next_call_cost_usd > 0:
            if daily_spent + next_call_cost_usd > self.daily_cap_usd:
                snap.status = "cap_reached"
                snap.inform_before_moving = True
                snap.message = (
                    f"Mid-run stop: next AI call (${next_call_cost_usd:.4f}) would breach daily cap "
                    f"(${daily_spent:.4f} / ${self.daily_cap_usd:.2f})."
                )
                return False, snap
            if self.current_run_spent_usd + next_call_cost_usd > single_run_cap:
                snap.status = "warn_single_run_cap"
                snap.inform_before_moving = True
                snap.message = (
                    f"Mid-run stop: run spend (${self.current_run_spent_usd + next_call_cost_usd:.4f}) "
                    f"would exceed 30% single-run ceiling (${single_run_cap:.2f})."
                )
                return False, snap
        return True, snap

    def record_usage(
        self,
        provider: str,
        model: str,
        analyst_role: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        now: datetime | None = None,
    ) -> BudgetMeterSnapshot:
        """Persist non-market AI spend entry (counts & cost only) and return updated meter."""
        day_key = self.today_key(now=now)
        self.current_run_spent_usd += cost_usd
        self.current_run_tokens += input_tokens + output_tokens
        self.store.record_ai_usage(
            date_key=day_key,
            provider=provider,
            model=model,
            analyst_role=analyst_role,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            recorded_at=to_iso(now or utc_now()) or "",
        )
        return self.preflight_check(
            projected_run_cost_usd=self.current_run_spent_usd,
            projected_context_tokens=self.current_run_tokens,
            now=now,
        )
