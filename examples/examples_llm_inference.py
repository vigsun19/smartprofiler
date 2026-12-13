"""
Profile local LLM inference with SmartProfiler.

Requires a running Ollama server (https://ollama.com) with a model pulled:

    ollama pull llama3.2
    python examples/examples_llm_inference.py

Only timings, token counts and memory figures are recorded. Prompts and outputs stay on
this machine and are never stored by the profiler.
"""

import json

from smartprofiler import plot_profiling_stats
from smartprofiler.llm import LLMBackendError, LLMProfiler, OllamaBackend, compare_models, estimate_fit

MODEL = "llama3.2"


def main():
    profiler = LLMProfiler(OllamaBackend(model=MODEL))

    # 1. A single completion. The first call also shows the model load time.
    profiler.generate("Say hello in five words.", label="warm-up")

    # 2. Group calls under a label with a context manager.
    with profiler.profile_block("short answers"):
        for question in ["What is 2 + 2?", "Name a primary colour.", "Capital of France?"]:
            profiler.generate(question, options={"temperature": 0})

    # 3. Streaming chat: time to first token is measured as text arrives.
    print("Streaming reply: ", end="", flush=True)
    # The profiler logs each call when it finishes, so this log line is
    # printed right after the streamed text.
    for text in profiler.stream_chat(
        [{"role": "user", "content": "In one sentence, what does a code profiler do in software development?"}],
        label="streaming chat",
    ):
        print(text, end="", flush=True)
    print()

    # 4. Decorate a function to label every call made inside it.
    @profiler.profile_function
    def summarize(text: str) -> str:
        return profiler.generate(f"Summarize in one line:\n{text}")

    summarize("SmartProfiler measures execution time, memory, disk and network I/O "
              "and now local LLM inference.")

    # Aggregate numbers: latency and TTFT percentiles, tokens/sec, token totals.
    print(json.dumps(profiler.summary(), indent=2))

    # Plot decode throughput per label alongside any other profilers.
    plot_profiling_stats(
        [profiler],
        metrics={"LLMProfiler": "tokens_per_sec"},
        output_dir="output",
        output_file="llm_tokens_per_sec.png",
    )

    # 5. Compare models side by side: speed, latency and memory.
    #    Pull the models first, e.g. `ollama pull llama3.2:1b`.
    result = compare_models(
        [MODEL, "llama3.2:1b"],
        prompts=["Explain recursion in two sentences.", "Name three uses of a hash map."],
        runs=2,
        options={"temperature": 0},
    )
    print(result.table())
    print("Chart saved to", result.plot(output_dir="output"))

    # 6. Will it fit? Verdicts for each model on this machine, from the measurements above.
    print(result.fit_report())

    # 7. A quick estimate for every installed model, without running any of them.
    print(estimate_fit())


if __name__ == "__main__":
    try:
        main()
    except LLMBackendError as exc:
        print(f"{exc}\nStart Ollama and run `ollama pull {MODEL}` first.")
