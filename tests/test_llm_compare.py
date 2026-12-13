import csv
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from unittest.mock import MagicMock

import psutil

from smartprofiler.llm import (BackendStats, Chunk, LLMBackend, LLMBackendError, LLMProfiler,
                               MemorySampler, OllamaBackend, compare_models)
from smartprofiler.llm.backends import _same_model
from smartprofiler.llm.memory import find_processes_by_name

MB = 1024 * 1024


class FakeBackend(LLMBackend):
    """In-memory engine: fixed token counts, a speed per model, and a call log."""
    name = "fake"
    speeds = {"small": 100.0, "big": 25.0}
    sizes = {"small": 800, "big": 4000}

    def __init__(self, model, log, loaded):
        super().__init__(model)
        self.log, self.loaded = log, loaded

    def generate(self, prompt, options=None):
        self.log.append(("generate", self.model, prompt))
        if self.model not in self.speeds:
            raise LLMBackendError(f"model {self.model!r} not found")
        cold = self.model not in self.loaded
        self.loaded.add(self.model)
        yield Chunk(text="ok", is_token=True)
        yield Chunk(done=True, stats=BackendStats(
            prompt_tokens=10, completion_tokens=50,
            eval_time_s=50 / self.speeds[self.model],
            load_time_s=3.0 if cold else 0.01))

    def chat(self, messages, options=None):
        return self.generate("chat")

    def model_memory(self):
        if self.model in self.loaded:
            return {"model_size_mb": float(self.sizes[self.model]), "model_vram_mb": float(self.sizes[self.model])}
        return None

    def loaded_models(self):
        return sorted(self.loaded)

    def unload(self, model=None):
        self.log.append(("unload", model or self.model))
        self.loaded.discard(model or self.model)


class TestCompareModels(unittest.TestCase):
    def run_compare(self, models, prompts=("p1", "p2"), loaded=(), **kwargs):
        self.log, self.loaded = [], set(loaded)
        kwargs.setdefault("track_memory", True)
        kwargs.setdefault("settle_s", 0)
        return compare_models(list(models), list(prompts), progress=None,
                              backend_factory=lambda m: FakeBackend(m, self.log, self.loaded), **kwargs)

    def test_rows_per_model(self):
        result = self.run_compare(["small", "big"], runs=2)
        small, big = result.rows()
        self.assertEqual(small["model"], "small")
        self.assertAlmostEqual(small["tokens_per_sec"], 100.0)
        self.assertAlmostEqual(big["tokens_per_sec"], 25.0)
        self.assertEqual(small["calls"], 4)  # 2 prompts x 2 runs, warm-up excluded
        self.assertEqual(small["cold_load_s"], 3.0)
        self.assertEqual(small["model_size_mb"], 800)
        self.assertEqual(big["model_vram_mb"], 4000)
        self.assertIsNotNone(small["min_available_mb"])
        self.assertIsNone(small["error"])

    def test_warmup_is_separate_from_measured_calls(self):
        result = self.run_compare(["small"], prompts=["a"], runs=3)
        labels = [e["label"] for e in result.results[0].profiler.get_stats()]
        self.assertEqual(labels, ["warmup", "measured", "measured", "measured"])
        loads = [e["metrics"]["load_time_s"] for e in result.results[0].profiler.get_stats()]
        self.assertEqual(loads[0], 3.0)  # only the first call loads the model
        self.assertTrue(all(v < 1 for v in loads[1:]))

    def test_without_warmup(self):
        result = self.run_compare(["small"], prompts=["a"], warmup=False)
        self.assertIsNone(result.rows()[0]["cold_load_s"])
        self.assertEqual(result.rows()[0]["calls"], 1)

    def test_unloads_everything_first_and_each_model_after(self):
        self.run_compare(["small", "big"], prompts=["a"], loaded={"other-app-model"})
        unloads = [entry[1] for entry in self.log if entry[0] == "unload"]
        self.assertEqual(unloads, ["other-app-model", "small", "big"])
        # each model starts cold, so each reports a load time
        self.assertEqual(self.loaded, set())

    def test_keep_loaded(self):
        result = self.run_compare(["small"], prompts=["a"], loaded={"small"}, unload_between=False)
        self.assertFalse(any(entry[0] == "unload" for entry in self.log))
        self.assertLess(result.rows()[0]["cold_load_s"], 1)  # it was already warm

    def test_failing_model_does_not_stop_the_rest(self):
        result = self.run_compare(["missing", "small"], prompts=["a"])
        missing, small = result.rows()
        self.assertIn("not found", missing["error"])
        self.assertIsNone(missing["tokens_per_sec"])
        self.assertAlmostEqual(small["tokens_per_sec"], 100.0)

    def test_backend_factory_error_is_reported(self):
        result = compare_models(["x"], ["a"], progress=None, settle_s=0,
                                backend_factory=lambda m: OllamaBackend(m, host="http://example.com"))
        self.assertIn("non-local host", result.rows()[0]["error"])

    def test_options_reach_every_call(self):
        seen = []

        class Recording(FakeBackend):
            def generate(self, prompt, options=None):
                seen.append(options)
                return super().generate(prompt, options)
        compare_models(["small"], ["a", "b"], progress=None, settle_s=0, options={"temperature": 0},
                       backend_factory=lambda m: Recording(m, [], set()))
        self.assertEqual(seen, [{"temperature": 0}] * 3)

    def test_progress_messages(self):
        messages = []
        compare_models(["small"], ["a"], progress=messages.append, settle_s=0,
                       backend_factory=lambda m: FakeBackend(m, [], set()))
        self.assertEqual(messages, ["[1/1] small: loading", "[1/1] small: call 1/1"])

    def test_invalid_arguments(self):
        for kwargs in ({"models": [], "prompts": ["a"]}, {"models": ["m"], "prompts": []},
                       {"models": ["m"], "prompts": ["a"], "runs": 0}):
            with self.assertRaises(ValueError):
                compare_models(progress=None, settle_s=0, **kwargs)

    def test_table_csv_json_plot(self):
        result = self.run_compare(["small", "missing"], prompts=["a"])
        table = result.table()
        lines = table.splitlines()
        self.assertTrue(lines[0].startswith("| Model"))
        self.assertIn("100.0", table)
        self.assertIn("not found", table)
        self.assertEqual(len({len(line) for line in lines}), 1)  # columns line up
        with tempfile.TemporaryDirectory() as d:
            result.to_csv(os.path.join(d, "r.csv"))
            with open(os.path.join(d, "r.csv")) as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["model"] for r in rows], ["small", "missing"])
            result.to_json(os.path.join(d, "r.json"))
            with open(os.path.join(d, "r.json")) as f:
                self.assertEqual(json.load(f)[0]["model"], "small")
            path = result.plot(output_dir=d)
            self.assertTrue(os.path.getsize(path) > 0)

    def test_plot_with_no_data(self):
        result = self.run_compare(["missing"], prompts=["a"])
        self.assertIsNone(result.plot(output_dir=tempfile.gettempdir()))


class TestMemorySampler(unittest.TestCase):
    def test_measures_a_growing_process(self):
        # The child grows to ~120 MB of non-zero data (macOS can compress zero
        # pages), then says so; sampling covers the growth and waits for that,
        # rather than a fixed time that slow CI machines can overrun.
        script = ("import sys, time\nblocks=[]\nfor _ in range(6):\n"
                  "    blocks.append(bytearray(b'x' * (20*1024*1024))); time.sleep(0.05)\n"
                  "print('ready', flush=True)\ntime.sleep(30)")
        child = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
        try:
            proc = psutil.Process(child.pid)
            sampler = MemorySampler(lambda: [proc], interval=0.02).start()
            self.assertEqual(child.stdout.readline().strip(), "ready")
            time.sleep(0.2)
            metrics = sampler.stop()
        finally:
            child.kill()
            child.wait()
            child.stdout.close()
        self.assertGreater(metrics["peak_rss_mb"], 100)  # ~120 MB allocated
        self.assertGreaterEqual(metrics["peak_rss_mb"], metrics["rss_mb"] - 1e-6)
        self.assertGreater(metrics["min_available_mb"], 0)
        self.assertGreater(sampler.samples, 5)

    def test_process_that_exits_is_ignored(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        proc = psutil.Process(child.pid)
        child.wait()
        sampler = MemorySampler(lambda: [proc], interval=0.01).start()
        time.sleep(0.05)
        metrics = sampler.stop()
        self.assertNotIn("peak_rss_mb", metrics)
        self.assertIn("min_available_mb", metrics)

    def test_discovery_errors_are_swallowed(self):
        def broken():
            raise RuntimeError("no access")
        metrics = MemorySampler(broken, interval=0.01).start().stop()
        self.assertNotIn("peak_rss_mb", metrics)

    def test_rediscovers_new_processes(self):
        procs = []
        sampler = MemorySampler(lambda: list(procs), interval=0.01, rediscover_every=2).start()
        procs.append(psutil.Process())  # appears after sampling started
        time.sleep(0.1)
        metrics = sampler.stop()
        self.assertIn("peak_rss_mb", metrics)

    def test_process_started_late_in_a_short_call_is_counted(self):
        procs = []
        sampler = MemorySampler(lambda: list(procs), interval=0.01, rediscover_every=1000).start()
        procs.append(psutil.Process())  # appears before the next lookup is due
        metrics = sampler.stop()
        self.assertIn("peak_rss_mb", metrics)

    def test_find_by_name_includes_children(self):
        me = psutil.Process()
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
        try:
            time.sleep(0.1)
            found = {p.pid for p in find_processes_by_name(me.name())}
            self.assertIn(me.pid, found)
            self.assertIn(child.pid, found)
            self.assertEqual(find_processes_by_name("no-such-process-name-xyz"), [])
        finally:
            child.kill()
            child.wait()


class TestOllamaMemoryHooks(unittest.TestCase):
    def backend(self, models):
        session = MagicMock()
        ps = MagicMock(status_code=200)
        ps.json.return_value = {"models": models}
        session.get.return_value = ps
        session.post.return_value = MagicMock(status_code=200)
        return OllamaBackend("llama3.2", session=session), session

    def test_model_memory_from_ps(self):
        backend, _ = self.backend([
            {"name": "qwen3:4b", "size": 3000 * MB, "size_vram": 3000 * MB},
            {"name": "llama3.2:latest", "size": 2048 * MB, "size_vram": 1024 * MB},
        ])
        self.assertEqual(backend.model_memory(), {"model_size_mb": 2048.0, "model_vram_mb": 1024.0})
        self.assertEqual(backend.loaded_models(), ["qwen3:4b", "llama3.2:latest"])

    def test_model_not_loaded(self):
        backend, _ = self.backend([{"name": "qwen3:4b", "size": 1}])
        self.assertIsNone(backend.model_memory())

    def test_ps_failure_means_unknown(self):
        backend, session = self.backend([])
        session.get.side_effect = OSError("refused")
        self.assertIsNone(backend.model_memory())
        self.assertEqual(backend.loaded_models(), [])

    def test_unload(self):
        backend, session = self.backend([])
        backend.unload("qwen3:4b")
        payload = session.post.call_args.kwargs["json"]
        self.assertEqual(payload, {"model": "qwen3:4b", "keep_alive": 0, "stream": False})

    def test_unload_error(self):
        backend, session = self.backend([])
        session.post.return_value = MagicMock(status_code=500, text="boom")
        session.post.return_value.json.side_effect = ValueError
        with self.assertRaisesRegex(LLMBackendError, "boom"):
            backend.unload()

    def test_same_model(self):
        self.assertTrue(_same_model("llama3.2:latest", "llama3.2"))
        self.assertTrue(_same_model("llama3.2:1b", "llama3.2:1b"))
        self.assertFalse(_same_model("llama3.2:1b", "llama3.2"))

    def test_profiler_survives_memory_errors(self):
        class Broken(FakeBackend):
            def model_memory(self):
                raise RuntimeError("engine gone")

            def memory_processes(self):
                raise RuntimeError("no access")
        profiler = LLMProfiler(Broken("small", [], set()), enable_logging=False)
        self.assertEqual(profiler.generate("q"), "ok")
        self.assertEqual(profiler.get_stats()[0]["status"], "ok")

    def test_track_memory_off(self):
        profiler = LLMProfiler(FakeBackend("small", [], set()), track_memory=False, enable_logging=False)
        profiler.generate("q")
        self.assertNotIn("min_available_mb", profiler.get_stats()[0]["metrics"])
        self.assertNotIn("model_size_mb", profiler.get_stats()[0]["metrics"])


if __name__ == "__main__":
    unittest.main()


class SlowUnloadBackend(FakeBackend):
    """Like a real engine: an unloaded model keeps showing as loaded for a few polls."""

    def __init__(self, model, log, loaded, polls_until_gone=3, free_log=None):
        super().__init__(model, log, loaded)
        self.pending = {}
        self.polls_until_gone = polls_until_gone

    def unload(self, model=None):
        self.log.append(("unload", model or self.model))
        self.pending[model or self.model] = self.polls_until_gone

    def loaded_models(self):
        for name in list(self.pending):
            self.pending[name] -= 1
            if self.pending[name] <= 0:
                del self.pending[name]
                self.loaded.discard(name)
        self.log.append(("poll", sorted(self.loaded)))
        return sorted(self.loaded)


class TestWaitForUnload(unittest.TestCase):
    def test_measures_only_after_previous_model_is_gone(self):
        log, loaded = [], {"previous"}
        free_checks = []
        real_vm = psutil.virtual_memory

        def vm():
            free_checks.append(list(log))
            return real_vm()

        with unittest.mock.patch("smartprofiler.llm.compare.psutil.virtual_memory", side_effect=vm):
            result = compare_models(["small"], ["a"], progress=None, settle_s=0,
                                    backend_factory=lambda m: SlowUnloadBackend(m, log, loaded))
        self.assertIsNotNone(result.rows()[0]["free_before_mb"])
        # When free memory was read, the last poll had reported nothing loaded.
        polls = [e for e in free_checks[0] if e[0] == "poll"]
        self.assertEqual(polls[-1], ("poll", []))
        self.assertGreater(len(polls), 2)  # it really waited

    def test_returns_only_after_last_model_is_unloaded(self):
        log, loaded = [], set()
        compare_models(["small"], ["a"], progress=None, settle_s=0,
                       backend_factory=lambda m: SlowUnloadBackend(m, log, loaded))
        self.assertEqual(loaded, set())          # the engine reports it gone
        self.assertEqual(log[-1], ("poll", []))  # and that was the last thing checked

    def test_gives_up_after_timeout_and_says_so(self):
        class Stuck(FakeBackend):
            def unload(self, model=None):
                pass

            def loaded_models(self):
                return ["stuck-model"]
        messages = []
        start = time.monotonic()
        result = compare_models(["small"], ["a"], progress=messages.append, settle_s=0, unload_timeout_s=0.3,
                                backend_factory=lambda m: Stuck(m, [], set()))
        self.assertLess(time.monotonic() - start, 5)
        self.assertTrue(any("still being freed" in m for m in messages))
        self.assertAlmostEqual(result.rows()[0]["tokens_per_sec"], 100.0)  # the run carried on

    def test_settle_time(self):
        start = time.monotonic()
        compare_models(["small"], ["a"], progress=None, settle_s=0.3,
                       backend_factory=lambda m: FakeBackend(m, [], set()))
        self.assertGreaterEqual(time.monotonic() - start, 0.3)


class TestWaitForMemoryToSettle(unittest.TestCase):
    """Ollama stops listing a model before its process has released the memory."""

    def fake_memory(self, values_mb):
        """virtual_memory() that returns each value in turn, then repeats the last."""
        it = iter(values_mb)
        state = {"last": values_mb[0]}

        def vm():
            state["last"] = next(it, state["last"])
            return unittest.mock.MagicMock(available=state["last"] * 1024 * 1024)
        return vm

    def test_waits_while_memory_is_still_coming_back(self):
        from smartprofiler.llm.compare import _wait_for_memory_to_settle
        rising = [1000, 1400, 1800, 2200, 2600, 3000, 3200, 3300]  # then flat at 3300
        vm = self.fake_memory(rising)
        with unittest.mock.patch("smartprofiler.llm.compare.psutil.virtual_memory", side_effect=vm), \
                unittest.mock.patch("smartprofiler.llm.compare.time.sleep"), \
                unittest.mock.patch("smartprofiler.llm.compare.time.monotonic",
                                    side_effect=[i * 0.25 for i in range(1000)]):
            self.assertTrue(_wait_for_memory_to_settle(timeout_s=30, window_s=1.0))
            self.assertEqual(vm().available, 3300 * 1024 * 1024)  # it got past all the rising samples

    def test_times_out_if_memory_keeps_rising(self):
        from smartprofiler.llm.compare import _wait_for_memory_to_settle
        vm = self.fake_memory([1000 + 100 * i for i in range(1000)])
        with unittest.mock.patch("smartprofiler.llm.compare.psutil.virtual_memory", side_effect=vm), \
                unittest.mock.patch("smartprofiler.llm.compare.time.sleep"), \
                unittest.mock.patch("smartprofiler.llm.compare.time.monotonic",
                                    side_effect=[i * 0.25 for i in range(1000)]):
            self.assertFalse(_wait_for_memory_to_settle(timeout_s=5, window_s=1.0))

    def test_falling_memory_counts_as_settled(self):
        # Other apps taking memory is not memory coming back: don't wait for it.
        from smartprofiler.llm.compare import _wait_for_memory_to_settle
        vm = self.fake_memory([3000 - 50 * i for i in range(1000)])
        with unittest.mock.patch("smartprofiler.llm.compare.psutil.virtual_memory", side_effect=vm), \
                unittest.mock.patch("smartprofiler.llm.compare.time.sleep"), \
                unittest.mock.patch("smartprofiler.llm.compare.time.monotonic",
                                    side_effect=[i * 0.25 for i in range(1000)]):
            self.assertTrue(_wait_for_memory_to_settle(timeout_s=30, window_s=1.0))

    def test_zero_window_does_not_wait(self):
        from smartprofiler.llm.compare import _wait_for_memory_to_settle
        start = time.monotonic()
        self.assertTrue(_wait_for_memory_to_settle(timeout_s=30, window_s=0))
        self.assertLess(time.monotonic() - start, 0.1)

    def test_real_system_settles_quickly_when_idle(self):
        from smartprofiler.llm.compare import _wait_for_memory_to_settle
        start = time.monotonic()
        self.assertTrue(_wait_for_memory_to_settle(timeout_s=10, window_s=0.5, poll_s=0.05))
        self.assertLess(time.monotonic() - start, 5)


class FakeProc:
    def __init__(self, rss_mb):
        self.rss_mb = rss_mb

    def memory_info(self):
        return unittest.mock.MagicMock(rss=int(self.rss_mb * 1024 * 1024))


class LateReleaseBackend(FakeBackend):
    """Real Ollama, as measured: stops listing the model at once, but its process
    keeps the memory for a few more polls."""

    def __init__(self, model, log, loaded, size_mb=2000, release_after=4):
        super().__init__(model, log, loaded)
        self.size_mb = size_mb
        self.release_after = release_after
        self.runner = None

    def generate(self, prompt, options=None):
        self.runner = FakeProc(self.size_mb)
        yield from super().generate(prompt, options)

    def loaded_model_memory(self):
        return {m: float(self.size_mb) for m in self.loaded}

    def unload(self, model=None):
        super().unload(model)
        self.countdown = self.release_after

    def memory_processes(self):
        procs = [FakeProc(50)]  # the server itself
        if self.runner is not None:
            if getattr(self, "countdown", None) is not None:
                self.countdown -= 1
                if self.countdown <= 0:
                    self.runner = None
                    self.countdown = None
                    return procs
            procs.append(self.runner)
        return procs


class TestUnloadAll(unittest.TestCase):
    def test_waits_for_the_process_to_give_memory_back(self):
        from smartprofiler.llm.compare import _engine_rss_mb, _unload_all
        backend = LateReleaseBackend("small", [], set())
        list(backend.generate("q"))
        self.assertAlmostEqual(_engine_rss_mb(backend), 2050)
        with unittest.mock.patch("smartprofiler.llm.compare.time.sleep"):
            self.assertTrue(_unload_all(backend, timeout_s=30, settle_s=0))
        self.assertIsNone(backend.runner)                   # the process really exited
        self.assertAlmostEqual(_engine_rss_mb(backend), 50)  # memory is back

    def test_times_out_if_memory_never_comes_back(self):
        from smartprofiler.llm.compare import _unload_all
        backend = LateReleaseBackend("small", [], set(), release_after=10 ** 9)
        list(backend.generate("q"))
        start = time.monotonic()
        self.assertFalse(_unload_all(backend, timeout_s=0.5, settle_s=0))
        self.assertLess(time.monotonic() - start, 3)

    def test_nothing_loaded_returns_at_once(self):
        from smartprofiler.llm.compare import _unload_all
        start = time.monotonic()
        self.assertTrue(_unload_all(FakeBackend("small", [], set()), timeout_s=30, settle_s=0))
        self.assertLess(time.monotonic() - start, 0.5)

    def test_engine_hooks_failing_do_not_block(self):
        from smartprofiler.llm.compare import _unload_all

        class Broken(FakeBackend):
            def loaded_model_memory(self):
                raise RuntimeError("no ps")

            def memory_processes(self):
                raise RuntimeError("no access")
        self.assertTrue(_unload_all(Broken("small", [], {"small"}), timeout_s=5, settle_s=0))

    def test_compare_waits_for_release_between_models_and_at_the_end(self):
        backends = []

        def factory(m):
            b = LateReleaseBackend(m, [], set())
            backends.append(b)
            return b
        with unittest.mock.patch("smartprofiler.llm.compare.time.sleep"):
            compare_models(["small", "big"], ["a"], progress=None, settle_s=0, backend_factory=factory)
        self.assertTrue(all(b.runner is None for b in backends))  # every model's process had exited


class TestOllamaLoadedModelMemory(unittest.TestCase):
    def test_reads_sizes_from_ps(self):
        session = MagicMock()
        ps = MagicMock(status_code=200)
        ps.json.return_value = {"models": [{"name": "llama3.2:latest", "size": 2442 * MB}, {"name": "x:1b"}]}
        session.get.return_value = ps
        self.assertEqual(OllamaBackend("llama3.2", session=session).loaded_model_memory(),
                         {"llama3.2:latest": 2442.0})


class SizedBackend(FakeBackend):
    speeds = {"small": 100.0, "big": 25.0, "unknown": 50.0}
    INSTALLED = [{"name": "big:latest", "size_mb": 4000.0}, {"name": "small:latest", "size_mb": 800.0},
                 {"name": "unknown:latest", "size_mb": None}]

    def installed_models(self):
        return self.INSTALLED


class TestRunOrder(unittest.TestCase):
    def run_compare(self, models, **kwargs):
        self.log = []
        return compare_models(models, ["a"], progress=None, settle_s=0, warmup=False,
                              backend_factory=lambda m: SizedBackend(m, self.log, set()), **kwargs)

    def generated(self):
        return [entry[1] for entry in self.log if entry[0] == "generate"]

    def test_smallest_first_by_default_but_reported_as_given(self):
        result = self.run_compare(["big", "missing", "small", "unknown"])
        # known sizes smallest first, then unknown sizes (incl. not installed) in the order given
        self.assertEqual(result.run_order, ["small", "big", "missing", "unknown"])
        self.assertEqual(self.generated(), ["small", "big", "missing", "unknown"])
        self.assertEqual([r["model"] for r in result.rows()], ["big", "missing", "small", "unknown"])
        self.assertAlmostEqual(result.rows()[0]["tokens_per_sec"], 25.0)  # rows still match their model
        self.assertIn("not found", result.rows()[1]["error"])

    def test_as_given(self):
        result = self.run_compare(["big", "small"], order="as_given")
        self.assertEqual(result.run_order, ["big", "small"])
        self.assertEqual(self.generated(), ["big", "small"])

    def test_tag_less_names_match_latest(self):
        result = self.run_compare(["big:latest", "small"])
        self.assertEqual(result.run_order, ["small", "big:latest"])

    def test_engine_unreachable_keeps_given_order(self):
        def factory(m):
            raise ValueError("Refusing to send prompts to non-local host")
        result = compare_models(["b", "a"], ["q"], progress=None, settle_s=0, backend_factory=factory)
        self.assertEqual(result.run_order, ["b", "a"])
        self.assertTrue(all(r["error"] for r in result.rows()))

    def test_invalid_order(self):
        with self.assertRaises(ValueError):
            compare_models(["a"], ["q"], progress=None, order="biggest_first")

    def test_progress_counts_follow_run_order(self):
        messages = []
        compare_models(["big", "small"], ["a"], progress=messages.append, settle_s=0, warmup=False,
                       backend_factory=lambda m: SizedBackend(m, [], set()))
        self.assertEqual(messages, ["[1/2] small: call 1/1", "[2/2] big: call 1/1"])
