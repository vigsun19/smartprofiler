import json
import threading
import unittest
from unittest.mock import MagicMock

from smartprofiler import plot_profiling_stats
from smartprofiler.llm import LLMBackendError, LLMProfiler, OllamaBackend
from smartprofiler.llm.backends import is_local_host

SECRET = "my private prompt text"


def ollama_lines(texts, final_text="", key="response", **final_fields):
    """Build the NDJSON lines Ollama streams for a request."""
    def body(text):
        return {"message": {"role": "assistant", "content": text}} if key == "message" else {"response": text}

    lines = [json.dumps(dict(body(t), done=False)).encode() for t in texts]
    final = dict(body(final_text), done=True,
                 prompt_eval_count=12, eval_count=40,
                 load_duration=2_000_000, prompt_eval_duration=100_000_000,
                 eval_duration=800_000_000, total_duration=1_000_000_000)
    final.update(final_fields)
    lines.append(json.dumps(final).encode())
    return lines


def fake_session(lines, status_code=200):
    response = MagicMock()
    response.status_code = status_code
    response.iter_lines.return_value = iter(lines)
    response.json.return_value = {"error": "model not found"}
    session = MagicMock()
    session.post.return_value = response
    session.get.return_value = ps_response([])
    return session


def ps_response(models):
    response = MagicMock(status_code=200)
    response.json.return_value = {"models": models}
    return response


class TestOllamaBackend(unittest.TestCase):
    def test_refuses_remote_host_by_default(self):
        with self.assertRaises(ValueError):
            OllamaBackend("llama3.2", host="http://example.com:11434")

    def test_remote_host_allowed_when_asked(self):
        backend = OllamaBackend("llama3.2", host="http://example.com:11434", allow_remote=True)
        self.assertEqual(backend.host, "http://example.com:11434")

    def test_local_hosts(self):
        for url in ("http://localhost:11434", "http://127.0.0.1:11434", "http://[::1]:11434"):
            self.assertTrue(is_local_host(url), url)
        for url in ("http://10.0.0.5:11434", "http://example.com", "not a url"):
            self.assertFalse(is_local_host(url), url)

    def test_local_session_ignores_proxy_env(self):
        backend = OllamaBackend("llama3.2")
        self.assertFalse(backend._session.trust_env)

    def test_http_error(self):
        backend = OllamaBackend("missing", session=fake_session([], status_code=404))
        with self.assertRaisesRegex(LLMBackendError, "model not found"):
            list(backend.generate("hi"))

    def test_error_in_stream(self):
        session = fake_session([json.dumps({"error": "out of memory"}).encode()])
        backend = OllamaBackend("llama3.2", session=session)
        with self.assertRaisesRegex(LLMBackendError, "out of memory"):
            list(backend.generate("hi"))

    def test_truncated_stream(self):
        session = fake_session([json.dumps({"response": "a", "done": False}).encode()])
        backend = OllamaBackend("llama3.2", session=session)
        with self.assertRaisesRegex(LLMBackendError, "closed the stream"):
            list(backend.generate("hi"))


class TestLLMProfiler(unittest.TestCase):
    def make(self, lines, **kwargs):
        self.session = fake_session(lines)
        self.logger = MagicMock()
        backend = OllamaBackend("llama3.2", session=self.session)
        return LLMProfiler(backend, logger=self.logger, **kwargs)

    def test_generate_records_metrics(self):
        profiler = self.make(ollama_lines(["Hel", "lo"], final_text="!"))
        text = profiler.generate(SECRET)
        self.assertEqual(text, "Hello!")

        payload = self.session.post.call_args.kwargs["json"]
        self.assertEqual(payload["prompt"], SECRET)
        self.assertTrue(payload["stream"])

        [entry] = profiler.get_stats()
        self.assertEqual(entry["label"], "ollama:generate")
        self.assertEqual(entry["status"], "ok")
        self.assertEqual(entry["model"], "llama3.2")
        m = entry["metrics"]
        self.assertEqual(m["prompt_tokens"], 12)
        self.assertEqual(m["completion_tokens"], 40)
        self.assertAlmostEqual(m["tokens_per_sec"], 50.0)
        self.assertAlmostEqual(m["prompt_tokens_per_sec"], 120.0)
        self.assertAlmostEqual(m["load_time_s"], 0.002)
        self.assertGreaterEqual(m["wall_time_s"], m["ttft_s"])

    def test_prompt_and_output_never_stored_or_logged(self):
        profiler = self.make(ollama_lines(["secret output"]))
        profiler.generate(SECRET)
        self.assertNotIn(SECRET, repr(profiler.get_stats()))
        self.assertNotIn("secret output", repr(profiler.get_stats()))
        logged = repr(self.logger.mock_calls)
        self.assertNotIn(SECRET, logged)
        self.assertNotIn("secret output", logged)

    def test_chat(self):
        profiler = self.make(ollama_lines(["Hi", " there"], key="message"))
        reply = profiler.chat([{"role": "user", "content": SECRET}])
        self.assertEqual(reply, "Hi there")
        self.assertEqual(self.session.post.call_args.args[0], "http://localhost:11434/api/chat")
        self.assertEqual(profiler.get_stats()[0]["kind"], "chat")

    def test_thinking_counts_for_ttft(self):
        lines = [json.dumps({"message": {"content": "", "thinking": "hmm"}, "done": False}).encode()]
        lines += ollama_lines(["answer"], key="message")
        profiler = self.make(lines)
        self.assertEqual(profiler.chat([{"role": "user", "content": "q"}]), "answer")
        self.assertIn("ttft_s", profiler.get_stats()[0]["metrics"])

    def test_options_passed_through(self):
        profiler = self.make(ollama_lines(["x"]))
        profiler.generate("q", options={"temperature": 0})
        self.assertEqual(self.session.post.call_args.kwargs["json"]["options"], {"temperature": 0})

    def test_labels_from_block_function_and_argument(self):
        profiler = self.make([])

        def respond(*args, **kwargs):
            r = MagicMock(status_code=200)
            r.iter_lines.return_value = iter(ollama_lines(["x"]))
            return r
        self.session.post.side_effect = respond

        with profiler.profile_block("outer"):
            profiler.generate("q")
            with profiler.profile_line("inner"):
                profiler.generate("q")
            profiler.generate("q", label="explicit")

        @profiler.profile_function
        def step():
            return profiler.generate("q")
        step()

        labels = [e["label"] for e in profiler.get_stats()]
        self.assertEqual(labels, ["outer", "inner", "explicit", "Function 'step'"])

    def test_stream_cancelled_early(self):
        profiler = self.make(ollama_lines(["a", "b", "c"]))
        stream = profiler.stream_generate("q")
        self.assertEqual(next(stream), "a")
        stream.close()
        [entry] = profiler.get_stats()
        self.assertEqual(entry["status"], "cancelled")
        self.assertIn("ttft_s", entry["metrics"])

    def test_error_is_recorded_and_raised(self):
        profiler = self.make([json.dumps({"error": "boom"}).encode()])
        with self.assertRaises(LLMBackendError):
            profiler.generate("q")
        [entry] = profiler.get_stats()
        self.assertEqual(entry["status"], "error")

    def test_summary(self):
        profiler = self.make([])
        profiler.stats.extend([
            {"label": "a", "status": "ok", "metrics": {"wall_time_s": w, "ttft_s": w / 10,
                                                       "tokens_per_sec": 20.0, "prompt_tokens": 5,
                                                       "completion_tokens": 10, "load_time_s": 0.01}}
            for w in (1.0, 2.0, 3.0, 4.0)
        ] + [{"label": "b", "status": "error", "metrics": {"wall_time_s": 9.0}}])
        s = profiler.summary()
        self.assertEqual(s["calls"], 5)
        self.assertEqual(s["completed"], 4)
        self.assertEqual(s["wall_time_s"]["p50"], 2.0)
        self.assertEqual(s["wall_time_s"]["p95"], 4.0)
        self.assertEqual(s["tokens_per_sec_mean"], 20.0)
        self.assertEqual(s["completion_tokens_total"], 40)
        self.assertEqual(s["cold_starts"], 0)
        self.assertEqual(profiler.summary(label="b")["completed"], 0)

    def test_thread_safe_labels(self):
        profiler = self.make([])

        def respond(*args, **kwargs):
            r = MagicMock(status_code=200)
            r.iter_lines.return_value = iter(ollama_lines(["x"]))
            return r
        self.session.post.side_effect = respond

        def worker(i):
            with profiler.profile_block(f"t{i}"):
                for _ in range(5):
                    profiler.generate("q")

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        stats = profiler.get_stats()
        self.assertEqual(len(stats), 40)
        for i in range(8):
            self.assertEqual(sum(1 for e in stats if e["label"] == f"t{i}"), 5)

    def test_works_with_plot(self):
        import os
        import tempfile
        profiler = self.make(ollama_lines(["x"]), enable_logging=False)
        profiler.generate("q", label="step")
        with tempfile.TemporaryDirectory() as d:
            plot_profiling_stats([profiler], metrics={"LLMProfiler": "tokens_per_sec"}, output_dir=d)
            self.assertTrue(os.path.exists(os.path.join(d, "profiling_stats.png")))


if __name__ == "__main__":
    unittest.main()
