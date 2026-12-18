# ruff: noqa: E501
from __future__ import annotations

import argparse
import base64
import multiprocessing
import os
import socket
import sys
import threading
import time
import urllib.request
from contextlib import suppress
from pathlib import Path
from typing import Any

from sports_analyst.desktop.config import DesktopConfigStore


def _run_desktop_worker(settings: Any, stop_event: Any, settings_updates: Any = None) -> None:
    """Process target kept at module scope for Windows spawn/PyInstaller."""
    from sports_analyst.worker import run_worker

    run_worker(settings, stop_event=stop_event, settings_updates=settings_updates)


def _setup_icon_data_uri() -> str:
    """Embed the product logo because the setup page is shown before the web server starts."""
    candidates = []
    if bundle_root := getattr(sys, "_MEIPASS", None):
        candidates.append(Path(bundle_root) / "frontend" / "dist" / "favicon.svg")
    candidates.append(Path(__file__).resolve().parents[3] / "frontend" / "public" / "favicon.svg")
    for candidate in candidates:
        if candidate.is_file():
            encoded = base64.b64encode(candidate.read_bytes()).decode("ascii")
            return f"data:image/svg+xml;base64,{encoded}"
    return ""


SETUP_ICON_DATA_URI = _setup_icon_data_uri()

SETUP_HTML = """
<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Open Sports Analyst Setup</title><style>
:root{color-scheme:dark;font-family:Inter,Segoe UI,sans-serif;background:#06131f;color:#edf7ff}
*{box-sizing:border-box}[hidden]{display:none!important}body{margin:0;min-height:100vh;display:grid;place-items:center;padding:32px;background:radial-gradient(circle at 80% 0,#15394a 0,transparent 38%),#06131f}
main{width:min(820px,100%);border:1px solid #29495d;background:#0a1c2c;padding:34px;box-shadow:0 24px 80px #0008}
.eyebrow{color:#68e0c3;font:12px Consolas,monospace;letter-spacing:.14em}.heading{display:flex;gap:18px;align-items:center;margin-bottom:28px}.mark{width:58px;height:58px}
h1{font-size:29px;margin:5px 0 3px}p{color:#a7bfd0;line-height:1.5;margin:0}.grid{display:grid;grid-template-columns:1fr 1fr;gap:15px;margin:26px 0}
label{display:grid;gap:6px;color:#d7e5ee;font-size:12px}.wide{grid-column:1/-1}.provider-fields{display:contents}.field-name{display:flex;align-items:baseline;gap:6px}.required{color:#68e0c3;font-weight:700}.optional{color:#829cab;font-weight:400}.hint{color:#8faaba;font-size:11px;line-height:1.45;margin-top:-1px}.field-key .hint{color:#b9cbd5}.form-note{grid-column:1/-1;color:#8faaba;font-size:11px;margin:-3px 0 0}.form-note .required{margin-right:3px}input,select{width:100%;border:1px solid #31556a;background:#071625;color:#eef8ff;padding:11px 12px;outline:none}
input:focus,select:focus{border-color:#68e0c3;box-shadow:0 0 0 2px #68e0c322}.actions{display:flex;justify-content:space-between;gap:12px;align-items:center}
input:invalid:not(:placeholder-shown){border-color:#d88b62}button{border:1px solid #376276;background:#10283a;color:#eaf7ff;padding:11px 18px;cursor:pointer}button.primary{background:#68e0c3;color:#03211b;border-color:#68e0c3;font-weight:700}
#status{min-height:20px;color:#f0ad78;font-size:12px}@media(max-width:620px){.grid{grid-template-columns:1fr}.wide{grid-column:auto}}
</style></head><body><main>
<div class="heading"><img class="mark" src="__SETUP_ICON_DATA_URI__" alt="Open Sports Analyst logo"><div><span class="eyebrow">FIRST-RUN SETUP</span><h1>Open Sports Analyst</h1><p>Configure a model provider, or continue in deterministic mode and change this later.</p></div></div>
<form id="setup"><div class="grid">
<label><span class="field-name">Provider <span class="required" aria-hidden="true">*</span></span><select name="MODEL_PROVIDER" id="provider" required><option value="azure_foundry">Azure Foundry</option><option value="ollama">Ollama</option></select></label>
<p class="form-note"><span class="required" aria-hidden="true">*</span> Required field</p>
<div class="provider-fields azure" data-provider="azure_foundry">
<label><span class="field-name">Analysis model <span class="required" aria-hidden="true">*</span></span><input name="MODEL" placeholder="e.g. gpt-5.6-luna" required></label>
<label><span class="field-name">Reasoning effort <span class="optional">Optional</span></span><select name="REASONING_EFFORT"><option>medium</option><option>low</option><option>high</option><option>xhigh</option></select></label>
<label class="wide"><span class="field-name">Foundry endpoint <span class="required" aria-hidden="true">*</span></span><input name="FOUNDRY_ENDPOINT" type="url" placeholder="https://…openai.azure.com/openai/v1/" required><span class="hint">The endpoint for your Azure Foundry resource; it must end with /openai/v1/.</span></label>
<label class="wide field-key"><span class="field-name">Foundry API key <span class="required">Required unless already authenticated</span></span><input name="FOUNDRY_API_KEY" type="password" autocomplete="off" placeholder="Enter an API key or use your existing Azure sign-in"><span class="hint">Leave blank only if you have already authenticated to this specific Azure Foundry resource. If entered, the key is stored securely in Windows Credential Manager.</span></label>
</div>
<div class="provider-fields ollama" data-provider="ollama" hidden>
<label class="wide"><span class="field-name">Ollama URL <span class="required" aria-hidden="true">*</span></span><input name="OLLAMA_BASE_URL" type="url" value="http://127.0.0.1:11434" required><span class="hint">The address of the Ollama service running on this computer or your network.</span></label>
<label class="wide"><span class="field-name">Ollama model <span class="required" aria-hidden="true">*</span></span><input name="OLLAMA_MODEL" value="qwen3:32b" required><span class="hint">Use the exact name shown by Ollama, including its tag when applicable.</span></label>
</div>
<label class="wide"><span class="field-name">Chat model <span class="optional">Optional</span></span><input name="CHAT_MODEL" placeholder="Defaults to the provider's analysis model"><span class="hint">Only needed if summaries and follow-up responses should use a different model.</span></label>
</div><div id="status"></div><div class="actions"><button type="button" id="skip">Use deterministic mode</button><button class="primary" type="submit">Save and launch</button></div></form>
</main><script>
const form=document.querySelector('#setup'), provider=document.querySelector('#provider'), status=document.querySelector('#status');
function fields(){document.querySelectorAll('[data-provider]').forEach(group=>{const active=group.dataset.provider===provider.value;group.hidden=!active;group.querySelectorAll('input, select').forEach(control=>control.disabled=!active)})}
provider.addEventListener('change',fields);fields();
async function save(payload){status.textContent='Starting the local analysis service…';try{const result=await window.pywebview.api.save_configuration(payload);if(!result.ok)throw new Error(result.error);location.replace(`${result.url}/?desktop=1`)}catch(error){status.textContent=String(error)}}
form.addEventListener('submit',event=>{event.preventDefault();save(Object.fromEntries(new FormData(form).entries()))});
document.querySelector('#skip').addEventListener('click',()=>save({MODEL_PROVIDER:'azure_foundry',MODEL:'',CHAT_MODEL:'',FOUNDRY_ENDPOINT:''}));
</script></body></html>
""".replace("__SETUP_ICON_DATA_URI__", SETUP_ICON_DATA_URI)


STARTUP_HTML = """
<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Opening Open Sports Analyst</title><style>
:root{color-scheme:dark;font-family:Segoe UI,system-ui,sans-serif;background:#06131f;color:#edf7ff}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;padding:28px;background:radial-gradient(circle at 75% 0,#15394a 0,transparent 42%),#06131f}
main{width:min(620px,100%);padding:clamp(24px,5vw,48px);border:1px solid #29495d;background:#0a1c2c;box-shadow:0 24px 80px #0008}
.brand{display:flex;align-items:center;gap:16px;margin-bottom:34px}.brand img{width:64px;height:64px}.brand strong{display:block;font-size:21px}.brand span{display:block;color:#a7bfd0;letter-spacing:.13em;text-transform:uppercase}
.eyebrow{color:#68e0c3;font:12px Consolas,monospace;letter-spacing:.12em}h1{font-size:clamp(27px,4vw,38px);line-height:1.15;margin:12px 0 12px}p{color:#a7bfd0;line-height:1.5;margin:0 0 28px}
.track{height:6px;background:#1c3041;overflow:hidden}.track span{display:block;width:8%;height:100%;background:#68e0c3;transition:width .3s ease}
#status{min-height:3em;margin:20px 0 0;color:#dbe8ee;line-height:1.5}button{margin-top:16px;padding:10px 16px;border:1px solid #68e0c3;background:#10283a;color:#edf7ff;cursor:pointer}[hidden]{display:none!important}
</style></head><body><main role="status" aria-live="polite">
<div class="brand"><img src="__SETUP_ICON_DATA_URI__" alt=""><div><strong>Open Sports</strong><span>Analyst</span></div></div>
<span class="eyebrow">Getting Ready</span><h1>Preparing your workspace</h1>
<p>Opening your sports library and setting up the tools for your next analysis.</p>
<div class="track" aria-hidden="true"><span id="bar"></span></div>
<div id="status">Starting Open Sports Analyst…</div>
<button id="retry" type="button" hidden>Try Again</button>
</main><script>
const status=document.querySelector('#status'),bar=document.querySelector('#bar'),retry=document.querySelector('#retry');
let polling=false,timer;
async function update(){if(polling)return;polling=true;try{const state=await window.pywebview.api.startup_status();status.textContent=state.message;bar.style.width=`${Math.min(95,8+state.step*18)}%`}catch{}finally{polling=false}}
async function launch(){retry.hidden=true;status.textContent='Starting Open Sports Analyst…';timer=setInterval(update,350);try{const result=await window.pywebview.api.start_desktop();clearInterval(timer);if(!result.ok)throw new Error(result.error);status.textContent='Opening your workspace…';bar.style.width='100%';location.replace(`${result.url}/?desktop=1`)}catch(error){clearInterval(timer);status.textContent=`Could not open the app: ${error.message||error}`;retry.hidden=false}}
retry.addEventListener('click',launch);
window.addEventListener('pywebviewready',launch,{once:true});
</script></body></html>
""".replace("__SETUP_ICON_DATA_URI__", SETUP_ICON_DATA_URI)


class DesktopController:
    def __init__(
        self,
        config_store: DesktopConfigStore | None = None,
        *,
        allow_configuration: bool = False,
        worker_context: Any | None = None,
    ) -> None:
        self.config_store = config_store or DesktopConfigStore()
        self.allow_configuration = allow_configuration or not self.config_store.setup_complete
        self.server: Any = None
        self.server_thread: threading.Thread | None = None
        self.socket: socket.socket | None = None
        self.worker_context = worker_context
        self.worker_process: Any = None
        self.worker_stop: Any = None
        self.worker_settings: Any = None
        self.url = ""
        self.startup_step = 0
        self.startup_message = "Starting Open Sports Analyst…"

    def _set_startup_stage(self, message: str) -> None:
        self.startup_step += 1
        self.startup_message = message

    def startup_status(self) -> dict[str, str | int]:
        return {"step": self.startup_step, "message": self.startup_message}

    def start_desktop(self) -> dict[str, str | bool]:
        try:
            return {"ok": True, "url": self.start_server()}
        except Exception as error:
            self.startup_message = "Startup could not finish"
            return {"ok": False, "error": str(error)}

    def start_server(self) -> str:
        if self.url:
            return self.url

        import uvicorn

        from sports_analyst.api import create_app
        from sports_analyst.application.service import AnalystApplication
        from sports_analyst.config import get_settings

        # Desktop jobs always use the private AppData SQLite ledger. Ignore
        # cloud/self-hosting backend variables inherited from a developer shell.
        self._set_startup_stage("Reading your desktop settings")
        settings = get_settings().model_copy(update={"job_backend": "sqlite", "persistence_backend": "local"})
        application = AnalystApplication(settings, startup_progress=self._set_startup_stage)
        from sports_analyst.desktop.config import DesktopModelSettingsStore

        application.model_settings_store = DesktopModelSettingsStore(self.config_store)
        # The worker runs analyses in its own process; send it provider changes made in the app.
        application.model_settings_listeners.append(self._send_model_settings)
        self._set_startup_stage("Starting the local app")

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = int(listener.getsockname()[1])
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(application),
                host="127.0.0.1",
                port=port,
                log_level="info",
                access_log=False,
                # A PyInstaller windowed executable has no stderr stream.
                # Uvicorn's default color formatter probes stderr.isatty()
                # during construction and otherwise prevents desktop startup.
                log_config=None,
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, name="sports-analyst-api", daemon=True)
        self.socket, self.server, self.server_thread = listener, server, thread
        self.url = f"http://127.0.0.1:{port}"
        thread.start()
        self._wait_until_ready()
        self._set_startup_stage("Starting background analysis")
        self._start_worker_if_configured(settings)
        self._set_startup_stage("Opening your workspace")
        return self.url

    def _start_worker_if_configured(self, settings: Any) -> None:
        if settings.job_backend != "sqlite" or (self.worker_process is not None and self.worker_process.is_alive()):
            return
        context = self.worker_context or multiprocessing.get_context("spawn")
        stop_event = context.Event()
        self.worker_settings = context.Queue()
        process = context.Process(
            target=_run_desktop_worker,
            args=(settings, stop_event, self.worker_settings),
            name="sports-analyst-worker",
            daemon=False,
        )
        process.start()
        self.worker_stop, self.worker_process = stop_event, process

    def _send_model_settings(self, settings: Any) -> None:
        from sports_analyst.model_settings import MODEL_FIELDS

        if self.worker_settings is not None:
            # A local pipe to the worker process; nothing is written to disk.
            self.worker_settings.put({field: getattr(settings, field) for field in MODEL_FIELDS})

    def save_configuration(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            if not self.allow_configuration:
                raise PermissionError("Configuration changes are not enabled for this session")
            self.config_store.save(payload)
            self.config_store.load_environment(overwrite=True)
            self.allow_configuration = False
            return {"ok": True, "url": self.start_server()}
        except Exception as error:
            return {"ok": False, "error": str(error)}

    def stop(self) -> None:
        if self.worker_stop is not None:
            self.worker_stop.set()
        if self.server is not None:
            self.server.should_exit = True
        if self.server_thread is not None and self.server_thread.is_alive():
            self.server_thread.join(timeout=5)
        if self.socket is not None:
            with suppress(OSError):
                self.socket.close()
        if self.worker_process is not None:
            self.worker_process.join(timeout=8)
            if self.worker_process.is_alive():
                self.worker_process.terminate()
                self.worker_process.join(timeout=3)
            with suppress(ValueError):
                self.worker_process.close()
        self.worker_process = self.worker_stop = self.worker_settings = None
        self.server = self.server_thread = self.socket = None
        self.url = ""

    def _wait_until_ready(self, timeout: float = 30) -> None:
        deadline = time.monotonic() + timeout
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{self.url}/api/health", timeout=1) as response:
                    if response.status == 200:
                        return
            except Exception as error:
                last_error = error
                time.sleep(0.1)
        self.stop()
        raise RuntimeError(f"The local analysis service did not start: {last_error}")


APPLICATION_TITLE = "Open Sports Analyst"


def main(argv: list[str] | None = None) -> None:
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(description="Launch Open Sports Analyst as a Windows desktop application.")
    parser.add_argument("--configure", action="store_true", help="Open first-run model configuration again.")
    parser.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    arguments = parser.parse_args(argv)
    config_store = DesktopConfigStore()
    config_store.load_environment()
    controller = DesktopController(config_store, allow_configuration=arguments.configure)
    if arguments.smoke_test:
        try:
            # These imports are deliberately exercised by the packaged smoke
            # test. The worker import is lazy in normal operation and could
            # otherwise disappear from a frozen desktop build.
            from sports_analyst.worker import run_worker  # noqa: F401
            from sports_analyst.desktop.dependencies import check_runtime_dependencies

            check_runtime_dependencies()
            controller.start_server()
            controller.stop()
        except Exception:
            if log_path := os.getenv("SPORTS_ANALYST_SMOKE_LOG"):
                import traceback

                Path(log_path).write_text(traceback.format_exc(), encoding="utf-8")
            raise
        return

    import webview

    initial_content: dict[str, str] = {"html": STARTUP_HTML if config_store.setup_complete and not arguments.configure else SETUP_HTML}
    window = webview.create_window(
        APPLICATION_TITLE,
        js_api=controller,
        width=1440,
        height=900,
        min_size=(1024, 700),
        background_color="#06131f",
        **initial_content,
    )
    window.events.closed += controller.stop
    webview.start(debug=False)

if __name__ == "__main__":
    main()
