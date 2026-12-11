from concurrent.futures import ThreadPoolExecutor
from threading import get_ident

import pytest

from backend.app.api.envelope import AppError
from backend.app.shared.backend import account_context, gui_session, maafw_runner as runner
from backend.tests.test_maafw_runner import connected_token, native_pipeline, sdk


# Do not add tests that only check mock returns or template self-matching, or
# duplicate the submission/wait failure matrices in test_maafw_runner.py.
# Native tests must protect concrete guard or input-action contracts.


def test_account_guard_covers_navigation_input_and_send(sdk):

    def send():
        assert runner.goto_contact("buyer")[0]
        with ThreadPoolExecutor(max_workers=1) as executor:
            def switch():
                with pytest.raises(AppError):
                    with account_context.changing_account():
                        pytest.fail("Navigation must not release the account guard before input")
            executor.submit(switch).result(timeout=2)
        assert runner.chat_input("submitted text")[0]
        return runner.wait_send(runner.submit_send())

    assert gui_session.run_guarded(connected_token(), send)[0]
    assert [entry for entry, _ in sdk.calls] == ["ContactSearch", "ChatInput", "ChatInput_SendOnly"]
    assert sdk.calls[1][1]["ChatInput_PasteText"]["next"] == []


@pytest.fixture
def native_binding(sdk, native_pipeline, monkeypatch):
    token = connected_token()
    monkeypatch.setattr(runner, "_tasker", native_pipeline.tasker)
    monkeypatch.setattr(runner, "_resource", native_pipeline.resource)
    return token, native_pipeline


def test_native_paste_callback_retains_outer_guard_without_reacquiring_locks(native_binding, monkeypatch):
    from backend.app.shared.backend import paste_text_action

    token, native = native_binding
    pixels = native.templates["Chat/v2609/按钮_发送_可用.png"]
    height, width = pixels.shape[:2]
    native.controller.frame[620:620 + height, 650:650 + width] = pixels
    caller = get_ident()
    copied = []

    def paste(hwnd, text, content_format="text"):
        assert get_ident() != caller
        assert hwnd == 42
        for lock in (account_context.account_lock, runner._run_lock):
            acquired = lock.acquire(blocking=False)
            if acquired:
                lock.release()
            assert not acquired
        copied.append(text)

    monkeypatch.setattr(paste_text_action, "replace_text", paste)
    assert gui_session.run_guarded(token, lambda: runner.chat_input("First\n\n第二段 🙂"))[0]
    assert copied == ["First\n\n第二段 🙂"]
    assert len(native.controller.clicks) == 1
    assert native.controller.texts == native.controller.keys == []


@pytest.mark.parametrize("version,button", [
    ("v2609", "enabled"),
    ("v2609", "disabled"),
    ("v2611", "enabled"),
    ("v2611", "disabled"),
    ("v2609", "missing"),
    ("v2609", "click_failed"),
])
def test_native_send_only_recognizes_button_without_typing(native_binding, version, button):
    token, native = native_binding
    controller = native.controller
    if button != "missing":
        template = f"Chat/{version}/按钮_发送_禁用.png" if button == "disabled" else f"Chat/{version}/按钮_发送_可用.png"
        pixels = native.templates[template]
        height, width = pixels.shape[:2]
        controller.frame[620:620 + height, 650:650 + width] = pixels
    controller.click_ok = button != "click_failed"
    # A preceding fill disables the send node; submit_send must enable it explicitly.
    assert native.resource.override_pipeline(runner.chat_input_override("unused", send=False))
    assert native.resource.override_pipeline({"ChatInput_SendOnly": {"timeout": 0}})
    result = gui_session.run_guarded(token, lambda: runner.wait_send(runner.submit_send()))
    assert result[0] is (button == "enabled")
    assert len(controller.clicks) == (1 if button in ("enabled", "click_failed") else 0)
    assert controller.keys == controller.texts == []
    for x, y in controller.clicks:
        assert 650 <= x < 650 + width
        assert 620 <= y < 620 + height


def test_native_disabled_send_node_cannot_be_executed_as_entry_action(native_pipeline):
    native = native_pipeline
    pixels = native.templates["Chat/v2609/按钮_发送_可用.png"]
    height, width = pixels.shape[:2]
    native.controller.frame[620:620 + height, 650:650 + width] = pixels
    detail = native.tasker.post_task("ChatInput_SendOnly", {
        "ChatInput_SendOnly": {"timeout": 0},
        "ChatInput_SendMessage": {"enabled": False},
    }).wait().get()
    assert detail is not None and not detail.status.succeeded
    assert native.controller.clicks == native.controller.texts == native.controller.keys == []
