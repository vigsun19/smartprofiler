# SmartProfiler

**SmartProfiler** is a comprehensive Python library designed to help you profile and optimize your code by tracking **execution time, disk I/O, memory usage, network I/O, and function call counts**, and to profile **local LLM inference** (latency, tokens/sec and memory for models running on your own machine). It provides an all-in-one solution for performance analysis, complete with integrated visualization to make sense of your profiling data. Whether you're debugging bottlenecks, optimizing resource usage, or monitoring function calls, SmartProfiler offers a simple and efficient toolset for your needs.

**[GitHub Repository](https://github.com/vigsun19/smartprofiler)**

## Why SmartProfiler?

- **Multi-Faceted Profiling**: Profile execution time, disk I/O, memory usage, network I/O, and function calls in a single library, reducing the need for multiple tools.
- **Integrated Visualization**: Generate normalized bar charts with a single command to visualize performance metrics across different sections of your code.
- **Flexible Profiling**: Use decorators or context managers to profile at the function, block, or line level with minimal setup.
- **Lightweight**: Designed to introduce minimal performance overhead while providing accurate profiling data.
- **Detailed Logging**: Integration with Python's logging framework for real-time insights into your code's performance.
- **Private LLM Profiling**: Measure and compare local models without prompts or outputs leaving your machine.

## Features

- **Function-Level Profiling**: Profile functions for execution time, disk writes, memory usage, network activity, and call counts using decorators.
- **Block and Line Profiling**: Profile specific code blocks or individual lines using context managers.
- **Advanced Visualization**: Generate highly customizable, interactive plots. Filter metrics by value, exclude zeros, customize bar colors, and use a logarithmic scale to make sense of your data.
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

### Requirements:

- Python 3.8 or higher
- Dependencies: matplotlib, numpy, requests, psutil
- LLM profiling: a running [Ollama](https://ollama.com) server with at least one model pulled (e.g. `ollama pull llama3.2`)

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

### 2. Advanced Visualization Examples

SmartProfiler's `plot_profiling_stats` function allows you to create powerful, customized visualizations from your profiling data. Instead of passing profiler objects, you pass a list of collected statistics, giving you more control over what you display.

First, let's generate some sample data:

```python
from smartprofiler import CPUProfiler, MemoryProfiler, plot_profiling_stats

# Initialize profilers
cpu_profiler = CPUProfiler()
mem_profiler = MemoryProfiler()

# Profile a few functions
@cpu_profiler.profile_function
@mem_profiler.profile_function
def fast_function():
    _ = [i*i for i in range(1000)]

@cpu_profiler.profile_function
@mem_profiler.profile_function
def slow_function():
    sum(i for i in range(10**6))

# Run functions
fast_function()
slow_function()

# Combine stats into a single list
all_stats = cpu_profiler.get_stats() + mem_profiler.get_stats()
```

Now, you can use `plot_profiling_stats` with different options to explore the data.

**Note:** Each plot is displayed in an interactive window. You must close the current plot window to see the next one.

### 2.1 Default Plot

By default, metrics with zero values are excluded to keep the plot clean.

```python
plot_profiling_stats(
    all_stats,
    title="Default Profile (Zeros Excluded)"
)
```

### 2.2 Filtering by Threshold

Focus on significant metrics by setting a threshold. This example only shows metrics where `execution_time` is greater than 0.1 seconds.

```python
plot_profiling_stats(
    all_stats,
    title="Profile filtered by Execution Time > 0.1s",
    metric_threshold={'execution_time': 0.1}
)
```

### 2.3 Using Logarithmic Scale and Custom Colors

For data with a wide range of values, a logarithmic scale can be very effective. You can also customize the bar colors.

```python
plot_profiling_stats(
    all_stats,
    title="Profile with Log Scale and Custom Colors",
    use_log_scale=True,
    bar_colors=['#2a9d8f', '#e9c46a', '#f4a261', '#e76f51']
)
```

### 2.4 Including Zero-Value Metrics

If you need to see all metrics, including those with zero values, set `exclude_zero=False`.

```python
plot_profiling_stats(
    all_stats,
    title="Profile Including All Metrics (with Zeros)",
    exclude_zero=False
)
```

See `examples/examples_visualization.py` for more detailed examples.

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

