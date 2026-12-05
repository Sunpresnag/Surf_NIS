"""Private HTTP service with bounded, disposable model workers."""

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import BoundedSemaphore
from time import monotonic


ENGINE = Path(__file__).resolve().with_name("engine.py")
WORKER = [sys.executable, "-B", str(ENGINE)]
WORKER_ENV = os.environ | dict.fromkeys(
    ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS"), "1",
)
MAX_BODY = 2 * 1024 * 1024
BODY_SECONDS = 5
MODEL_SECONDS = 12
CONNECTION_SLOTS = 4
FIT_SLOTS = 1
BUSY = {"error": "Сервис занят. Повторите расчёт чуть позже."}


def encoded(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class ForecastServer(ThreadingHTTPServer):
    request_queue_size = 8

    def __init__(self, address):
        super().__init__(address, ForecastRequest)
        self.connection_slots = BoundedSemaphore(CONNECTION_SLOTS)
        self.fit_slots = BoundedSemaphore(FIT_SLOTS)

    def process_request(self, connection, address):
        if not self.connection_slots.acquire(blocking=False):
            body = encoded(BUSY)
            headers = (b"HTTP/1.0 503 Service Unavailable\r\nConnection: close\r\nCache-Control: no-store\r\n"
                       b"Content-Type: application/json; charset=utf-8\r\nRetry-After: 2\r\n"
                       + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii"))
            try:
                connection.settimeout(0.25)
                connection.sendall(headers + body)
            except OSError:
                pass
            finally:
                self.shutdown_request(connection)
            return
        try:
            super().process_request(connection, address)
        except BaseException:
            self.connection_slots.release()
            raise

    def process_request_thread(self, connection, address):
        try:
            super().process_request_thread(connection, address)
        finally:
            self.connection_slots.release()

    def handle_error(self, request, client_address):
        pass


class ForecastRequest(BaseHTTPRequestHandler):
    timeout = BODY_SECONDS
    server_version = "SurfForecast"
    sys_version = ""

    def log_message(self, format, *args):
        pass

    def send_json(self, status, payload):
        body = encoded(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        if status in (HTTPStatus.TOO_MANY_REQUESTS, HTTPStatus.SERVICE_UNAVAILABLE):
            self.send_header("Retry-After", "2")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        self.send_json(code, {"error": "Некорректный HTTP-запрос."})

    def do_GET(self):
        if self.path == "/healthz":
            self.send_json(HTTPStatus.OK, {"status": "ok"})
        else:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Адрес не найден."})

    def content_length(self):
        if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Encoding"):
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Передайте тело запроса без кодирования."})
            return None
        content_type = self.headers.get_all("Content-Type", [])
        if len(content_type) != 1 or self.headers.get_content_type() != "application/json":
            self.send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Используйте Content-Type: application/json."})
            return None
        lengths = self.headers.get_all("Content-Length", [])
        if not lengths:
            self.send_json(HTTPStatus.LENGTH_REQUIRED, {"error": "Укажите Content-Length."})
            return None
        value = lengths[0]
        if len(lengths) != 1 or not 1 <= len(value) <= 10 or not value.isascii() or not value.isdigit():
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Некорректный Content-Length."})
            return None
        length = int(value)
        if length > MAX_BODY:
            self.send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Размер запроса не должен превышать 2 МиБ."})
            return None
        return length

    def read_body(self, length):
        deadline = monotonic() + BODY_SECONDS
        body = bytearray()
        try:
            while len(body) < length:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                self.connection.settimeout(remaining)
                chunk = self.rfile.read1(min(length - len(body), 65_536))
                if not chunk:
                    break
                body.extend(chunk)
        finally:
            self.connection.settimeout(BODY_SECONDS)
        return bytes(body)

    def do_POST(self):
        if self.path != "/api/forecast":
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Адрес не найден."})
            return
        length = self.content_length()
        if length is None:
            return
        try:
            body = self.read_body(length)
        except TimeoutError:
            self.send_json(HTTPStatus.REQUEST_TIMEOUT, {"error": "Тело запроса передано слишком медленно."})
            return
        if len(body) != length:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Тело запроса передано не полностью."})
            return
        if not self.server.fit_slots.acquire(blocking=False):
            self.send_json(HTTPStatus.TOO_MANY_REQUESTS, BUSY)
            return
        try:
            result = subprocess.run(WORKER, input=body, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    env=WORKER_ENV, timeout=MODEL_SECONDS, check=False)
            if result.returncode not in (0, 2):
                raise RuntimeError
            response = json.loads(result.stdout)
            status = HTTPStatus.BAD_REQUEST if result.returncode == 2 else HTTPStatus.OK
        except subprocess.TimeoutExpired:
            status = HTTPStatus.SERVICE_UNAVAILABLE
            response = {"error": "Расчёт превысил лимит времени. Сократите файл."}
        except (OSError, RuntimeError, ValueError):
            status = HTTPStatus.INTERNAL_SERVER_ERROR
            response = {"error": "Не удалось рассчитать прогноз."}
        finally:
            self.server.fit_slots.release()
        self.send_json(status, response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=("127.0.0.1", "172.19.0.1"), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8793)
    args = parser.parse_args()
    try:
        subprocess.run([*WORKER, "--check"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, env=WORKER_ENV, timeout=MODEL_SECONDS, check=True)
    except (OSError, subprocess.SubprocessError):
        raise SystemExit("Forecast worker dependencies are unavailable. Install requirements.txt.") from None
    with ForecastServer((args.host, args.port)) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
