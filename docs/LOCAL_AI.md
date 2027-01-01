# Monitor local inference

Open **Connections → Local AI fleet** beside the view selector. From the existing performance dashboard, choose **View AI fleet**. **Back** returns to the screen you came from. The fleet view is read-only. A refresh never switches models, runs a benchmark or sends a prompt.

## Connect a llama.cpp server

Use the existing NodeHQ configuration. For example, for a server on the same machine, set these variables for the NodeHQ process.

```sh
LOCAL_LLM_URL=http://127.0.0.1:8080
LLAMA_MODEL_ALIAS="Llama 3.1"
```

Use the port of your own server. The alias is optional. For an opaque model blob, supply a public model family and version. The collector recognizes a limited set of public model names and otherwise displays **Local model**. It never sends an arbitrary filename, digest, host name or endpoint to the fleet view. Keep the alias current if you replace the blob.

With no URL, the fleet view says **Local AI is not configured** and skips all probes. The older performance tab remains optional and separate. It supports Ollama and has its own benchmark and usage features. This first fleet adapter supports llama.cpp only.

## Reading a card

- **Online** means the server reported activity data. **Unknown** means it returned model details without usable slot counts or activity metrics. **Idle** means no request is running and no queue is reported. **Stalled** means observed active work stopped progressing for the configured job threshold. **Offline** and **Timed out** clear model readings. The local machine can still report hardware.
- **Context** is capacity in tokens. **Decode** is output speed and **Prefill** is input processing speed, both in tokens per second. With Prometheus gauges enabled the card shows the reported rates. Otherwise it uses reported timings for a single active slot or compares consecutive active slot counters over elapsed time. A new request, model change or long gap needs a fresh baseline. Short requests can finish between polls.
- **Running** comes from slots or the processing gauge. **Queued** needs the deferred request gauge. When metrics are disabled a dash can be normal. Missing data never turns into a zero.
- **Memory** and **Storage** show used and total GiB. The standard host helper reports overall memory and system-volume space. It cannot attribute memory to models or report package power. The split bar requires separate model and system measurements. **Other** is the remaining used memory. CPU and GPU bars show load. Sensor support varies by machine, so a temperature can be absent.
- **Worker** identifies the head managing the requests. Demo shows synthetic exo and llama.cpp RPC pairs. Live discovery and remote worker adapters are future work.

## API and privacy

`GET /api/local-ai/fleet` uses dashboard authentication and returns `mode` and a `machines` array. An empty array means no configuration. Each entry contains the machine label, backend, role, optional head, status, model, context, rates, request counts and hardware readings. Unknown measurements are JSON null. Only admins can read this endpoint. Viewers see a view-only notice and the panel sends no request. There are no prompt bodies, task IDs, cumulative token counts, prices or savings in this response.

The visible view polls about three seconds after each response. It cancels on exit and pauses in the background. Tabs share one live scrape for 2.5 seconds per server process. The configured URL is server-side only. The adapter uses GET for metadata at `/props`, slot statistics at `/slots` and, when enabled, `/metrics`. It checks the model before and after each scrape. Only loopback endpoints share NodeHQ’s cached host readings. Demo mode and `?demo=1` skip live adapters entirely.

To add another backend, implement `Collector.collect` in [the fleet service](../nodehq/services/ai_fleet.py) and register it in `create_app`. Return one `Machine` for each node with a unique public label. Set a worker’s `head` to its head’s label. Keep hardware tied to its source and enforce a total deadline.

## Verification

Run `pytest -q tests/test_ai_fleet.py` for the API and collector cases. The required browser gate runs `verifyAIFleet` at desktop, portrait and landscape sizes. [View the screenshot gallery](media/pr-proof/v1.4-local-ai/README.md).
