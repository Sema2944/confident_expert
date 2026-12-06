"""Вырезка в отдельном процессе: очередь, таймаут, порог памяти и коллаж."""

from __future__ import annotations

import asyncio
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import boto3  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault("boto3", MagicMock())
    sys.modules.setdefault("botocore", MagicMock())
    sys.modules.setdefault("botocore.config", MagicMock())

from PIL import Image

from services.cutout_service import _worker_env, min_free_bytes, remove_background, worker_argv, worker_cwd
from services.outfit_service import (
    OutfitImageService,
    _BACKGROUND_CUTOUTS,
    _QUEUED_ITEMS,
    _schedule_cutout,
)
from services.s3_storage_service import S3StorageService

_PNG = b"\x89PNG\r\n\x1a\n"
_MB = 1024 * 1024


def _write_script(body: str) -> str:
    handle = tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8")
    handle.write(body)
    handle.close()
    return handle.name


def _jpeg() -> bytes:
    image = Image.new("RGB", (80, 60), (180, 40, 40))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    return buffer.getvalue()


def _transparent_png() -> bytes:
    image = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    image.putpixel((4, 4), (20, 30, 40, 255))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class _Saved:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def save(self, buffer, format="PNG") -> None:
        buffer.write(self.payload)


async def _download_plain(*_args, **_kwargs):
    return _Plain()


class _Plain:
    def convert(self, _mode):
        return self

    def save(self, buffer, format="PNG") -> None:
        buffer.write(b"template-png")


def _process_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = wintypes.DWORD()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _model_path() -> str:
    candidates = [
        os.environ.get("CUTOUT_MODEL_PATH", ""),
        str(Path(tempfile.gettempdir()) / "u2netp.onnx"),
        "/tmp/models/u2netp.onnx",
        "/opt/models/u2netp.onnx",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return ""


class ProcessIsolationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._scripts: list[str] = []

    def tearDown(self) -> None:
        for path in self._scripts:
            try:
                os.remove(path)
            except OSError:
                pass

    def _script(self, body: str) -> str:
        path = _write_script(body)
        self._scripts.append(path)
        return path

    async def test_worker_is_another_process_and_does_not_linger(self) -> None:
        script = self._script(
            "import os, sys\n"
            "sys.stdout.buffer.write(b'\\x89PNG\\r\\n\\x1a\\n' + str(os.getpid()).encode())\n"
        )
        parent_arena = os.environ.get("MALLOC_ARENA_MAX")
        with patch("services.cutout_service.worker_argv", return_value=[sys.executable, script]):
            png, status = await remove_background(b"photo")
        self.assertEqual(status, "ok")
        self.assertTrue(png.startswith(_PNG))
        child = int(png[len(_PNG):])
        self.assertNotEqual(child, os.getpid())
        self.assertEqual(os.environ.get("MALLOC_ARENA_MAX"), parent_arena)
        self.assertFalse(_process_alive(child))

    async def test_timeout_kills_worker_and_releases_the_semaphore(self) -> None:
        pid_path = self._script("")
        os.remove(pid_path)
        script = self._script(
            "import os, sys, time\n"
            f"open({pid_path!r}, 'w', encoding='utf-8').write(str(os.getpid()))\n"
            "time.sleep(30)\n"
        )
        fast = self._script(
            "import sys\n"
            "sys.stdout.buffer.write(b'\\x89PNG\\r\\n\\x1a\\n')\n"
        )
        with (
            patch("services.cutout_service.worker_argv", return_value=[sys.executable, script]),
            patch("services.cutout_service.cutout_timeout_seconds", return_value=3),
        ):
            png, status = await remove_background(b"photo")
        self.assertIsNone(png)
        self.assertEqual(status, "failed")
        child = int(Path(pid_path).read_text(encoding="utf-8"))
        for _ in range(20):
            if not _process_alive(child):
                break
            await asyncio.sleep(0.05)
        self.assertFalse(_process_alive(child))
        with patch("services.cutout_service.worker_argv", return_value=[sys.executable, fast]):
            png, status = await asyncio.wait_for(remove_background(b"photo"), timeout=2)
        self.assertEqual(status, "ok")
        self.assertTrue(png.startswith(_PNG))

    async def test_worker_failures_stay_inside_remove_background(self) -> None:
        cases = [
            "import sys\nsys.exit(2)\n",
            "import sys\nsys.exit(0)\n",
            "import sys\nsys.stdout.buffer.write(b'not-a-png')\n",
        ]
        for body in cases:
            script = self._script(body)
            with patch("services.cutout_service.worker_argv", return_value=[sys.executable, script]):
                png, status = await remove_background(b"photo")
            self.assertIsNone(png)
            self.assertEqual(status, "failed")
        with patch("services.cutout_service.worker_argv", return_value=[r"C:\no\such\cutout-worker.exe"]):
            png, status = await remove_background(b"photo")
        self.assertIsNone(png)
        self.assertEqual(status, "failed")

    async def test_two_calls_do_not_overlap(self) -> None:
        log_path = self._script("")
        os.remove(log_path)
        script = self._script(
            "import sys, time\n"
            f"path = {log_path!r}\n"
            "with open(path, 'a', encoding='utf-8') as handle:\n"
            "    handle.write(f'start {time.monotonic():.6f}\\n')\n"
            "time.sleep(0.35)\n"
            "with open(path, 'a', encoding='utf-8') as handle:\n"
            "    handle.write(f'end {time.monotonic():.6f}\\n')\n"
            "sys.stdout.buffer.write(b'\\x89PNG\\r\\n\\x1a\\n')\n"
        )
        with patch("services.cutout_service.worker_argv", return_value=[sys.executable, script]):
            first, second = await asyncio.gather(
                remove_background(b"a"),
                remove_background(b"b"),
            )
        self.assertEqual(first[1], "ok")
        self.assertEqual(second[1], "ok")
        events = [line.split() for line in Path(log_path).read_text(encoding="utf-8").splitlines()]
        self.assertEqual([item[0] for item in events], ["start", "end", "start", "end"])
        self.assertGreaterEqual(float(events[2][1]), float(events[1][1]))

    async def test_memory_is_checked_while_the_semaphore_is_held(self) -> None:
        started = self._script("")
        release = self._script("")
        os.remove(started)
        os.remove(release)
        script = self._script(
            "import os, sys, time\n"
            f"open({started!r}, 'w', encoding='utf-8').write('1')\n"
            f"while not os.path.exists({release!r}):\n"
            "    time.sleep(0.05)\n"
            "sys.stdout.buffer.write(b'\\x89PNG\\r\\n\\x1a\\n')\n"
        )
        state = {"low": False}

        def _snapshot():
            if state["low"]:
                return 1024, 1024 * _MB
            return 400 * _MB, 1024 * _MB

        with (
            patch("services.cutout_service.worker_argv", return_value=[sys.executable, script]),
            patch("services.cutout_service.memory_snapshot", side_effect=_snapshot),
            patch("services.cutout_service.min_free_bytes", return_value=350 * _MB),
        ):
            first = asyncio.create_task(remove_background(b"a"))
            for _ in range(50):
                if os.path.exists(started):
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(os.path.exists(started))
            state["low"] = True
            second = asyncio.create_task(remove_background(b"b"))
            await asyncio.sleep(0.2)
            self.assertFalse(second.done())
            Path(release).write_text("go", encoding="utf-8")
            png, status = await first
            skipped, reason = await second
        self.assertEqual(status, "ok")
        self.assertTrue(png.startswith(_PNG))
        self.assertIsNone(skipped)
        self.assertEqual(reason, "skipped_memory")


class MemoryThresholdTests(unittest.IsolatedAsyncioTestCase):
    def test_default_garbage_negative_and_zero(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CUTOUT_MIN_FREE_MB", None)
            with patch("services.cutout_service.settings.cutout_min_free_mb", 350):
                self.assertEqual(min_free_bytes(), 350 * _MB)
        with patch.dict(os.environ, {"CUTOUT_MIN_FREE_MB": "nope"}):
            with self.assertLogs("services.cutout_service", level="WARNING") as captured:
                self.assertEqual(min_free_bytes(), 350 * _MB)
        self.assertIn("not a number", captured.output[0])
        with patch.dict(os.environ, {"CUTOUT_MIN_FREE_MB": "-5"}):
            with self.assertLogs("services.cutout_service", level="WARNING") as captured:
                self.assertEqual(min_free_bytes(), 350 * _MB)
        self.assertIn("negative", captured.output[0])
        with patch.dict(os.environ, {"CUTOUT_MIN_FREE_MB": "0"}):
            self.assertEqual(min_free_bytes(), 0)

    async def test_threshold_allows_150_mb_blocks_90_mb_and_zero_disables_the_check(self) -> None:
        script = _write_script("import sys\nsys.stdout.buffer.write(b'\\x89PNG\\r\\n\\x1a\\n')\n")
        self.addCleanup(lambda: os.path.exists(script) and os.remove(script))
        launches = {"n": 0}
        real = [sys.executable, script]

        def _argv():
            launches["n"] += 1
            return real

        with (
            patch("services.cutout_service.worker_argv", side_effect=_argv),
            patch.dict(os.environ, {"CUTOUT_MIN_FREE_MB": "100"}),
        ):
            with patch("services.cutout_service.memory_snapshot", return_value=(150 * _MB, 1024 * _MB)):
                _png, status = await remove_background(b"photo")
            self.assertEqual(status, "ok")
            with patch("services.cutout_service.memory_snapshot", return_value=(90 * _MB, 1024 * _MB)):
                _png, status = await remove_background(b"photo")
            self.assertEqual(status, "skipped_memory")
            self.assertEqual(launches["n"], 1)
        launches["n"] = 0
        with (
            patch("services.cutout_service.worker_argv", side_effect=_argv),
            patch.dict(os.environ, {"CUTOUT_MIN_FREE_MB": "0"}),
            patch("services.cutout_service.memory_snapshot", return_value=(1024, 1024 * _MB)),
        ):
            _png, status = await remove_background(b"photo")
        self.assertEqual(status, "ok")
        self.assertEqual(launches["n"], 1)
        launches["n"] = 0
        with (
            patch("services.cutout_service.worker_argv", side_effect=_argv),
            patch("services.cutout_service.memory_snapshot", return_value=(None, None)),
            patch.dict(os.environ, {"CUTOUT_MIN_FREE_MB": "350"}),
        ):
            _png, status = await remove_background(b"photo")
        self.assertEqual(status, "ok")
        self.assertEqual(launches["n"], 1)


class CollageCutoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_cutouts_use_the_new_collage(self) -> None:
        service = OutfitImageService()
        with (
            patch.object(S3StorageService, "enabled", new=True),
            patch("services.s3_storage_service.s3_service.get_cutout", return_value=_transparent_png()),
            patch("services.collage_service.render_collage", return_value=_Saved(b"collage-png")) as collage,
            patch.object(service, "_compose_outfit") as compose,
        ):
            result = await service.render_outfit_image(
                bot=object(),
                items_payload={"top": ["top-1"], "bottom": ["bottom-1"]},
                s3_items={"top-1": (1, 10, "ok"), "bottom-1": (1, 11, "ok")},
            )
        self.assertEqual(result, b"collage-png")
        collage.assert_called_once()
        compose.assert_not_called()

    async def test_one_missing_cutout_uses_the_old_template_and_logs_the_category(self) -> None:
        service = OutfitImageService()

        def _get(_user_id, item_id):
            if item_id == 10:
                return _transparent_png()
            return None

        with (
            patch.object(S3StorageService, "enabled", new=True),
            patch("services.s3_storage_service.s3_service.get_cutout", side_effect=_get),
            patch.object(service, "_download_image", new=_download_plain),
            patch.object(service, "_compose_outfit", return_value=_Plain()) as compose,
            self.assertLogs("services.outfit_service", level="INFO") as captured,
        ):
            result = await service.render_outfit_image(
                bot=object(),
                items_payload={"top": ["top-1"], "shoes": ["shoes-1"]},
                s3_items={"top-1": (1, 10, "ok"), "shoes-1": (1, 12, "failed")},
            )
        self.assertEqual(result, b"template-png")
        compose.assert_called_once()
        self.assertTrue(any("collage_fallback" in line and "shoes:failed" in line for line in captured.output))

    async def test_missing_status_is_scheduled_in_the_background(self) -> None:
        service = OutfitImageService()
        gate = asyncio.Event()
        started = asyncio.Event()

        async def _slow(_user_id, _item_id, _photo):
            started.set()
            await gate.wait()
            return "ok"

        with (
            patch("services.outfit_service.settings_cutout_enabled", return_value=True),
            patch.object(S3StorageService, "enabled", new=True),
            patch("services.s3_storage_service.s3_service.get_cutout", return_value=None),
            patch("services.s3_storage_service.s3_service.get_photo", return_value=b"jpeg"),
            patch("services.cutout_service.ensure_cutout", new=_slow),
            patch.object(service, "_download_image", new=_download_plain),
            patch.object(service, "_compose_outfit", return_value=_Plain()),
        ):
            result = await asyncio.wait_for(
                service.render_outfit_image(
                    bot=object(),
                    items_payload={"top": ["top-1"]},
                    s3_items={"top-1": (1, 10, "")},
                ),
                timeout=1,
            )
            await asyncio.wait_for(started.wait(), timeout=1)
            self.assertFalse(gate.is_set())
            gate.set()
            if _BACKGROUND_CUTOUTS:
                await asyncio.wait(_BACKGROUND_CUTOUTS, timeout=1)
        self.assertEqual(result, b"template-png")
        self.assertTrue(started.is_set())


@unittest.skipUnless(_model_path(), "u2netp is not installed")
class RealWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_worker_returns_transparent_png(self) -> None:
        image = Image.new("RGB", (160, 220), (240, 236, 230))
        for y in range(40, 190):
            for x in range(55, 105):
                image.putpixel((x, y), (40, 50, 70))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG")
        with patch.dict(os.environ, {"CUTOUT_MODEL_PATH": _model_path()}):
            png, status = await remove_background(buffer.getvalue())
        self.assertEqual(status, "ok")
        opened = Image.open(io.BytesIO(png)).convert("RGBA")
        self.assertLess(opened.getchannel("A").getextrema()[0], 255)


class CancelAndQueueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._scripts: list[str] = []

    def tearDown(self) -> None:
        for path in self._scripts:
            try:
                os.remove(path)
            except OSError:
                pass

    def _script(self, body: str) -> str:
        path = _write_script(body)
        self._scripts.append(path)
        return path

    async def asyncTearDown(self) -> None:
        for task in list(_BACKGROUND_CUTOUTS):
            task.cancel()
        if _BACKGROUND_CUTOUTS:
            await asyncio.gather(*list(_BACKGROUND_CUTOUTS), return_exceptions=True)
        _QUEUED_ITEMS.clear()

    async def test_cancel_kills_the_worker_and_frees_the_semaphore(self) -> None:
        pid_path = self._script("")
        os.remove(pid_path)
        script = self._script(
            "import os, sys, time\n"
            f"open({pid_path!r}, 'w', encoding='utf-8').write(str(os.getpid()))\n"
            "time.sleep(300)\n"
        )
        fast = self._script(
            "import sys\n"
            "sys.stdout.buffer.write(b'\\x89PNG\\r\\n\\x1a\\n')\n"
        )
        child = 0
        try:
            with patch("services.cutout_service.worker_argv", return_value=[sys.executable, script]):
                task = asyncio.create_task(remove_background(b"photo"))
                for _ in range(60):
                    if os.path.exists(pid_path) and Path(pid_path).stat().st_size:
                        break
                    await asyncio.sleep(0.05)
                child = int(Path(pid_path).read_text(encoding="utf-8"))
                await asyncio.sleep(0.5)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            deadline = asyncio.get_running_loop().time() + 2
            while _process_alive(child) and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.05)
            self.assertFalse(_process_alive(child))
            if os.name != "nt":
                with self.assertRaises(ProcessLookupError):
                    os.kill(child, 0)
            with patch("services.cutout_service.worker_argv", return_value=[sys.executable, fast]):
                png, status = await asyncio.wait_for(remove_background(b"next"), timeout=2)
            self.assertEqual(status, "ok")
            self.assertTrue(png.startswith(_PNG))
        finally:
            if child and _process_alive(child):
                try:
                    os.kill(child, 9)
                except OSError:
                    pass

    async def test_same_item_is_queued_once_and_can_be_queued_again_after_finish(self) -> None:
        calls = {"n": 0}
        gate = asyncio.Event()

        async def _slow(_user_id, _item_id, _photo):
            calls["n"] += 1
            await gate.wait()
            return "ok"

        with patch("services.cutout_service.ensure_cutout", new=_slow):
            results = [_schedule_cutout(1, 7, b"photo-bytes") for _ in range(5)]
            await asyncio.sleep(0)
            self.assertEqual(results, [True, False, False, False, False])
            self.assertEqual(calls["n"], 1)
            self.assertEqual(_QUEUED_ITEMS, {(1, 7)})
            gate.set()
            await asyncio.wait(set(_BACKGROUND_CUTOUTS), timeout=1)
        self.assertEqual(_QUEUED_ITEMS, set())
        with patch("services.cutout_service.ensure_cutout", new=_slow):
            self.assertTrue(_schedule_cutout(1, 7, b"photo-bytes"))
            await asyncio.sleep(0)
        self.assertEqual(calls["n"], 2)

    async def test_queue_stops_at_eight_distinct_items(self) -> None:
        async def _slow(*_args):
            await asyncio.Event().wait()

        with patch("services.cutout_service.ensure_cutout", new=_slow):
            accepted = [_schedule_cutout(1, item_id, b"x") for item_id in range(10)]
        self.assertEqual(accepted, [True] * 8 + [False, False])
        self.assertEqual(len(_QUEUED_ITEMS), 8)
        self.assertEqual(len(_BACKGROUND_CUTOUTS), 8)

    async def test_background_exception_is_logged_and_does_not_block_the_next_item(self) -> None:
        async def _boom(*_args):
            raise RuntimeError("cutout-broke")

        async def _ok(*_args):
            return "ok"

        with patch("services.cutout_service.ensure_cutout", new=_boom):
            with self.assertLogs("services.outfit_service", level="WARNING") as captured:
                self.assertTrue(_schedule_cutout(3, 9, b"secret-photo-bytes"))
                await asyncio.wait(set(_BACKGROUND_CUTOUTS), timeout=1)
        self.assertTrue(any("RuntimeError" in line and "item=9" in line for line in captured.output))
        self.assertFalse(any("secret-photo-bytes" in line for line in captured.output))
        self.assertNotIn((3, 9), _QUEUED_ITEMS)
        with patch("services.cutout_service.ensure_cutout", new=_ok):
            self.assertTrue(_schedule_cutout(3, 10, b"other"))
            await asyncio.wait(set(_BACKGROUND_CUTOUTS), timeout=1)
        self.assertNotIn((3, 10), _QUEUED_ITEMS)

    async def test_photo_is_not_downloaded_when_the_item_is_already_queued(self) -> None:
        service = OutfitImageService()
        downloads = {"n": 0}

        def _photo(_user_id, _item_id):
            downloads["n"] += 1
            return b"jpeg"

        async def _slow(*_args):
            await asyncio.Event().wait()

        with (
            patch("services.outfit_service.settings_cutout_enabled", return_value=True),
            patch.object(S3StorageService, "enabled", new=True),
            patch("services.s3_storage_service.s3_service.get_cutout", return_value=None),
            patch("services.s3_storage_service.s3_service.get_photo", side_effect=_photo),
            patch("services.cutout_service.ensure_cutout", new=_slow),
        ):
            await service._load_cutout(1, 7, "", "")
            await service._load_cutout(1, 7, "", "")
        self.assertEqual(downloads["n"], 1)
        self.assertIn((1, 7), _QUEUED_ITEMS)

    def test_worker_env_keeps_the_model_path_and_drops_tokens(self) -> None:
        with patch.dict(
            os.environ,
            {"BOT_TOKEN": "secret-token", "CUTOUT_MODEL_PATH": "C:/models/u2netp.onnx", "PATH": os.environ.get("PATH", "")},
        ):
            env = _worker_env()
        self.assertNotIn("BOT_TOKEN", env)
        self.assertEqual(env["CUTOUT_MODEL_PATH"], "C:/models/u2netp.onnx")
        self.assertEqual(env["MALLOC_ARENA_MAX"], "2")
        self.assertEqual(env["CUTOUT_WORKER"], "1")

    async def test_worker_module_imports_from_another_directory(self) -> None:
        previous = os.getcwd()
        os.chdir(tempfile.gettempdir())
        try:
            proc = await asyncio.create_subprocess_exec(
                *worker_argv(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_worker_env(),
                cwd=worker_cwd(),
            )
            _stdout, stderr = await asyncio.wait_for(proc.communicate(b"not-an-image"), timeout=20)
        finally:
            os.chdir(previous)
        self.assertNotIn(b"No module named", stderr)
        self.assertIn(b"cutout worker failed", stderr)
        self.assertEqual(proc.returncode, 1)
