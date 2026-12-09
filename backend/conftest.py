"""Keep collection and tests away from the installed application's state."""

import os
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


def _set_test_paths(patch, root):
    from backend.app.shared.utils import settings

    # CI temp directories may arrive in 8.3 short form;
    # keep the sandbox and cwd canonical so app paths never mix spellings.
    root = root.resolve()
    backend_root = root / "backend"
    backend_root.mkdir()
    patch.setattr(settings, "REPO_ROOT", root)
    patch.setattr(settings, "BACKEND_ROOT", backend_root)
    patch.setenv("MAA_CRM_DB_PATH", str(backend_root / "data" / "crm.sqlite"))
    patch.setenv("MAA_POOLS_DB_PATH", str(backend_root / "data" / "pools.db"))
    patch.setenv("MAA_AUTH_SECRET_SHA256", "a1" * 32)
    patch.setenv("MAA_AUTH_DB_PATH", str(backend_root / "data" / "auth.sqlite"))
    patch.setenv("LOCALAPPDATA", str(root / "localappdata"))
    patch.chdir(root)


def _unexpected_external_access(*args, **kwargs):
    pytest.fail("External access must be mocked by the test", pytrace=False)


def pytest_configure(config):
    # Fixtures run after collection, but imports can already resolve data paths.
    source_root = Path(__file__).resolve().parent
    # The invocation cwd may reach pytest in 8.3 short form (CI TEMP dirs), while
    # resolve() always expands it; compare normalized paths, never text.
    expected_config = source_root.parent / "pytest.ini"
    if config.inipath is None or config.inipath.resolve() != expected_config:
        raise pytest.UsageError("Backend tests require the repository config: python -m pytest -c pytest.ini")
    temporary = TemporaryDirectory(prefix="maa-pytest-")
    config.add_cleanup(temporary.cleanup)
    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)
    patch.syspath_prepend(str(source_root.parent))
    patch.syspath_prepend(str(source_root / "app" / "crm_sdk"))
    for key in tuple(os.environ):
        if key.startswith(("MAA_", "MITM_", "EMAIL_", "ALIBABA_", "YAK_")):
            patch.delenv(key)
    _set_test_paths(patch, Path(temporary.name))

    import dotenv
    from PIL import ImageGrab
    from maa.toolkit import Toolkit
    from backend.app.shared.utils import env, im_db_decryptor
    from backend.app.shared.backend import clipboard_transport

    patch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    patch.setattr(env, "load_dotenv", dotenv.load_dotenv)
    patch.setattr(env, "load_workdir_env", lambda env_filename=".env": Path.cwd() / env_filename)
    patch.setattr(im_db_decryptor, "retrieve_db_key", _unexpected_external_access)
    patch.setattr(Toolkit, "find_desktop_windows", _unexpected_external_access)
    patch.setattr(clipboard_transport, "_load_win32", _unexpected_external_access)
    patch.setattr(ImageGrab, "grab", _unexpected_external_access)
    patch.setattr(socket, "create_connection", _unexpected_external_access)
    patch.setattr(subprocess, "Popen", _unexpected_external_access)
    config.add_cleanup(_cleanup_runtime)
    # A process-local marker cannot be inherited by an unprotected child pytest.
    # Publish it only after every collection-time isolation patch is installed.
    patch.setattr(pytest, "_maa_backend_isolation_pid", os.getpid(), raising=False)


def _cleanup_runtime():
    images = sys.modules.get("backend.app.shared.backend.image_archive")
    if images is not None:
        images.stop_image_archives()
    execution = sys.modules.get("backend.app.shared.backend.execution_service")
    if execution is not None:
        if execution._INSTANCE is not None:
            execution._INSTANCE.shutdown()
            execution._INSTANCE = None
    background = sys.modules.get("backend.app.background")
    if background is not None:
        background.shutdown_background()
    sweep = sys.modules.get("backend.app.shared.backend.customer_sweep_service")
    if sweep is not None:
        sweep.stop_customer_sweep_service()

    outbox = sys.modules.get("backend.app.shared.backend.outbox_service")
    if outbox is not None:
        outbox.stop_outbox_service()

    coordinator = sys.modules.get("backend.app.shared.backend.sync_coordinator")
    if coordinator is not None:
        coordinator.stop_sync_service()

    tasks = sys.modules.get("backend.app.task_queue")
    if tasks is not None:
        with tasks.TaskQueue._instance_lock:
            instances = list(tasks.TaskQueue._instances.values())
        for instance in instances:
            instance.shutdown()

    sync = sys.modules.get("backend.app.shared.crm.sync")
    if sync is not None:
        sync._SYNC_EXECUTOR.shutdown(wait=True)

    if background is not None:
        background._runtime = background.BackgroundRuntime()
        if sync is not None:
            sync._SYNC_EXECUTOR = background.get_background_runtime().pool("crm-sync", max_workers=1)

    middleware = sys.modules.get("backend.app.shared.backend.im_db_middleware")
    if middleware is not None:
        cls = middleware.IMDBMiddleware
        if cls._instance is not None:
            cls._instance._coordinator.shutdown()
            with cls._instance._lock:
                cls._instance._reset_runtime_state()
            cls._instance = None

    pools = sys.modules.get("backend.app.shared.mitm.pool")
    if pools is not None:
        for name in ("UserInfoPool", "ProductCardPool", "InquiryCardPool"):
            cls = getattr(pools, name)
            if cls._instance is not None:
                with cls._instance._lock:
                    cls._instance._conn.close()
                cls._instance = None

    common_modules = {
        sys.modules[name] for name in ("utils.common", "backend.app.crm_sdk.utils.common")
        if name in sys.modules
    }
    for common in common_modules:
        for engine in list(common._SHARED_ENGINES._items.values()):
            engine.dispose()
        common._DATABASE_LOCKS._items.clear()


def _is_sdk_test(request) -> bool:
    sdk_tests = Path(__file__).resolve().parent / "app" / "crm_sdk" / "tests"
    return sdk_tests in Path(request.node.path).resolve().parents


@pytest.fixture(autouse=True)
def isolated_backend(request):
    # SDK tests own the registry and assert its exact contents (for example that
    # importing the package registers nothing), so the host must not repopulate it.
    host_test = not _is_sdk_test(request)
    _cleanup_runtime()
    with TemporaryDirectory(prefix="test-", dir=Path.cwd()) as temporary:
        with pytest.MonkeyPatch.context() as patch:
            _set_test_paths(patch, Path(temporary))
            from backend.app.api import auth, main
            from backend.app import updater
            from backend.app.shared.backend import account_context

            patch.setattr(main, "LOGIN_LIMITER", auth.LoginLimiter())
            patch.setattr(updater, "_instance", None)
            patch.setattr(account_context, "_context", None)
            if host_test:
                _restore_agent_registries()
            else:
                registry = sys.modules.get("agent_pipeline.registry")
                if registry is not None:
                    registry.tool_registry.clear()
            try:
                yield
            finally:
                if host_test:
                    _restore_agent_registries()
                _cleanup_runtime()


def _restore_agent_registries() -> None:
    """Restore the process-global tool registry after suites that clear it.

    Several Agent suites clear ``tool_registry`` (and sometimes ``llm_registry``)
    to assert exact contents. Those registries are process-global, so without a
    reset later suites see an application with no tools and fail for reasons
    unrelated to the code under test. Registration is idempotent.
    """
    try:
        from agent_tools import register_builtin_tools
        from backend.app.shared.agent.runner import register_business_tools

        register_builtin_tools()
        register_business_tools()
    except Exception:
        # A suite may be asserting a broken import path; do not mask its failure.
        pass
