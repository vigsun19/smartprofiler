# SmartProfiler

**SmartProfiler** is a comprehensive Python library designed to help you profile and optimize your code by tracking **execution time, disk I/O, memory usage, network I/O, and function call counts**, and to profile **local LLM inference** (latency, tokens/sec and memory for models running on your own machine). It provides an all-in-one solution for performance analysis, complete with integrated visualization to make sense of your profiling data. Whether you're debugging bottlenecks, optimizing resource usage, or monitoring function calls, SmartProfiler offers a simple and efficient toolset for your needs.

**[GitHub Repository](https://github.com/vigsun19/smartprofiler)**

## Why SmartProfiler?

- **Multi-Faceted Profiling**: Profile execution time, disk I/O, memory usage, network I/O, and function calls in a single library, reducing the need for multiple tools.
- **Integrated Visualization**: Generate normalized bar charts with a single command to visualize performance metrics across different sections of your code.
- **Flexible Profiling**: Use decorators or context managers to profile at the function, block, or line level with minimal setup.
- **Lightweight**: Designed to introduce minimal performance overhead while providing accurate profiling data.
- **Detailed Logging**: Integration with Python's logging framework for real-time insights into your code's performance.
- **Private LLM Profiling**: Measure and compare local models without prompts or outputs leaving your machine, and find out which models your machine can comfortably run.

## Features

- **Function-Level Profiling**: Profile functions for execution time, disk writes, memory usage, network activity, and call counts using decorators.
- **Block and Line Profiling**: Profile specific code blocks or individual lines using context managers.
- **Visualization**: Generate a single PNG file with subplots for each metric, showing normalized values and raw data for easy comparison.
- **Customizable Metrics**: Configure which metrics to profile (e.g., write_bytes for disk, bytes_sent for network).
- **Local LLM Inference Profiling**: Measure latency, time to first token, tokens/sec and memory for models running locally (Ollama), and compare models side by side, without prompts or outputs leaving your machine.
- **Logging Support**: Detailed logs of profiling stats with customizable log levels (e.g., INFO, DEBUG) or the ability to disable logging entirely.

## Installation
Install **SmartProfiler** via pip:
```bash
pip install smartprofiler
```

To profile local LLM inference, install the `llm` extra:
```bash
pip install "smartprofiler[llm]"
```

This also installs the `smartprofiler` command. To find out which of your local models your machine can comfortably run:
```bash
smartprofiler fit
```

If you only want the command, [pipx](https://pipx.pypa.io) installs it in its own environment:
```bash
pipx install "smartprofiler[llm]"
```

### Requirements:

- Python 3.8 or higher
- Dependencies: matplotlib, numpy, requests, psutil
- LLM profiling: a running [Ollama](https://ollama.com) server with at least one model pulled (e.g. `ollama pull llama3.2`)

## What's New (unreleased)

- **Will it fit?** For each model, how much memory it leaves free on this machine, and whether that's safe. See [Will it fit?](#will-it-fit).
- **Command line**: `smartprofiler fit` and `smartprofiler compare`, no code needed. See [From the command line](#from-the-command-line).
- **Model comparison** runs models smallest first, so a big model's swapping can't skew the smaller ones' results.

## What's New in 1.3.0

- **Local LLM inference profiling** (`smartprofiler.llm`): latency, time to first token, tokens/sec and memory per call for Ollama models, with a privacy-first design. See [section 4](#4-local-llm-inference-profiling).
- **Model comparison**: `compare_models` benchmarks several models side by side.
- **Fixed**: `import smartprofiler` failed with psutil 7.
- **Fixed**: `DiskProfiler` crashed on systems that expose no disk I/O counters.
- **Fixed**: the package no longer installs a top-level `tests` module or leftover files from older versions.

## Usage Examples
SmartProfiler provides a unified interface through profiler classes (CPUProfiler, DiskProfiler, LLMProfiler, etc.) that can be used as decorators or context managers. Below are examples demonstrating how to use the library for profiling and visualization.

### 1. General Usage Examples

The following examples show how to use SmartProfiler to profile different aspects of your code, such as CPU usage, disk I/O, function calls, memory usage, and network I/O. These examples focus on logging the profiling results.

**1.1 Profiling with Standard Logger**

```python
import logging
from smartprofiler import CPUProfiler

# Initialize the CPU profiler with standard logger
logger = logging.getLogger(__name__)
cpu_profiler = CPUProfiler(logger=logger)

@cpu_profiler.profile_function
def compute_fibonacci(n):
    if n <= 1:
        return n
    return compute_fibonacci(n-1) + compute_fibonacci(n-2)

# Run the function
compute_fibonacci(20)
```

**1.2 Profiling with Loguru Logger**

```python
from loguru import logger
from smartprofiler import CPUProfiler

# Initialize the CPU profiler with loguru logger
cpu_profiler = CPUProfiler(logger=logger)

@cpu_profiler.profile_function
def compute_fibonacci(n):
    if n <= 1:
        return n
    return compute_fibonacci(n-1) + compute_fibonacci(n-2)

# Run the function
compute_fibonacci(20)
```

**1.3 Profiling with Structlog Logger**

```python
import structlog
from smartprofiler import CPUProfiler

# Configure structlog
structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.JSONRenderer()
    ]
)

# Initialize the CPU profiler with structlog logger
logger = structlog.get_logger()
cpu_profiler = CPUProfiler(logger=logger)

@cpu_profiler.profile_function
def compute_fibonacci(n):
    if n <= 1:
        return n
    return compute_fibonacci(n-1) + compute_fibonacci(n-2)

# Run the function
compute_fibonacci(20)
```

**1.4 Custom Logger Implementation**

You can also use any custom logger that implements the required logging interface. The logger must have at least these methods:
- `info(msg, *args, **kwargs)`
- `error(msg, *args, **kwargs)`
- `debug(msg, *args, **kwargs)`
- `warning(msg, *args, **kwargs)`
- `log(level, msg, *args, **kwargs)`

```python
class CustomLogger:
    def info(self, msg, *args, **kwargs):
        print(f"INFO: {msg}")
    
    def error(self, msg, *args, **kwargs):
        print(f"ERROR: {msg}")
    
    def debug(self, msg, *args, **kwargs):
        print(f"DEBUG: {msg}")
    
    def warning(self, msg, *args, **kwargs):
        print(f"WARNING: {msg}")
    
    def log(self, level, msg, *args, **kwargs):
        print(f"LOG[{level}]: {msg}")

# Initialize the CPU profiler with custom logger
logger = CustomLogger()
cpu_profiler = CPUProfiler(logger=logger)

@cpu_profiler.profile_function
def compute_fibonacci(n):
    if n <= 1:
        return n
    return compute_fibonacci(n-1) + compute_fibonacci(n-2)

# Run the function
compute_fibonacci(20)
```

**1.2 Profiling a Disk-Intensive Block**
```bash

from smartprofiler import DiskProfiler

# Initialize the Disk profiler
disk_profiler = DiskProfiler(disk_path='/tmp', disk_metrics={'write_bytes': True, 'disk_usage': False})

# Profile a disk-intensive block
with disk_profiler.profile_block("disk_write_block"):
    with open('/tmp/test_file.txt', 'w') as f:
        f.write("Sample data " * 1000)

# Summarize statistics
disk_profiler.summarize_stats()

```

**1.3 Profiling Network I/O with Logging Disabled**
```bash
import requests
from smartprofiler import NetworkProfiler

# Initialize the Network profiler with logging disabled
net_profiler = NetworkProfiler(network_metrics={'bytes_sent': True, 'bytes_recv': True}, enable_logging=False)

# Profile a network-intensive block
with net_profiler.profile_block("api_request"):
    requests.get('https://api.github.com')

# Manually print stats (since logging is disabled)
stats = net_profiler.get_stats()
print("Network stats:", stats)
```
See `examples/examples_general_usage.py` for more usage examples, including profiling function calls, memory usage, and multithreaded scenarios.

### 2. Visualization Examples

SmartProfiler can generate visualizations of profiling data using the plot_profiling_stats function. The following example demonstrates how to profile various tasks and visualize the results.

**2.1 Profiling and Visualizing CPU, Disk, and Memory Usage**

```bash
import time
import random
from smartprofiler import CPUProfiler, DiskProfiler, MemoryProfiler, plot_profiling_stats

# Initialize profilers
cpu_profiler = CPUProfiler(time_func='execution_time')
disk_profiler = DiskProfiler(disk_path='/tmp', disk_metrics={'write_bytes': True, 'disk_usage': False})
mem_profiler = MemoryProfiler()

# Profile a CPU-intensive function
@cpu_profiler.profile_function
@mem_profiler.profile_function
def matrix_multiply():
    size = 500
    matrix_a = [[random.random() for _ in range(size)] for _ in range(size)]
    matrix_b = [[random.random() for _ in range(size)] for _ in range(size)]
    result = [[0 for _ in range(size)] for _ in range(size)]
    for i in range(size):
        for j in range(size):
            for k in range(size):
                result[i][j] += matrix_a[i][k] * matrix_b[k][j]
    return result

# Run the function
matrix_multiply()

# Generate visualization
plot_profiling_stats(
    [cpu_profiler, disk_profiler, mem_profiler],
    output_dir='images',
    output_file='profiling_stats_cpu_disk_memory.png'
)
```

**Visualization Results**




1. CPU, Disk, and Memory Profiling: This visualization includes CPU-intensive tasks (matrix multiplication), disk I/O (writing large files), and memory usage (large list allocation).

 


2. Network and Function Call Profiling: This visualization highlights network I/O (multiple API requests) and function calls (recursive Fibonacci calculation).



See `examples/examples_visualization.py` for the complete visualization examples, which include additional scenarios like network I/O and function call profiling.

### 3. Multithreaded Profiling

SmartProfiler supports profiling in multithreaded environments. Here's an example:
```bash
import threading
from smartprofiler import CPUProfiler

cpu_profiler = CPUProfiler(time_func='execution_time')

def thread_function():
    with cpu_profiler.profile_block("thread_task"):
        time.sleep(1)

# Create and run threads
threads = [threading.Thread(target=thread_function) for _ in range(5)]
for t in threads:
    t.start()
for t in threads:
    t.join()

# Summarize stats
cpu_profiler.summarize_stats()
    
```

### 4. Local LLM Inference Profiling

`smartprofiler.llm` profiles models running on your own machine. It currently supports [Ollama](https://ollama.com); llama.cpp and MLX backends are planned. Start Ollama and pull a model before running these examples.

```bash
pip install "smartprofiler[llm]"
```

#### From the command line

Two commands cover the common questions, with no code to write:

```bash
smartprofiler fit                              # will my installed models fit? (instant, runs nothing)
smartprofiler fit llama3.2 llama3.1:8b         # just these models
smartprofiler compare llama3.2 llama3.2:1b     # run them and measure speed and memory
```

`fit` estimates from each model's download size and the memory free right now. `compare` runs each model cold on two short built-in prompts (or your own, with `--prompt`), prints the comparison table, then a fit report based on what it measured. Other options:

| Option | Meaning |
|---|---|
| `--json` | Print JSON instead of tables, for scripts |
| `--safe-gb`, `--tight-gb`, `--swap-mb` | Change the [verdict](#will-it-fit) levels (defaults: 2 GB, 1 GB, 256 MB) |
| `--host` | Ollama's address (default `http://localhost:11434`); other machines need `--allow-remote` |
| `--runs N` | (`compare`) Times to run each prompt (default 2) |
| `--order as_given` | (`compare`) Run models in the order given instead of smallest first |
| `--no-unload` | (`compare`) Don't unload models first: faster, but load times and memory are less accurate |
| `--csv PATH`, `--plot DIR` | (`compare`) Also save a CSV or a chart |

`python -m smartprofiler` works too, and `smartprofiler --help` lists everything. If Ollama isn't running, the command says so and exits with code 3.

#### From Python

For each call it records:

| Metric | Meaning |
|---|---|
| `wall_time_s` | Total time for the call, measured by the client |
| `ttft_s` | Time to first token (thinking output from reasoning models counts too) |
| `prompt_tokens`, `completion_tokens` | Token counts reported by the engine |
| `tokens_per_sec` | Decode throughput (completion tokens / generation time) |
| `prompt_tokens_per_sec` | Prompt processing throughput |
| `load_time_s` | Time spent loading the model, which shows cold starts |
| `model_size_mb`, `model_vram_mb` | The model's memory, and how much of it is in GPU memory, as reported by Ollama |
| `peak_rss_mb`, `rss_mb` | Peak and final resident memory of the Ollama processes during the call |
| `min_available_mb` | Lowest free system memory during the call: the headroom left for everything else |
| `swap_growth_mb` | How much the system's swap use grew during the call, a sign memory ran short |

Memory is sampled in a background thread (every 50 ms by default) and adds no measurable time to the calls. Turn it off with `LLMProfiler(..., track_memory=False)`.

```python
from smartprofiler.llm import LLMProfiler, OllamaBackend

profiler = LLMProfiler(OllamaBackend(model="llama3.2"))

# One call
answer = profiler.generate("What is 2 + 2?")

# Group calls under a label
with profiler.profile_block("rag: answer"):
    reply = profiler.chat([{"role": "user", "content": "Summarize this document..."}])

# Stream output while time to first token is measured
for text in profiler.stream_generate("Write a haiku about profilers."):
    print(text, end="", flush=True)

print(profiler.summary())
# {'calls': 3, 'completed': 3, 'wall_time_s': {'p50': ..., 'p95': ..., 'p99': ...},
#  'ttft_s': {...}, 'tokens_per_sec_mean': ..., 'completion_tokens_total': ..., ...}
```

`profile_function` and `profile_line` work as they do for the other profilers, and the stats work with `plot_profiling_stats`, e.g. `metrics={'LLMProfiler': 'tokens_per_sec'}`.

**Privacy.** Only numbers are recorded: prompts and outputs are never stored in the stats or written to logs. `OllamaBackend` refuses any host other than this machine unless you pass `allow_remote=True`, and ignores proxy environment variables so requests to localhost cannot be routed elsewhere.

#### Comparing models

`compare_models` runs the same prompts on several models and puts speed, latency and memory side by side, to help you choose which model to run on your machine:

```python
from smartprofiler.llm import compare_models

result = compare_models(
    ["llama3.2", "llama3.2:1b"],
    prompts=["Explain recursion in two sentences.", "Name three uses of a hash map."],
    runs=2,
    options={"temperature": 0},
)
print(result.table())
result.plot(output_dir="output")   # bar chart per metric
result.to_csv("comparison.csv")    # or result.to_json(...)
```

Example output on an Apple Silicon laptop:

```
| Model       | Tokens/s | TTFT p50 (s) | TTFT p95 (s) | Latency p50 (s) | Latency p95 (s) | Load (s) | Model mem (MB) | GPU mem (MB) | Peak RSS (MB) | Min free (MB) | Calls |
|-------------|----------|--------------|--------------|-----------------|-----------------|----------|----------------|--------------|---------------|---------------|-------|
| llama3.2    | 38.4     | 0.040        | 0.088        | 1.92            | 5.23            | 2.89     | 2442           | 2442         | 2493          | 932           | 4     |
| llama3.2:1b | 62.7     | 0.024        | 0.182        | 1.28            | 3.01            | 2.37     | 1448           | 1448         | 1490          | 1459          | 4     |
```

The 1B model generates about 60% faster and needs about 1 GB less memory. "Min free" shows how much memory the rest of the system had left while each model ran.

Each model starts cold: models already loaded are unloaded first, a warm-up call measures the load time, and the speed and latency figures come from the calls after it. Unloading also affects models other apps are using, which reload on their next request. Pass `unload_between=False` to leave loaded models alone. A model that fails (for example, one that isn't installed) gets its error in the table, and the run carries on.

Models run smallest first, so a big model that pushes other apps' memory to swap can't make the smaller ones after it look better than they are. The table keeps the order you gave. Pass `order="as_given"` to run them in your order instead.

#### Will it fit?

A model that runs isn't always a model you should run: if it leaves your machine short of memory, everything else slows down. SmartProfiler tells you, for each model, how much memory it leaves free on *this* machine, and whether that's safe.

After a comparison, ask for a fit report:

```python
print(result.fit_report())
```

Illustrative output (the two llama3.2 rows use figures from a real run on an Apple Silicon laptop):

```
Will it fit? This machine has 8.00 GB of memory (measured while each model ran).

| Model       | Verdict      | Model memory | Lowest free | Tokens/s | Why                                                                         |
|-------------|--------------|--------------|-------------|----------|-----------------------------------------------------------------------------|
| llama3.2    | ❌ risky     | 2.38 GB      | 932 MB      | 38.4     | Free memory fell to 932 MB. Your machine may slow down or swap; prefer ...  |
| llama3.2:1b | ⚠️ tight     | 1.41 GB      | 1.42 GB     | 62.7     | Runs, but leaves only 1.42 GB free. Close other apps for the best ...       |
| llama3.1:8b | ⛔ won't fit | -            | -           | -        | The engine could not load it: model requires more system memory ...        |

Recommended: llama3.2:1b (it fits, but closing other apps helps).
```

If a model makes the system move a lot of other apps' memory to disk (swap), the report adds a note: free memory measured for the models after it may look better than usual until that memory comes back.

To check before running anything, `estimate_fit()` looks at every installed model and estimates its memory from its download size (loaded models take about 1.2x their download size at the default context length):

```python
from smartprofiler.llm import estimate_fit

print(estimate_fit())                    # every installed model
print(estimate_fit(["llama3.1:8b"]))     # or just the ones you name
```

Verdicts are based on the lowest free memory while the model ran (or the estimate):

| Verdict | Meaning |
|---|---|
| ✅ safe | At least 2 GB stays free |
| ⚠️ tight | 1–2 GB stays free, or the system started swapping a little |
| ❌ risky | Under 1 GB free, or the system swapped 256 MB or more to disk (or, for estimates, it needs more than is free right now, so loading it would push other apps to swap) |
| ⛔ won't fit | Needs more memory than this machine has, or the engine refused to load it |

Free memory depends on what else is open, so results reflect your machine as it is when you measure. When a model is risky only because other apps are using the memory (it would fit on this machine with them closed), the advice says to close some apps rather than to pick a smaller model. Adjust the levels with `FitThresholds`, e.g. `result.fit_report(FitThresholds(safe_mb=4096, tight_mb=2048))`. Each `FitResult` (in `report.results`) has the numbers, `report.safe_models()` lists the models that fit comfortably, `report.best()` is the largest of them (bigger models are usually more capable) and `report.fastest()` the fastest.

See [`examples/examples_llm_inference.py`](examples/examples_llm_inference.py) for a full example.

## Contributing to SmartProfiler


Contributions to SmartProfiler are welcome! Whether you're fixing a bug, adding a feature, or improving documentation, your help is appreciated. Please see the CONTRIBUTING.md file for detailed guidelines on how to contribute, including setup instructions, coding standards, and the contribution process.

### Contributor Recognition

All contributors will be credited in the CONTRIBUTORS.md file, and their work will be documented in GitHub pull requests, so every contribution is recognized.

### Code of Conduct

By contributing, you agree to follow the Code of Conduct, ensuring a positive environment for all.

### Contributors

SmartProfiler is led by **Vignesh Sundaram** (GitHub: vigsun19), who is the lead developer, owner, and maintainer of the project.

The following individuals have contributed to SmartProfiler:

Vignesh Sundaram (GitHub: vigsun19)

See the [CONTRIBUTORS.md](./CONTRIBUTORS.md) file for a list of contributors and their contributions.

### How to Contribute

1. **Fork the Repository**:  
    Start by forking the SmartProfiler repository.

2. **Make Your Changes**:  
    Make the necessary changes, whether it's fixing a bug, adding a new feature, or improving documentation.

3. **Submit a Pull Request**: 
    Once your changes are ready, submit a pull request with a clear description of what you've done. Be sure to include relevant details, such as any bugs fixed or features added.


### License
SmartProfiler is licensed under the MIT License. See the LICENSE file for details.

