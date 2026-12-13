import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from smartprofiler.cli import NO_ENGINE, OK, USAGE, main
from smartprofiler.llm import BackendStats, Chunk, LLMBackend, LLMBackendError

INSTALLED = [
    {"name": "small:1b", "size_mb": 500.0},
    {"name": "big:8b", "size_mb": 7000.0},
]


class CliBackend(LLMBackend):
    """A fake running engine: installed models, speeds and sizes."""
    name = "fake"
    speeds = {"small:1b": 80.0, "big:8b": 20.0}
    sizes = {"small:1b": 600.0, "big:8b": 5600.0}

    def __init__(self, model, state):
        super().__init__(model)
        self.state = state

    def version(self):
        return None if self.state.get("down") else "0.9.0"

    def installed_models(self):
        return self.state.get("installed", INSTALLED)

    def loaded_models(self):
        return sorted(self.state.setdefault("loaded", set()))

    def model_memory(self):
        if self.model in self.state.setdefault("loaded", set()):
            return {"model_size_mb": self.sizes[self.model], "model_vram_mb": self.sizes[self.model]}
        return None

    def unload(self, model=None):
        self.state.setdefault("loaded", set()).discard(model or self.model)

    def generate(self, prompt, options=None):
        self.state.setdefault("calls", []).append(self.model)
        if self.model not in self.speeds:
            raise LLMBackendError(f"model {self.model!r} not found, try pulling it first")
        self.state.setdefault("loaded", set()).add(self.model)
        yield Chunk(text="ok", is_token=True)
        yield Chunk(done=True, stats=BackendStats(prompt_tokens=5, completion_tokens=40,
                                                  eval_time_s=40 / self.speeds[self.model], load_time_s=0.5))

    def chat(self, messages, options=None):
        return self.generate("chat")


def fake_vm(total_mb, available_mb):
    class VM:
        total = total_mb * 1024 * 1024
        available = available_mb * 1024 * 1024
    return VM()


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.state = {}
        # Real unloads wait for free memory to settle; nothing to wait for here.
        patcher = patch("smartprofiler.llm.compare._wait_for_memory_to_settle", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *argv, available=4096, total=8192):
        out, err = io.StringIO(), io.StringIO()
        with patch("smartprofiler.llm.fit.psutil.virtual_memory", return_value=fake_vm(total, available)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv), backend_factory=lambda m: CliBackend(m, self.state))
        return code, out.getvalue(), err.getvalue()


class TestFit(CliTestCase):
    def test_every_installed_model(self):
        code, out, err = self.run_cli("fit")
        self.assertEqual(code, OK)
        self.assertIn("Will it fit? This machine has 8.00 GB of memory (estimated", out)
        self.assertLess(out.index("small:1b"), out.index("big:8b"))
        self.assertIn("✅ safe", out)        # 4096 - 600 leaves plenty
        self.assertIn("⛔ won't fit", out)   # 8400 needed, more than the 8 GB machine
        self.assertIn("Recommended: small:1b", out)
        self.assertEqual(err, "")

    def test_measure_hint_points_to_the_cli(self):
        _, out, _ = self.run_cli("fit", "small:1b", "big:8b", available=16384, total=32768)
        self.assertIn("To measure instead, run: smartprofiler compare small:1b big:8b", out)
        self.assertNotIn("compare_models()", out)

    def test_measure_hint_names_models_that_may_fit(self):
        _, out, _ = self.run_cli("fit")
        self.assertIn("run: smartprofiler compare small:1b\n", out + "\n")  # big:8b won't fit
        self.state["installed"] = [{"name": "big:8b", "size_mb": 7000.0}]
        _, out, _ = self.run_cli("fit")
        self.assertNotIn("smartprofiler compare", out)
        self.assertIn("need more.", out)

    def test_named_and_missing_models(self):
        _, out, _ = self.run_cli("fit", "small:1b", "nope:3b")
        self.assertIn("small:1b", out)
        self.assertNotIn("big:8b", out)
        self.assertIn("ollama pull nope:3b", out)

    def test_model_bigger_than_free_memory_is_risky_and_suggested(self):
        # More than is free (1.5 GB) but much less than the machine: it would swap, not fail.
        self.state["installed"] = [{"name": "mid:3b", "size_mb": 2000.0}]
        _, out, _ = self.run_cli("fit", available=1536, total=8192)
        self.assertIn("❌ risky", out)
        self.assertIn("would push other apps to swap", out)
        self.assertIn("run: smartprofiler compare mid:3b", out)

    def test_runs_nothing(self):
        self.run_cli("fit")
        self.assertNotIn("calls", self.state)

    def test_json(self):
        code, out, _ = self.run_cli("fit", "--json")
        self.assertEqual(code, OK)
        data = json.loads(out)
        self.assertTrue(data["estimated"])
        self.assertEqual(data["recommended"], "small:1b")
        self.assertEqual(data["safe_models"], ["small:1b"])
        self.assertEqual([m["model"] for m in data["models"]], ["small:1b", "big:8b"])
        self.assertEqual(data["models"][1]["verdict"], "won't fit")

    def test_thresholds(self):
        # 4096 - 600 = ~3.4 GB free after load: safe by default, tight if 'safe' needs 4 GB.
        _, out, _ = self.run_cli("fit", "small:1b", "--safe-gb", "4")
        self.assertIn("⚠️ tight", out)

    def test_bad_thresholds(self):
        code, _, err = self.run_cli("fit", "--safe-gb", "1", "--tight-gb", "2")
        self.assertEqual(code, USAGE)
        self.assertIn("--tight-gb", err)
        code, _, err = self.run_cli("fit", "--swap-mb", "-5")
        self.assertEqual(code, USAGE)

    def test_no_models_installed(self):
        self.state["installed"] = []
        code, out, err = self.run_cli("fit")
        self.assertEqual(code, OK)
        self.assertEqual(out, "")
        self.assertIn("ollama pull", err)

    def test_engine_not_running(self):
        self.state["down"] = True
        code, out, err = self.run_cli("fit")
        self.assertEqual(code, NO_ENGINE)
        self.assertEqual(out, "")
        self.assertIn("Can't reach Ollama at http://localhost:11434", err)
        self.assertIn("ollama.com/download", err)


class TestCompare(CliTestCase):
    def test_table_and_fit_report(self):
        code, out, err = self.run_cli("compare", "big:8b", "small:1b", "--runs", "1")
        self.assertEqual(code, OK)
        self.assertIn("| Model", out)
        self.assertIn("measured while each model ran", out)
        # Rows in the order given...
        self.assertLess(out.index("| big:8b"), out.index("| small:1b"))
        # ...but run smallest first, with progress on stderr.
        self.assertEqual(self.state["calls"][0], "small:1b")
        self.assertIn("small:1b: call 1/2", err)
        self.assertNotIn("call 1/2", out)

    def test_default_prompts_and_runs(self):
        self.run_cli("compare", "small:1b")
        # Warm-up + 2 built-in prompts x 2 runs.
        self.assertEqual(self.state["calls"].count("small:1b"), 5)

    def test_custom_prompts_order_and_quiet(self):
        _, _, err = self.run_cli("compare", "big:8b", "small:1b", "--prompt", "hi", "--runs", "1",
                                 "--order", "as_given", "--quiet")
        self.assertEqual(self.state["calls"], ["big:8b", "big:8b", "small:1b", "small:1b"])
        self.assertEqual(err, "")

    def test_failed_model_is_reported(self):
        code, out, _ = self.run_cli("compare", "small:1b", "nope:3b", "--runs", "1")
        self.assertEqual(code, OK)
        self.assertIn("not installed", out)

    def test_json_and_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.csv")
            code, out, err = self.run_cli("compare", "small:1b", "--runs", "1", "--json", "--csv", path)
            self.assertEqual(code, OK)
            self.assertTrue(os.path.exists(path))
        data = json.loads(out)
        self.assertFalse(data["estimated"])
        self.assertEqual(data["comparison"][0]["model"], "small:1b")
        self.assertEqual(data["models"][0]["model"], "small:1b")
        self.assertIn("Saved", err)

    def test_needs_a_model(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            main(["compare"])
        self.assertEqual(ctx.exception.code, 2)

    def test_bad_runs(self):
        code, _, err = self.run_cli("compare", "small:1b", "--runs", "0")
        self.assertEqual(code, USAGE)
        self.assertIn("--runs", err)


class TestEntryPoints(unittest.TestCase):
    def test_no_command_prints_help(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main([]), USAGE)
        self.assertIn("fit", out.getvalue())
        self.assertIn("compare", out.getvalue())

    def test_remote_host_refused_without_flag(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main(["fit", "--host", "http://192.0.2.10:11434"])
        self.assertEqual(code, USAGE)
        self.assertIn("allow_remote", err.getvalue())

    def test_unreachable_real_engine(self):
        # A local port with nothing listening: the real backend reports it cleanly.
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main(["fit", "--host", "http://127.0.0.1:9"])
        self.assertEqual(code, NO_ENGINE)
        self.assertIn("Can't reach Ollama", err.getvalue())

    def test_hides_urllib3_openssl_warning(self):
        # Python builds linked against LibreSSL make urllib3 warn on import; simulate that
        # warning being raised while the command runs, in a fresh interpreter.
        script = (
            "import warnings, sys\n"
            "from smartprofiler.cli import main\n"
            "class Down:\n"
            "    def version(self): return None\n"
            "def factory(model):\n"
            "    warnings.warn('urllib3 v2 only supports OpenSSL 1.1.1+, currently the ssl module is "
            "compiled with LibreSSL 2.8.3')\n"
            "    warnings.warn('some other warning')\n"
            "    return Down()\n"
            "sys.exit(main(['fit'], backend_factory=factory))\n"
        )
        proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, NO_ENGINE)
        self.assertNotIn("urllib3 v2 only supports OpenSSL", proc.stderr)
        self.assertIn("some other warning", proc.stderr)   # only that one warning is hidden
        self.assertIn("Can't reach Ollama", proc.stderr)

    def test_python_dash_m(self):
        proc = subprocess.run([sys.executable, "-m", "smartprofiler", "--help"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("will a model fit", proc.stdout.lower())


if __name__ == "__main__":
    unittest.main()
