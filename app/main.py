import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, Dict, List

import psutil
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

import logging
import time


# Настройка логирования

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    warmup_cpu_percent()
    yield


app = FastAPI(title="Server Monitor", lifespan=lifespan)

HOST_ROOT_PATH = os.getenv("HOST_ROOT_PATH", "/")


def bytes_to_gb(value: int) -> float:
    return round(value / (1024**3), 2)

# Получаем статистику по CPU
def get_cpu_stats() -> Dict[str, Any]:
    return {
        "percent": psutil.cpu_percent(interval=None),
        "count_logical": psutil.cpu_count(logical=True),
        "count_physical": psutil.cpu_count(logical=False),
        "load_avg": os.getloadavg() if hasattr(os, "getloadavg") else None,
    }

# Получаем статистику по памяти
def get_memory_stats() -> Dict[str, Any]:
    vm = psutil.virtual_memory()
    return {
        "total_gb": bytes_to_gb(vm.total),
        "used_gb": bytes_to_gb(vm.used),
        "available_gb": bytes_to_gb(vm.available),
        "percent": vm.percent,
    }

# Получаем статистику по диску для указанного в HOST_ROOT_PATH пути
def get_disk_stats(path: str = HOST_ROOT_PATH) -> Dict[str, Any]:
    du = psutil.disk_usage(path)
    return {
        "path": path,
        "total_gb": bytes_to_gb(du.total),
        "used_gb": bytes_to_gb(du.used),
        "free_gb": bytes_to_gb(du.free),
        "percent": du.percent,
    }

# Получаем топ процессов по CPU и памяти
def get_top_processes(limit: int = 5) -> List[Dict[str, Any]]:
    processes = []

    procs = []
    for proc in psutil.process_iter():
        try:
            proc.cpu_percent(None)
            procs.append(proc)
        except (psutil.Error, OSError):
            continue

    time.sleep(0.2)

    for proc in procs:
        try:
            info = proc.as_dict(
                attrs=[
                    "pid",
                    "name",
                    "username",
                    "memory_percent",
                    "memory_info",
                    "status",
                ]
            )

            rss = info["memory_info"].rss if info.get("memory_info") else 0

            processes.append(
                {
                    "pid": info["pid"],
                    "name": info["name"],
                    "username": info["username"],
                    "status": info["status"],
                    "cpu_percent": round(proc.cpu_percent(None), 2),
                    "memory_percent": round(info["memory_percent"], 2),
                    "memory_rss_mb": round(rss / (1024**2), 2),
                }
            )
        except (psutil.Error, OSError):
            continue

    processes.sort(
        key=lambda p: (p["cpu_percent"], p["memory_rss_mb"]),
        reverse=True,
    )

    return processes[:limit]


def warmup_cpu_percent() -> None:
    # Первый вызов cpu_percent у psutil часто возвращает 0.0 — прогреваем.
    psutil.cpu_percent(interval=None)
    for proc in psutil.process_iter():
        try:
            proc.cpu_percent(interval=None)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

# Собираем все статистики в один JSON-совместимый словарь
def collect_stats() -> Dict[str, Any]:
    return {
        "cpu": get_cpu_stats(),
        "memory": get_memory_stats(),
        "disk": get_disk_stats(HOST_ROOT_PATH),
        "top_processes": get_top_processes(limit=5),
    }


@app.get("/")
async def root() -> HTMLResponse:
    html = """
    <!DOCTYPE html>
    <html lang="ru">
    <head>
        <meta charset="UTF-8" />
        <title>Server Monitor</title>
        <style>
            body {
                font-family: Arial, sans-serif;
                margin: 20px;
                background: #111;
                color: #eee;
            }
            pre {
                background: #1e1e1e;
                padding: 16px;
                border-radius: 8px;
                overflow: auto;
            }
        </style>
    </head>
    <body>
        <h1>Server Monitor</h1>
        <p>WebSocket: <code>/ws</code></p>
        <pre id="output">Подключение...</pre>

        <script>
            const output = document.getElementById("output");
            const protocol = location.protocol === "https:" ? "wss" : "ws";
            const ws = new WebSocket(`${protocol}://${location.host}/ws`);

            ws.onmessage = (event) => {
                const data = JSON.parse(event.data);
                output.textContent = JSON.stringify(data, null, 2);
            };

            ws.onopen = () => {
                output.textContent = "Подключено. Ожидаю данные...";
            };

            ws.onclose = () => {
                output.textContent = "WebSocket подключение закрыто.";
            };

            ws.onerror = () => {
                output.textContent = "Ошибка WebSocket.";
            };
        </script>
    </body>
    </html>
    """
    return HTMLResponse(html)


@app.websocket("/ws")
async def websocket_stats(websocket: WebSocket) -> None:
    await websocket.accept()
    logger.info("WebSocket клиент подключен")

    try:
        while True:
            payload = await asyncio.to_thread(collect_stats)
            await websocket.send_json(payload)
            await asyncio.sleep(1)

    except WebSocketDisconnect:
        logger.info("WebSocket клиент отключен")

    except Exception as exc:
        logger.exception("WebSocket стриминг не удался: %s", exc)

        try:
            await websocket.close()
        except Exception:
            logger.warning("Не удалось корректно закрыть Websocket")
