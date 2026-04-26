import argparse
import mimetypes
import os
import socket
import threading
from datetime import datetime, timezone
from email.utils import formatdate, parsedate_to_datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit


SERVER_NAME = "Comp2322SimpleServer/1.0"
BUFFER_SIZE = 65536
STATUS_TEXT = {
    200: "OK",
    304: "Not Modified",
    400: "Bad Request",
    403: "Forbidden",
    404: "File Not Found",
}


class HttpError(Exception):
    def __init__(self, status_code: int, message: str | None = None):
        super().__init__(message or STATUS_TEXT[status_code])
        self.status_code = status_code
        self.message = message or STATUS_TEXT[status_code]


class Request:
    def __init__(self, method: str, target: str, version: str, headers: dict[str, str]):
        self.method = method
        self.target = target
        self.version = version
        self.headers = headers


class ThreadedWebServer:
    def __init__(self, host: str, port: int, root: Path, log_file: Path):
        self.host = host
        self.port = port
        self.root = root.resolve()
        self.log_file = log_file
        self.log_lock = threading.Lock()

    def serve_forever(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server_socket:
            server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server_socket.bind((self.host, self.port))
            server_socket.listen(20)
            print(f"Serving {self.root} on http://{self.host}:{self.port}")

            while True:
                client_socket, client_address = server_socket.accept()
                worker = threading.Thread(
                    target=self.handle_client,
                    args=(client_socket, client_address),
                    daemon=True,
                )
                worker.start()

    def handle_client(self, client_socket: socket.socket, client_address: tuple[str, int]) -> None:
        buffer = b""
        with client_socket:
            client_socket.settimeout(10)
            keep_alive = True

            while keep_alive:
                request = None
                try:
                    request, buffer = self.read_request(client_socket, buffer)
                    response = self.build_response(request)
                except socket.timeout:
                    break
                except ConnectionError:
                    break
                except HttpError as error:
                    response = self.error_response(error.status_code, close_connection=True)
                except Exception:
                    response = self.error_response(400, close_connection=True)

                try:
                    client_socket.sendall(response["raw"])
                except OSError:
                    break

                logged_target = request.target if request else "-"
                self.write_log(
                    client_ip=client_address[0],
                    target=logged_target,
                    status_code=response["status_code"],
                    response_type=response["content_type"],
                )
                keep_alive = response["keep_alive"]

    def read_request(self, client_socket: socket.socket, buffer: bytes) -> tuple[Request, bytes]:
        while b"\r\n\r\n" not in buffer:
            chunk = client_socket.recv(BUFFER_SIZE)
            if not chunk:
                raise ConnectionError("Client disconnected")
            buffer += chunk

        header_block, buffer = buffer.split(b"\r\n\r\n", 1)
        lines = header_block.decode("iso-8859-1").split("\r\n")
        if not lines:
            raise HttpError(400)

        parts = lines[0].split()
        if len(parts) != 3:
            raise HttpError(400)

        method, target, version = parts
        if version not in {"HTTP/1.0", "HTTP/1.1"}:
            raise HttpError(400)

        headers: dict[str, str] = {}
        for line in lines[1:]:
            if not line or ":" not in line:
                raise HttpError(400)
            name, value = line.split(":", 1)
            headers[name.strip().lower()] = value.strip()

        return Request(method.upper(), target, version, headers), buffer

    def build_response(self, request: Request) -> dict[str, object]:
        if request.method not in {"GET", "HEAD"}:
            raise HttpError(400, "Unsupported Method")

        close_connection = self.should_close(request)
        file_path = self.resolve_target(request.target)
        last_modified = file_path.stat().st_mtime

        if self.not_modified(request, last_modified):
            raw = self.compose_response(
                status_code=304,
                headers={
                    "Date": http_date_now(),
                    "Server": SERVER_NAME,
                    "Connection": "close" if close_connection else "keep-alive",
                    "Last-Modified": http_date(last_modified),
                },
                body=b"",
            )
            return {
                "raw": raw,
                "status_code": 304,
                "keep_alive": not close_connection,
                "content_type": "text/plain",
            }

        body = file_path.read_bytes()
        content_type = guess_content_type(file_path)
        headers = {
            "Date": http_date_now(),
            "Server": SERVER_NAME,
            "Connection": "close" if close_connection else "keep-alive",
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
            "Last-Modified": http_date(last_modified),
        }
        response_body = b"" if request.method == "HEAD" else body

        return {
            "raw": self.compose_response(200, headers, response_body),
            "status_code": 200,
            "keep_alive": not close_connection,
            "content_type": content_type,
        }

    def should_close(self, request: Request) -> bool:
        connection = request.headers.get("connection", "").lower()
        if request.version == "HTTP/1.1":
            return connection == "close"
        return connection != "keep-alive"

    def resolve_target(self, target: str) -> Path:
        path_part = urlsplit(target).path
        decoded_path = unquote(path_part or "/")
        relative_path = decoded_path.lstrip("/")
        candidate = (self.root / relative_path).resolve()

        if self.root not in [candidate, *candidate.parents]:
            raise HttpError(403)

        if candidate.is_dir():
            candidate = (candidate / "index.html").resolve()

        if self.root not in [candidate, *candidate.parents]:
            raise HttpError(403)

        if not candidate.exists():
            raise HttpError(404)
        if not candidate.is_file():
            raise HttpError(403)
        if not os.access(candidate, os.R_OK):
            raise HttpError(403)

        return candidate

    def not_modified(self, request: Request, last_modified: float) -> bool:
        header_value = request.headers.get("if-modified-since")
        if not header_value:
            return False
        try:
            request_time = parsedate_to_datetime(header_value)
        except (TypeError, ValueError, IndexError):
            raise HttpError(400, "Invalid If-Modified-Since Header")

        if request_time.tzinfo is None:
            request_time = request_time.replace(tzinfo=timezone.utc)
        else:
            request_time = request_time.astimezone(timezone.utc)

        modified_time = datetime.fromtimestamp(last_modified, tz=timezone.utc).replace(microsecond=0)
        request_time = request_time.replace(microsecond=0)
        return modified_time <= request_time

    def error_response(self, status_code: int, close_connection: bool) -> dict[str, object]:
        message = STATUS_TEXT[status_code]
        body = (
            "<html><head><title>{0} {1}</title></head>"
            "<body><h1>{0} {1}</h1></body></html>"
        ).format(status_code, message).encode("utf-8")
        raw = self.compose_response(
            status_code=status_code,
            headers={
                "Date": http_date_now(),
                "Server": SERVER_NAME,
                "Connection": "close" if close_connection else "keep-alive",
                "Content-Type": "text/html; charset=utf-8",
                "Content-Length": str(len(body)),
            },
            body=body,
        )
        return {
            "raw": raw,
            "status_code": status_code,
            "keep_alive": not close_connection,
            "content_type": "text/html",
        }

    def compose_response(self, status_code: int, headers: dict[str, str], body: bytes) -> bytes:
        status_line = f"HTTP/1.1 {status_code} {STATUS_TEXT[status_code]}\r\n"
        header_lines = "".join(f"{name}: {value}\r\n" for name, value in headers.items())
        return status_line.encode("ascii") + header_lines.encode("ascii") + b"\r\n" + body

    def write_log(self, client_ip: str, target: str, status_code: int, response_type: str) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"{client_ip} [{timestamp}] {target} {status_code} {response_type}\n"
        with self.log_lock:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            with self.log_file.open("a", encoding="utf-8") as handle:
                handle.write(line)


def http_date(timestamp: float) -> str:
    return formatdate(timestamp, usegmt=True)


def http_date_now() -> str:
    return http_date(datetime.now(tz=timezone.utc).timestamp())


def guess_content_type(file_path: Path) -> str:
    content_type, _ = mimetypes.guess_type(file_path.name)
    return content_type or "application/octet-stream"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Simple multi-threaded HTTP server")
    parser.add_argument("--host", default="127.0.0.1", help="IP address to bind")
    parser.add_argument("--port", type=int, default=8080, help="Port number")
    parser.add_argument("--root", default="www", help="Directory for static files")
    parser.add_argument("--log", default="logs/access.log", help="Access log path")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    root = Path(args.root)
    log_file = Path(args.log)
    root.mkdir(parents=True, exist_ok=True)
    server = ThreadedWebServer(args.host, args.port, root, log_file)
    server.serve_forever()


if __name__ == "__main__":
    main()
