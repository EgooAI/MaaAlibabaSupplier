import random
from threading import Event

import pytest

from backend.app.api.envelope import AppError
from backend.app.shared.backend import customer_sweep_service as service_module
from backend.app.shared.backend.account_context import AccountContext
from backend.app.shared.backend.customer_sweep_service import (
    CUSTOMER_SWEEP_ACTIVE_WINDOW_S,
    CUSTOMER_SWEEP_DWELL_S,
    CUSTOMER_SWEEP_HALF_LIFE_S,
    CUSTOMER_SWEEP_MAX_INTERVAL_S,
    CUSTOMER_SWEEP_MAX_TARGETS_PER_GROUP,
    CUSTOMER_SWEEP_MIN_INTERVAL_S,
    CUSTOMER_SWEEP_RETRY_S,
    CustomerCandidate,
    CustomerSweepService,
    CustomerTarget,
    customer_quality_score_is_calculable,
    is_idle,
    outbox_busy,
    resolve_target,
    run_targets,
    sample_candidates,
    sample_candidate_groups,
    select_candidates,
)
from backend.app.shared.backend.im_chat_db import ContactConv, MessageRow
from backend.app.shared.crm.sync import CRMAdapter
from backend.app.shared.mitm.pool import SelfInfo, UserInfo

SELF = "10001"
NOW = 1_760_000_000
DAY = 24 * 60 * 60


def _row(mid: str, sender: str, created_at: float) -> MessageRow:
    return MessageRow(
        table_name="msg_table", cid=f"{SELF}-contact", mid=mid, sender_id=sender,
        created_at=created_at, user_content_type=0, content_label=f"message {mid}",
        content=b"{}",
    )


def _conv(contact: str, messages: list[MessageRow]) -> ContactConv:
    return ContactConv(
        contact_ali_id=contact, messages=messages,
        last_created_at=messages[-1].created_at, last_content_label="",
    )


def _adapter(tmp_path, conversations: list[ContactConv]) -> CRMAdapter:
    adapter = CRMAdapter(database_path=tmp_path / "crm.sqlite")
    adapter.sync_conversations(conversations, SelfInfo(ali_id=SELF, login_id="seller"))
    return adapter


def test_select_candidates_keeps_the_latest_message_per_seller_conversation(tmp_path):
    adapter = _adapter(tmp_path, [
        _conv("20002", [_row("m1", "20002@icbu", NOW - 100), _row("m2", "20002@icbu", NOW - 50)]),
        _conv("30003", [_row("m3", "30003@icbu", NOW - 200)]),
    ])
    try:
        candidates = select_candidates(adapter, SELF, now=NOW)
        assert [(item.contact_ali_id, item.last_created_at) for item in candidates] == [
            ("30003", pytest.approx(NOW - 200)),
            ("20002", pytest.approx(NOW - 50)),
        ]
        assert select_candidates(adapter, "99999", now=NOW) == []
    finally:
        adapter.engine.dispose()


def test_select_candidates_keeps_the_year_boundary_and_classifies_quality_data(tmp_path):
    adapter = _adapter(tmp_path, [
        _conv("20002", [_row("m1", "20002@icbu", NOW - DAY)]),
        _conv("30003", [_row("m2", "30003@icbu", NOW - 2 * DAY)]),
        _conv("40004", [_row("m3", "40004@icbu", NOW - 3 * DAY)]),
        _conv("50005", [_row("m4", "50005@icbu", NOW - CUSTOMER_SWEEP_ACTIVE_WINDOW_S)]),
        _conv("60006", [_row("m5", "60006@icbu", NOW - CUSTOMER_SWEEP_ACTIVE_WINDOW_S - 1)]),
    ])
    adapter.upsert_user_info(UserInfo(ali_id="20002", product_view_count=1))
    adapter.upsert_user_info(UserInfo(ali_id="40004", replied_inquiry_count=12))
    adapter.upsert_user_info(UserInfo(ali_id="60006", valid_rfq_count=1))
    try:
        candidates = select_candidates(adapter, SELF, now=NOW)
        assert [(item.contact_ali_id, item.quality_score_calculable) for item in candidates] == [
            ("50005", False),
            ("40004", False),
            ("30003", False),
            ("20002", True),
        ]
    finally:
        adapter.engine.dispose()


@pytest.mark.parametrize("field", [
    "product_view_count", "valid_inquiry_count", "valid_rfq_count",
    "login_days", "spam_inquiry_count", "blacklisted_count",
])
def test_quality_data_needs_one_positive_scoring_field(field):
    assert customer_quality_score_is_calculable(UserInfo(**{field: 1}))
    assert not customer_quality_score_is_calculable(UserInfo())


def test_quality_data_treats_insufficient_data_like_the_customer_quality_index():
    assert not customer_quality_score_is_calculable(None)
    # A clamped zero score is still a score; only out-of-range counts lack data.
    assert not customer_quality_score_is_calculable(UserInfo(replied_inquiry_count=12))
    assert customer_quality_score_is_calculable(UserInfo(spam_inquiry_count=10_000))
    assert not customer_quality_score_is_calculable(UserInfo(product_view_count=-1))
    assert customer_quality_score_is_calculable(UserInfo(login_days=2**53 - 1))
    assert not customer_quality_score_is_calculable(UserInfo(login_days=2**53))


def test_sample_candidates_prefers_recent_contacts_and_respects_the_cap():
    candidates = [
        CustomerCandidate(1, "old", NOW - 60 * DAY, False),
        CustomerCandidate(2, "mid", NOW - 7 * DAY, False),
        CustomerCandidate(3, "new", NOW, False),
        CustomerCandidate(4, "newer", NOW + 10, False),
    ]
    rng = random.Random(7)
    counts = {item.sid: 0 for item in candidates}
    for _ in range(2000):
        counts[sample_candidates(candidates, 1, rng=rng, now=NOW)[0].sid] += 1
    assert counts[3] > counts[2] > counts[1]

    picked = sample_candidates(candidates, 3, rng=random.Random(1), now=NOW)
    assert len(picked) == 3
    assert len({item.sid for item in picked}) == 3


def test_sample_candidates_never_returns_more_than_the_available_contacts():
    candidates = [CustomerCandidate(1, "only", NOW, False)]
    assert sample_candidates(candidates, 3, rng=random.Random(1), now=NOW) == candidates
    assert sample_candidates([], 3, rng=random.Random(1), now=NOW) == []


def test_sample_candidate_groups_applies_each_cap_without_filling_from_the_other_group():
    candidates = [
        CustomerCandidate(index, str(index), NOW - index * DAY, index % 2 == 0)
        for index in range(1, 9)
    ]
    picked = sample_candidate_groups(candidates, rng=random.Random(3), now=NOW)
    assert len(picked) == 6
    assert sum(candidate.quality_score_calculable for candidate in picked) == 3
    assert len({candidate.sid for candidate in picked}) == 6

    smaller_group = [
        CustomerCandidate(20, "20", NOW, True),
        CustomerCandidate(21, "21", NOW, True),
        *[CustomerCandidate(index, str(index), NOW, False) for index in range(30, 35)],
    ]
    picked = sample_candidate_groups(smaller_group, rng=random.Random(4), now=NOW)
    assert len(picked) == 5
    assert sum(candidate.quality_score_calculable for candidate in picked) == 2


def test_resolve_target_requires_a_searchable_login_id_of_the_current_seller(tmp_path):
    adapter = _adapter(tmp_path, [
        _conv("20002", [_row("m1", "20002@icbu", NOW)]),
        _conv("30003", [_row("m2", "30003@icbu", NOW)]),
    ])
    adapter.upsert_user_info(UserInfo(ali_id="20002", login_id=" buyer-login "))
    try:
        by_contact = {item.contact_ali_id: item for item in select_candidates(adapter, SELF, now=NOW)}
        assert resolve_target(adapter, SELF, by_contact["20002"]) == CustomerTarget(
            by_contact["20002"].sid, "20002", "buyer-login")
        assert resolve_target(adapter, SELF, by_contact["30003"]) is None
        assert resolve_target(adapter, "99999", by_contact["20002"]) is None
        assert resolve_target(adapter, SELF, CustomerCandidate(999, "20002", NOW, False)) is None
    finally:
        adapter.engine.dispose()


def test_run_targets_waits_between_targets_and_stops_before_the_next_one():
    targets = [CustomerTarget(1, "20002", "login-a"), CustomerTarget(2, "30003", "login-b")]
    calls: list[str] = []
    sleeps: list[float] = []

    outcomes = run_targets(
        targets,
        navigate=lambda ref: (calls.append(ref) is None, ""),
        sleep=sleeps.append,
        dwell=CUSTOMER_SWEEP_DWELL_S,
    )

    assert calls == ["login-a", "login-b"]
    assert sleeps == [CUSTOMER_SWEEP_DWELL_S]
    assert [outcome.navigated for outcome in outcomes] == [True, True]

    stop = Event()
    calls.clear()
    run_targets(
        targets,
        navigate=lambda ref: (calls.append(ref) is None, ""),
        sleep=lambda seconds: stop.set(),
        stop=stop,
    )
    assert calls == ["login-a"]


def test_outbox_busy_reads_pending_scope():
    context = AccountContext(self_ali_id="10001", data_dir="D:/data", epoch="e")

    class _Store:
        def __init__(self, rows):
            self.rows = rows

        def list_pending(self, *, seller, data_dir):
            assert (seller, data_dir) == ("10001", "D:/data")
            return self.rows

    assert outbox_busy(context, store=_Store([])) is False
    assert outbox_busy(context, store=_Store([{"id": "t1"}])) is True


def test_idle_requires_an_empty_outbox_and_gui_queue(monkeypatch):
    context = AccountContext("seller", "D:/data", "epoch")
    monkeypatch.setattr(service_module, "outbox_busy", lambda _: False)
    monkeypatch.setattr(
        service_module.TaskQueue, "observations",
        staticmethod(lambda name="maafw": {"pending": 0, "current_started": None}),
    )
    monkeypatch.setattr(service_module.gui_session, "observe_gui_activity", lambda _: None)

    assert is_idle(context)
    monkeypatch.setattr(service_module, "outbox_busy", lambda _: True)
    assert not is_idle(context)
    monkeypatch.setattr(service_module, "outbox_busy", lambda _: False)
    monkeypatch.setattr(
        service_module.TaskQueue, "observations",
        staticmethod(lambda name="maafw": {"pending": 1, "current_started": None}),
    )
    assert not is_idle(context)
    monkeypatch.setattr(
        service_module.TaskQueue, "observations",
        staticmethod(lambda name="maafw": {"pending": 0, "current_started": 1.0}),
    )
    assert not is_idle(context)
    monkeypatch.setattr(
        service_module.TaskQueue, "observations",
        staticmethod(lambda name="maafw": {"pending": 0, "current_started": None}),
    )
    monkeypatch.setattr(service_module.gui_session, "observe_gui_activity", lambda _: "goto-contact")
    assert not is_idle(context)


def test_sweep_skips_without_account_or_idle_time(monkeypatch):
    service = CustomerSweepService(clock=lambda: 100.0)
    monkeypatch.setattr(
        service_module, "CRMAdapter",
        lambda: pytest.fail("no database work without a selected idle account"),
    )

    monkeypatch.setattr(service_module, "get_account_context", lambda: AccountContext("", "", "epoch"))
    assert service._sweep_once() == CUSTOMER_SWEEP_RETRY_S

    monkeypatch.setattr(service_module, "get_account_context", lambda: AccountContext("seller", "D:/data", "epoch"))
    monkeypatch.setattr(service_module, "is_idle", lambda _: False)
    assert service._sweep_once() == CUSTOMER_SWEEP_RETRY_S


def test_sweep_navigates_selected_targets_without_checking_results(monkeypatch):
    service = CustomerSweepService(clock=lambda: 100.0, rng=random.Random(1))
    context = AccountContext("seller", "D:/data", "epoch")
    candidates = [CustomerCandidate(1, "20002", 90.0, False)]
    target = CustomerTarget(1, "20002", "buyer-login")
    calls: list[str] = []

    class _Adapter:
        engine = type("Engine", (), {"dispose": lambda self: None})()

    monkeypatch.setattr(service_module, "get_account_context", lambda: context)
    monkeypatch.setattr(service_module, "is_idle", lambda _: True)
    monkeypatch.setattr(service_module, "CRMAdapter", _Adapter)
    monkeypatch.setattr(service_module, "select_candidates", lambda *args, **kwargs: candidates)
    monkeypatch.setattr(service_module, "resolve_target", lambda *args: target)
    monkeypatch.setattr(service_module.gui_session, "capture_gui_session", lambda epoch: "token")
    monkeypatch.setattr(
        service_module.gui_session, "run_guarded",
        lambda token, fn, **kwargs: fn(),
    )
    monkeypatch.setattr(
        service_module.maafw_runner, "goto_contact",
        lambda ref: (calls.append(ref) is None, ""),
    )

    delay = service._sweep_once()

    assert calls == ["buyer-login"]
    assert CUSTOMER_SWEEP_MIN_INTERVAL_S <= delay <= CUSTOMER_SWEEP_MAX_INTERVAL_S
    state = service.observation()
    assert (state["targets"], state["visited"]) == (1, 1)
    assert state["last_run_at"] == 100.0


def test_sweep_retries_after_gui_unavailable(monkeypatch):
    service = CustomerSweepService(clock=lambda: 100.0)
    context = AccountContext("seller", "D:/data", "epoch")
    candidates = [CustomerCandidate(1, "20002", 90.0, False)]
    target = CustomerTarget(1, "20002", "buyer-login")

    class _Adapter:
        engine = type("Engine", (), {"dispose": lambda self: None})()

    monkeypatch.setattr(service_module, "get_account_context", lambda: context)
    monkeypatch.setattr(service_module, "is_idle", lambda _: True)
    monkeypatch.setattr(service_module, "CRMAdapter", _Adapter)
    monkeypatch.setattr(service_module, "select_candidates", lambda *args, **kwargs: candidates)
    monkeypatch.setattr(service_module, "resolve_target", lambda *args: target)

    def _offline(epoch):
        raise AppError("client offline", status_code=503)

    monkeypatch.setattr(service_module.gui_session, "capture_gui_session", _offline)

    assert service._sweep_once() == CUSTOMER_SWEEP_RETRY_S
    state = service.observation()
    assert state["targets"] == 1 and state["visited"] == 0
    assert state["last_error"] == "client offline"


def test_run_once_reports_a_failed_round_and_keeps_it_retryable(monkeypatch):
    service = CustomerSweepService()
    monkeypatch.setattr(service, "_sweep_once", lambda: (_ for _ in ()).throw(OSError("selection failed")))

    assert service._run_once() == CUSTOMER_SWEEP_RETRY_S
    state = service.observation()
    assert state["last_error"] == "sweep_failed"
    assert state["completed_iterations"] == 1


def test_start_schedules_the_first_round_and_stops_cleanly(monkeypatch):
    from backend.app.background import BackgroundRuntime

    runtime = BackgroundRuntime()
    entered = Event()
    monkeypatch.setattr(service_module, "get_background_runtime", lambda: runtime)
    monkeypatch.setattr(service_module, "CUSTOMER_SWEEP_INITIAL_DELAY_S", 0.0)
    service = CustomerSweepService()
    monkeypatch.setattr(service, "_run_once", lambda: entered.set() or 1800.0)

    service.start()
    try:
        assert entered.wait(2)
    finally:
        service.stop()

    state = service.observation()
    assert not state["alive"] and state["phase"] == "stopped"
    runtime.shutdown()
