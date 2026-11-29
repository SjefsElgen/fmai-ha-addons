import ctypes
import hashlib
import json
import platform
import hmac
import io
import os
from pathlib import Path, PurePosixPath
import secrets
import tarfile
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP = "fmai_private_ha_shadow"
EXPECTED = Path(__file__).with_name("package.sha256").read_text().strip()
INGRESS = "172.30.32.2"
LIMIT = 128 * 1024
nonce = secrets.token_urlsafe(32)
lock = threading.Lock()


def exchange(source, destination):
    # Linux HA OS on the two supported architectures. Exchange is atomic and
    # retains the old directory in the persistent staging location.
    syscall_number = {"aarch64": 276, "x86_64": 316}.get(platform.machine())
    if syscall_number is None:
        raise OSError("Unsupported host architecture")
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.syscall(syscall_number, -100, os.fsencode(source),
                          -100, os.fsencode(destination), 2)
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def verify_previous(destination, previous):
    if destination.is_symlink() or not destination.is_dir():
        raise FileExistsError("Appmappen er ikke den godkjente versjonen.")
    actual = {}
    for path in destination.rglob("*"):
        if path.is_symlink():
            raise FileExistsError("Appmappen inneholder en ukjent lenke.")
        if path.is_dir():
            continue
        name = path.relative_to(destination).as_posix()
        if name not in previous or not path.is_file() or path.stat().st_size > LIMIT:
            raise FileExistsError("Appmappen inneholder ukjente filer.")
        actual[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != previous:
        raise FileExistsError("Den eksisterende pakken avviker fra forventet versjon.")


def prepare(body, addons):
    if not hmac.compare_digest(hashlib.sha256(body).hexdigest(), EXPECTED):
        raise ValueError("Pakken har feil sjekksum.")
    destination = addons / APP
    with tempfile.TemporaryDirectory(prefix=".fmai-shadow-upload-", dir=addons) as work:
        with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as archive:
            paths = set()
            for index, member in enumerate(archive):
                path = PurePosixPath(member.name)
                if (index >= 32 or len(path.parts) == 0 or path.parts[0] != APP or
                        ".." in path.parts or path in paths or
                        not (member.isdir() or member.isfile()) or member.size > LIMIT):
                    raise ValueError("Ugyldig pakkestruktur.")
                paths.add(path)
                output = Path(work, *path.parts)
                if member.isdir():
                    output.mkdir(parents=True, exist_ok=True)
                else:
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_bytes(archive.extractfile(member).read())
        source = Path(work, APP)
        if not (source / "config.json").is_file():
            raise ValueError("Mangler appkonfigurasjon.")
        manifest = source / ".previous-files.json"
        previous = json.loads(manifest.read_text())
        manifest.unlink()
        verify_previous(destination, previous)
        backup = addons / ".fmai-shadow-backup-0.1.1"
        if os.path.lexists(backup):
            raise FileExistsError("En tidligere sikkerhetskopi finnes allerede.")
        source.rename(backup)
        try:
            exchange(backup, destination)
        except OSError:
            backup.rename(source)
            raise


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, message, content_type="text/plain; charset=utf-8"):
        encoded = message.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        if self.client_address[0] != INGRESS or self.path != "/":
            return self.reply(404, "Fant ikke siden.")
        self.reply(200, f"""<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1">
<title>FMAI privat opplasting</title>
<style>:root{{color-scheme:light dark}}body{{background:Canvas;color:CanvasText;font:1rem system-ui;margin:1.25rem}}button,input{{font:inherit;margin-block:.5rem}}</style>
<h1>Legg inn privat skyggeapp</h1>
<input id=file type=file accept=".gz"><button id=send>Last opp</button>
<p id=result role=status></p>
<script>
const file = document.getElementById('file');
const send = document.getElementById('send');
const result = document.getElementById('result');
send.onclick = async () => {{
 if (!file.files.length) return;
 send.disabled = true;
 try {{
  const response = await fetch('./upload', {{
   method:'POST', body:new Blob(['{nonce}', file.files[0]], {{type:'application/octet-stream'}})
  }});
  result.textContent = await response.text();
  if (!response.ok) send.disabled = false;
 }} catch {{ result.textContent = 'Kunne ikke bekrefte opplastingen.'; send.disabled = false; }}
}};
</script>""", "text/html; charset=utf-8")

    def do_POST(self):
        global nonce
        if self.client_address[0] != INGRESS or self.path != "/upload":
            return self.reply(404, "Fant ikke siden.")
        if not lock.acquire(blocking=False):
            return self.reply(409, "En opplasting pågår.")
        try:
            length = self.headers.get("Content-Length", "")
            if not length.isascii() or not length.isdecimal() or len(length) > 6:
                return self.reply(413, "Ugyldig pakkestørrelse.")
            size = int(length)
            if not nonce or not len(nonce) < size <= LIMIT + len(nonce):
                return self.reply(409, "Åpne skjemaet på nytt.")
            self.connection.settimeout(10)
            body = self.rfile.read(size)
            if not hmac.compare_digest(body[:len(nonce)], nonce.encode()):
                return self.reply(403, "Åpne skjemaet på nytt og prøv igjen.")
            try:
                prepare(body[len(nonce):], Path("/local_apps"))
                nonce = ""
            except (FileExistsError, ValueError) as error:
                return self.reply(409, str(error))
            except (OSError, tarfile.TarError) as error:
                print(f"FMAI_SHADOW_UPLOAD_STORAGE {type(error).__name__} errno={getattr(error, 'errno', None)}", flush=True)
                return self.reply(500, "Kunne ikke klargjøre appmappen.")
            self.reply(200, "Kildepakken er oppdatert. Appbutikken kan nå oppdateres.")
        finally:
            lock.release()


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8099), Handler).serve_forever()
