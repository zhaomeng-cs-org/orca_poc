"""Guard: no import may originate in a background thread (ADR-0007).

``BACKGROUND_THREAD_MODULES`` documents today's preload surface, but it is a
hand-maintained list and drifts with the code. This test enforces the rule
generically: a ``sys.meta_path`` observer records the thread of every import,
a child process runs the startup preload plus the real background loops
(watchdog, canary, release-sync poller, asyncio default executor) for about a
second, and the parent asserts the observer saw zero non-main-thread imports.

If a future import must happen in a thread, move it to the startup preload
(``app/core/preload.py``) instead of whitelisting it here.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]

_SMOKE_SCRIPT = textwrap.dedent(
    '''
    """Child-process smoke: startup preload + background loops, then report imports."""

    from __future__ import annotations

    import asyncio
    import importlib
    import json
    import sys
    import threading
    import time

    backend_root, result_path = sys.argv[1], sys.argv[2]
    sys.path.insert(0, backend_root)

    # Uvicorn imports the app first; the lifespan then runs the preload before
    # starting any thread. Mirror that order here.
    from app.core import app_factory  # noqa: F401
    from app.core.preload import BACKGROUND_THREAD_MODULES, preload_background_thread_imports
    from app.core.security import hash_password, verify_password
    from app.mq.canary import CanaryConfig, CanaryHeartbeat, CanaryTracker
    from app.mq.runtime import ConsumerRuntime
    from app.mq.watchdog import ConsumerWatchdog, WatchdogConfig
    from app.query.release_sync import ReleaseSyncService

    preload_background_thread_imports()

    main_ident = threading.main_thread().ident
    violations: list[dict[str, object]] = []
    violations_lock = threading.Lock()


    class ImportObserver:
        """Observe (do not handle) every first import and record its thread."""

        def find_spec(self, fullname, path=None, target=None):  # type: ignore[no-untyped-def]
            if threading.get_ident() != main_ident:
                with violations_lock:
                    violations.append(
                        {
                            "module": fullname,
                            "thread": threading.current_thread().name,
                            "ident": threading.get_ident(),
                        }
                    )
            return None


    observer = ImportObserver()
    sys.meta_path.insert(0, observer)


    class StubConsumer:
        """Stand-in for PullEventConsumer: no broker, no SDK lazy import."""

        group = "guard-group"

        def receive_batch(self) -> int:
            time.sleep(0.01)
            return 0

        def close(self) -> None:
            return None


    class IdleReleaseSync(ReleaseSyncService):
        """Poll loop without a database; the task itself is what we cover."""

        async def _latest_versions(self):  # type: ignore[no-untyped-def]
            return {}


    thread_names: list[str] = []
    task_names: list[str] = []


    async def smoke() -> None:
        watchdog = ConsumerWatchdog(
            StubConsumer,
            config=WatchdogConfig(
                poll_interval_seconds=0.02,
                idle_threshold_seconds=3600,
                canary_timeout_seconds=3600,
            ),
        )
        tracker = CanaryTracker()
        heartbeat = CanaryHeartbeat(
            lambda topic, envelope: None,
            ("guard-topic",),
            tracker,
            config=CanaryConfig(interval_seconds=0.05, timeout_seconds=3600),
        )
        runtime = ConsumerRuntime(watchdog, heartbeat)
        release_sync = IdleReleaseSync(None, poll_interval_seconds=0.05)  # type: ignore[arg-type]

        # Hash on the main thread, verify in the asyncio default executor:
        # this is the passlib/argon2 path used by login.
        hashed = hash_password("guard-password")

        # Re-import every preloaded module from a thread. Production's lazy
        # `import rocketmq...` in the watchdog/canary threads hits sys.modules
        # the same way; any miss would be recorded by the observer.
        lazy_modules = [name for name in BACKGROUND_THREAD_MODULES if name in sys.modules]

        def lazy_imports() -> None:
            for name in lazy_modules:
                importlib.import_module(name)

        lazy_thread = threading.Thread(
            target=lazy_imports, name="mq-sdk-lazy-import-smoke", daemon=True
        )

        release_sync.start()
        runtime.start()
        lazy_thread.start()
        try:
            password_ok = await asyncio.to_thread(verify_password, "guard-password", hashed)
            await asyncio.sleep(1.0)
            thread_names.extend(
                sorted(t.name for t in threading.enumerate() if t.ident != main_ident)
            )
            task_names.extend(
                sorted(
                    t.get_name()
                    for t in asyncio.all_tasks()
                    if t is not asyncio.current_task()
                )
            )
        finally:
            await release_sync.stop()
            runtime.stop()
            lazy_thread.join(timeout=10)

        return {
            "password_ok": password_ok,
            "lazy_modules": lazy_modules,
        }


    smoke_result = asyncio.run(smoke())
    sys.meta_path.remove(observer)

    payload = {
        "violations": violations,
        "threads": thread_names,
        "tasks": task_names,
        **smoke_result,
    }
    with open(result_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    '''
)


def test_no_imports_from_background_threads(tmp_path: Path) -> None:
    """Run the smoke in a child process and fail on any non-main-thread import."""
    script = tmp_path / "thread_import_smoke.py"
    script.write_text(_SMOKE_SCRIPT, encoding="utf-8")
    result_path = tmp_path / "imports.json"

    completed = subprocess.run(  # noqa: S603 - fixed interpreter + our own script
        [sys.executable, "-I", str(script), str(BACKEND_ROOT), str(result_path)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, (
        f"smoke process failed (exit {completed.returncode})\n"
        f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    )

    payload = json.loads(result_path.read_text(encoding="utf-8"))

    assert payload["password_ok"] is True
    assert payload["lazy_modules"], "no preloaded module was available to re-import"
    # Threads the smoke actually ran (asyncio's executor thread included).
    assert {"mq-consumer-watchdog", "mq-canary-heartbeat"} <= set(payload["threads"])
    assert any(name.startswith("asyncio_") for name in payload["threads"])
    # Release sync is an asyncio task, not a thread; it must have run too.
    assert "release-sync-poller" in payload["tasks"]

    assert payload["violations"] == [], (
        "imports happened outside the main thread; move them to the startup "
        "preload (app/core/preload.py, ADR-0007): "
        f"{json.dumps(payload['violations'], indent=2)}"
    )
