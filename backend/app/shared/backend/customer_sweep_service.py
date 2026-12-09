"""Periodically visit active customers through the client's contact search.

The sweep only selects conversations and navigates to them. It never checks
whether the client refreshed card details or any other data. Newer
conversations are sampled more often than older ones.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from threading import Event, RLock

from loguru import logger
from sqlalchemy import func
from sqlmodel import Session, select

from backend.app.api.envelope import AppError
from backend.app.background import get_background_runtime
from backend.app.shared.backend import gui_session, maafw_runner
from backend.app.shared.backend.account_context import AccountContext, get_account_context
from backend.app.shared.crm.identities import session_key_prefix
from backend.app.shared.crm.sdk import Message, SessionMeta
from backend.app.shared.crm.sync import CRMAdapter
from backend.app.shared.utils.crm_time import coerce_epoch
from backend.app.shared.utils.log_context import log_event
from backend.app.task_queue import DEFAULT_QUEUE_NAME, TaskQueue

CUSTOMER_SWEEP_MAX_TARGETS = 3
CUSTOMER_SWEEP_HALF_LIFE_S = 7 * 24 * 60 * 60
CUSTOMER_SWEEP_DWELL_S = 10.0
CUSTOMER_SWEEP_MIN_INTERVAL_S = 30 * 60
CUSTOMER_SWEEP_MAX_INTERVAL_S = 90 * 60
CUSTOMER_SWEEP_RETRY_S = 10 * 60
CUSTOMER_SWEEP_INITIAL_DELAY_S = 60.0


@dataclass(frozen=True)
class CustomerCandidate:
    sid: int
    contact_ali_id: str
    last_created_at: float


@dataclass(frozen=True)
class CustomerTarget:
    sid: int
    contact_ali_id: str
    login_id: str


@dataclass(frozen=True)
class TargetOutcome:
    target: CustomerTarget
    navigated: bool


def select_candidates(adapter: CRMAdapter, self_ali_id: str) -> list[CustomerCandidate]:
    """Return seller conversations with their latest message timestamp."""
    prefix = session_key_prefix(self_ali_id)
    with Session(adapter.engine) as session:
        latest = {
            sid: coerce_epoch(created_at)
            for sid, created_at in session.exec(
                select(Message.sid, func.max(Message.created_at)).group_by(Message.sid)
            ).all()
        }
        metas = session.exec(select(SessionMeta)).all()
    candidates = [
        CustomerCandidate(meta.sid, str(meta.key)[len(prefix):], latest[meta.sid])
        for meta in metas
        if meta.sid is not None
        and str(meta.key or "").startswith(prefix)
        and latest.get(meta.sid, 0.0) > 0
    ]
    candidates.sort(key=lambda candidate: (candidate.last_created_at, candidate.sid))
    return candidates


def sample_candidates(
    candidates: Sequence[CustomerCandidate],
    limit: int,
    *,
    rng: random.Random,
    now: float,
    half_life_s: float = CUSTOMER_SWEEP_HALF_LIFE_S,
) -> list[CustomerCandidate]:
    """Weighted sampling without replacement; recent contacts weigh more."""
    remaining = list(candidates)
    weights = [
        0.5 ** (max(0.0, now - candidate.last_created_at) / half_life_s)
        for candidate in remaining
    ]
    picked: list[CustomerCandidate] = []
    for _ in range(min(limit, len(remaining))):
        point = rng.random() * sum(weights)
        for index, weight in enumerate(weights):
            point -= weight
            if point <= 0:
                picked.append(remaining.pop(index))
                weights.pop(index)
                break
        else:
            picked.append(remaining.pop())
            weights.pop()
    return picked


def resolve_target(
    adapter: CRMAdapter, self_ali_id: str, candidate: CustomerCandidate,
) -> CustomerTarget | None:
    conversation = adapter.get_conversation_detail(self_ali_id, candidate.sid)
    if conversation is None:
        return None
    user = adapter.get_conversation_user_info(conversation)
    login_id = (user.login_id if user and user.login_id else "").strip()
    if not login_id:
        return None
    return CustomerTarget(candidate.sid, candidate.contact_ali_id, login_id)


def run_targets(
    targets: Sequence[CustomerTarget],
    *,
    navigate: Callable[[str], tuple[bool, str]],
    sleep: Callable[[float], None],
    dwell: float = CUSTOMER_SWEEP_DWELL_S,
    stop: Event | None = None,
) -> list[TargetOutcome]:
    outcomes: list[TargetOutcome] = []
    for index, target in enumerate(targets):
        if stop is not None and stop.is_set():
            break
        if index:
            sleep(dwell)
            if stop is not None and stop.is_set():
                break
        ok, _ = navigate(target.login_id)
        outcomes.append(TargetOutcome(target, bool(ok)))
    return outcomes


def outbox_busy(context: AccountContext, *, store=None) -> bool:
    if store is None:
        from backend.app.shared.backend.outbox_service import get_outbox_service

        store = get_outbox_service().store
    return bool(store.list_pending(seller=context.self_ali_id, data_dir=context.data_dir))


def is_idle(context: AccountContext) -> bool:
    if not context.self_ali_id or not context.data_dir:
        return False
    if outbox_busy(context):
        return False
    queue = TaskQueue.observations(DEFAULT_QUEUE_NAME)
    if queue["pending"] or queue["current_started"] is not None:
        return False
    if gui_session.observe_gui_activity(context) is not None:
        return False
    return True


class CustomerSweepService:
    """Runs a low-volume, weighted customer visit round on a background timer."""

    def __init__(
        self, *, clock: Callable[[], float] = time.time, rng: random.Random | None = None,
    ) -> None:
        self._clock = clock
        self._rng = rng or random.Random()
        self._stop = Event()
        self._lifecycle_lock = RLock()
        self._thread = None
        self._observation_lock = RLock()
        self._observation = {
            "context": None,
            "started_at": None, "heartbeat_at": None, "last_progress_at": None, "last_run_at": None,
            "phase": "not_started", "phase_started_at": None,
            "completed_iterations": 0, "last_error": None,
            "targets": None, "visited": None,
        }

    def _observe(self, phase, **changes):
        with self._observation_lock:
            now = self._clock()
            if phase != self._observation["phase"]:
                self._observation.update(phase=phase, phase_started_at=now)
            self._observation.update(heartbeat_at=now, **changes)

    def observation(self):
        with self._observation_lock:
            state = dict(self._observation)
        now = self._clock()
        return {
            **state, "started": state["started_at"] is not None,
            "alive": self._thread is not None and self._thread.is_alive(),
            "stopping": self._stop.is_set(), "observed_at": now,
            "phase_age_s": max(0, now - state["phase_started_at"]) if state["phase_started_at"] is not None else None,
            "progress_unit": "sweep_rounds",
        }

    def start(self) -> CustomerSweepService:
        with self._lifecycle_lock:
            if self._thread is not None:
                if self._stop.is_set():
                    raise RuntimeError("Customer sweep service is stopping")
                return self
            runtime = get_background_runtime()
            name = f"customer-sweep-{id(self):x}"
            self._thread = runtime.schedule(
                name, self._run_once, interval=CUSTOMER_SWEEP_MIN_INTERVAL_S,
                delay=CUSTOMER_SWEEP_INITIAL_DELAY_S,
            )
            self._stop = self._thread.stop_event
            runtime.on_shutdown(name, self.stop, priority=40)
            self._observe("idle", started_at=self._clock(), last_error=None)
            self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        with self._lifecycle_lock:
            if self._thread is None:
                return
            self._thread.stop(timeout)
            self._thread = None
            self._observe("stopped")

    def _run_once(self) -> float:
        try:
            return self._sweep_once()
        except Exception:
            logger.exception("Customer sweep iteration failed")
            self._observe("idle", last_error="sweep_failed")
            return CUSTOMER_SWEEP_RETRY_S
        finally:
            with self._observation_lock:
                self._observation["completed_iterations"] += 1

    def _sweep_once(self) -> float:
        context = get_account_context()
        if not context.self_ali_id or not context.data_dir:
            log_event("customer.sweep_skipped", reason="no_account")
            self._observe("idle")
            return CUSTOMER_SWEEP_RETRY_S
        if not is_idle(context):
            log_event("customer.sweep_skipped", reason="busy")
            self._observe("idle")
            return CUSTOMER_SWEEP_RETRY_S
        self._observe("selecting", context=context.to_dict(), last_error=None,
                      targets=None, visited=0)
        adapter = CRMAdapter()
        try:
            candidates = select_candidates(adapter, context.self_ali_id)
            targets = [
                target
                for candidate in sample_candidates(
                    candidates, CUSTOMER_SWEEP_MAX_TARGETS, rng=self._rng, now=self._clock(),
                )
                if (target := resolve_target(adapter, context.self_ali_id, candidate)) is not None
            ]
        finally:
            adapter.engine.dispose()
        self._observe("selecting", targets=len(targets))
        log_event("customer.sweep_selected", targets=len(targets))
        if not targets:
            now = self._clock()
            self._observe("idle", last_progress_at=now, last_run_at=now, targets=0, visited=0)
            log_event("customer.sweep_done", targets=0, visited=0)
            return self._next_delay()
        try:
            token = gui_session.capture_gui_session(context.epoch)
        except AppError as exc:
            log_event("customer.sweep_skipped", reason="gui_unavailable")
            self._observe("idle", last_error=str(exc), targets=len(targets), visited=0)
            return CUSTOMER_SWEEP_RETRY_S
        self._observe("sweeping", last_error=None, targets=len(targets), visited=0)
        outcomes = run_targets(
            targets,
            navigate=lambda login_id: gui_session.run_guarded(
                token,
                lambda: maafw_runner.goto_contact(login_id),
                activity="goto-contact",
            ),
            sleep=self._stop.wait,
            stop=self._stop,
        )
        for outcome in outcomes:
            log_event("customer.sweep_target", sid=outcome.target.sid,
                      navigated=outcome.navigated)
        now = self._clock()
        self._observe("idle", last_progress_at=now, last_run_at=now, last_error=None,
                      targets=len(targets), visited=len(outcomes))
        log_event("customer.sweep_done", targets=len(targets), visited=len(outcomes))
        return self._next_delay()

    def _next_delay(self) -> float:
        return self._rng.uniform(CUSTOMER_SWEEP_MIN_INTERVAL_S, CUSTOMER_SWEEP_MAX_INTERVAL_S)


_service: CustomerSweepService | None = None
_service_lock = RLock()


def observe_customer_sweep():
    service = _service
    return service.observation() if service is not None else None


def get_customer_sweep_service() -> CustomerSweepService:
    global _service
    with _service_lock:
        if _service is None:
            _service = CustomerSweepService()
        return _service


def start_customer_sweep_service() -> CustomerSweepService:
    return get_customer_sweep_service().start()


def stop_customer_sweep_service(timeout: float = 5.0) -> None:
    global _service
    with _service_lock:
        if _service is not None:
            _service.stop(timeout)
            _service = None
