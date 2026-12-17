"""Loopback-only HTTP application used by both source runs and the packaged EXE."""

from __future__ import annotations

import csv
from email import policy
from email.parser import BytesParser
import io
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote
import uuid
import webbrowser

from .core import LocalRepository, classify, extract_fields, slugify, _extract_date, normalize
from .formats import extract_document, render_document_pages
from .vision import AI_DOWNLOAD_BYTES, LocalVisionOCR


MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 1024 * 1024


def _hidden_process_options() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def resource_path(relative: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / relative


def default_data_dir() -> Path:
    override = os.environ.get("OCR_LOCAL_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "OCRLocal"
    return Path.home() / ".local" / "share" / "OCRLocal"


def _validate_vision_field(field: dict, raw_value: str) -> str:
    value = " ".join(str(raw_value or "").split()).strip()[:300]
    if not value:
        return ""
    strategy = field.get("strategy", "label")
    if strategy == "date":
        return _extract_date(value)
    field_id = field.get("id")
    if field_id == "sexe":
        match = re.fullmatch(r"(?:SEXE\s*[:=-]?\s*)?([MF])", value, re.IGNORECASE)
        return match.group(1).upper() if match else ""
    if field_id == "nationalite" and not re.fullmatch(r"[A-ZÀ-Ÿ -]{2,24}", value, re.IGNORECASE):
        return ""
    if field_id == "numero_document" and not re.fullmatch(r"[A-Z0-9 -]{5,24}", value, re.IGNORECASE):
        return ""
    aliases = {slugify(str(alias)) for alias in field.get("aliases", [])}
    if slugify(value) in aliases:
        return ""
    if not _is_plausible_cni_field_value(field, value):
        return ""
    return value


def _is_plausible_cni_field_value(field: dict, raw_value: str) -> bool:
    """Reject obvious OCR spillover from nearby CNI labels and fields."""
    field_id = field.get("id")
    value = " ".join(str(raw_value or "").split()).strip()
    if not value:
        return False
    cni_field_ids = {
        "nom", "prenoms", "date_naissance", "lieu_naissance", "nationalite",
        "sexe", "numero_document", "date_expiration",
    }
    if field_id not in cni_field_ids:
        return True
    if field.get("strategy") == "date":
        return bool(_extract_date(value))

    tokens = slugify(value).split()
    blocked_fragments = (
        "carte", "identity", "document", "doc", "republique", "nationalite", "surname",
        "family", "given", "birth", "expiry", "expiration", "sex", "date",
    )
    if any(fragment in token for token in tokens for fragment in blocked_fragments):
        return False

    if field_id in {"nom", "prenoms"}:
        return len(value) <= 100 and any(char.isalpha() for char in value) and all(
            char.isalpha() or char.isspace() or char in "-'’."
            for char in value
        )
    if field_id == "lieu_naissance":
        if len(re.findall(r"\d+", value)) > 1 or any(token in {"fra", "m", "f"} for token in tokens):
            return False
        return len(value) <= 100 and any(char.isalpha() for char in value) and all(
            char.isalpha() or char.isspace() or char in "-'’.,0123456789"
            for char in value
        )
    if field_id == "nationalite":
        return len(tokens) <= 2 and bool(re.fullmatch(r"[A-ZÀ-Ÿ -]{2,24}", value, re.IGNORECASE))
    if field_id == "numero_document":
        return bool(re.search(r"\d", value))
    if field_id == "sexe":
        return bool(re.fullmatch(r"[MF]", value, re.IGNORECASE))
    return True


def _sanitize_cni_rule_fields(fields: dict, doc_type: dict | None) -> None:
    if not doc_type or doc_type.get("id") != "carte-identite-fr":
        return
    for field in doc_type.get("fields", []):
        entry = fields.get(field.get("id"), {})
        value = entry.get("value", "")
        if value and not _is_plausible_cni_field_value(field, value):
            entry.update(value="", confidence=0.0, source="")


def _merge_vision_suggestions(fields: dict, configured_fields: list[dict], suggestions: dict[str, str]) -> int:
    """Use vision values only when they agree with rules or fill a missing field."""
    applied = 0
    for field in configured_fields:
        field_id = field["id"]
        value = _validate_vision_field(field, suggestions.get(field_id, ""))
        if not value:
            continue
        previous_field = fields.get(field_id, {})
        if previous_field.get("source") == "mrz_checksum":
            continue
        previous = previous_field.get("value", "")
        same_as_ocr = bool(previous and normalize(previous) == normalize(value))
        if previous and not same_as_ocr and _is_plausible_cni_field_value(field, previous):
            continue
        fields[field_id]["value"] = value
        fields[field_id]["confidence"] = 0.9 if same_as_ocr else 0.4
        fields[field_id]["source"] = "vision_consensus" if same_as_ocr else "vision_ai"
        applied += 1
    return applied


class LocalTesseract:
    def __init__(self):
        configured = os.environ.get("TESSERACT_CMD")
        executable_name = "tesseract.exe" if os.name == "nt" else "tesseract"
        candidate_homes = [resource_path("tesseract"), resource_path("vendor/tesseract")]
        bundled_home = next((home for home in candidate_homes if (home / executable_name).is_file()), None)
        self.command = configured or (str(bundled_home / executable_name) if bundled_home else shutil.which("tesseract"))
        data_candidates = [home / "tessdata" for home in candidate_homes]
        if self.command:
            data_candidates.append(Path(self.command).resolve().parent / "tessdata")
        self.data_dir = next((path for path in data_candidates if path.is_dir()), None)
        self.languages: str | None = None
        self.error = ""
        if not self.command:
            self.error = "Tesseract introuvable. L’OCR d’images et de scans PDF est désactivé."
            return
        try:
            command = [self.command]
            if self.data_dir:
                command.extend(["--tessdata-dir", str(self.data_dir)])
            command.append("--list-langs")
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
                **_hidden_process_options(),
            )
            installed = set((result.stdout + "\n" + result.stderr).split())
            installed.discard("List")
            has_fra = "fra" in installed
            has_eng = "eng" in installed
            self.languages = "fra+eng" if has_fra and has_eng else ("fra" if has_fra else ("eng" if has_eng else None))
            if not self.languages:
                self.error = "Tesseract est présent, mais aucun modèle fra/eng n’a été trouvé."
        except (OSError, subprocess.SubprocessError) as error:
            self.error = f"Impossible de démarrer Tesseract : {error}"

    @property
    def available(self) -> bool:
        return bool(self.command and self.languages)

    def _correct_orientation(self, image: bytes) -> bytes:
        if not self.command or not self.data_dir:
            return image
        try:
            command = [
                self.command, "stdin", "stdout", "--tessdata-dir", str(self.data_dir),
                "-l", "osd", "--psm", "0",
            ]
            result = subprocess.run(
                command,
                input=image,
                capture_output=True,
                timeout=8,
                check=False,
                **_hidden_process_options(),
            )
            orientation = result.stdout.decode("utf-8", errors="replace") + result.stderr.decode("utf-8", errors="replace")
            rotation = re.search(r"Rotate:\s*(90|180|270)", orientation)
            confidence = re.search(r"Orientation confidence:\s*([\d.]+)", orientation)
            if not rotation or not confidence or float(confidence.group(1)) < 2.0:
                return image
            import pymupdf

            document = pymupdf.open(stream=image)
            page = document[0]
            pixmap = page.get_pixmap(
                matrix=pymupdf.Matrix(1, 1).prerotate(int(rotation.group(1))),
                alpha=False,
            )
            return pixmap.tobytes("png")
        except (ImportError, OSError, RuntimeError, ValueError, IndexError, subprocess.SubprocessError):
            return image

    @staticmethod
    def _text_from_tsv(output: bytes) -> str:
        try:
            rows = csv.DictReader(io.StringIO(output.decode("utf-8", errors="replace")), delimiter="\t")
            groups: dict[tuple[str, str, str, str], list[dict[str, int | str]]] = {}
            for row in rows:
                if row.get("level") != "5" or not row.get("text", "").strip():
                    continue
                key = (row["page_num"], row["block_num"], row["par_num"], row["line_num"])
                groups.setdefault(key, []).append({
                    "text": row["text"].strip(),
                    "left": int(row["left"]),
                    "top": int(row["top"]),
                    "width": int(row["width"]),
                    "height": int(row["height"]),
                })
        except (KeyError, TypeError, ValueError, csv.Error):
            return ""

        fragments = []
        for words in groups.values():
            words.sort(key=lambda word: int(word["left"]))
            heights = [int(word["height"]) for word in words if int(word["height"]) > 0]
            gap_limit = max(8, statistics.median(heights) * 0.8) if heights else 8
            segments: list[list[dict[str, int | str]]] = []
            current: list[dict[str, int | str]] = []
            right_edge = 0
            for word in words:
                if current and int(word["left"]) - right_edge > gap_limit:
                    segments.append(current)
                    current = []
                current.append(word)
                right_edge = int(word["left"]) + int(word["width"])
            if current:
                segments.append(current)
            for segment in segments:
                top = int(statistics.median(int(word["top"]) for word in segment))
                left = min(int(word["left"]) for word in segment)
                text = " ".join(str(word["text"]) for word in segment)
                fragments.append((top, left, text))
        fragments.sort(key=lambda item: (item[0], item[1]))
        return "\n".join(text for _, _, text in fragments)

    def __call__(self, image: bytes) -> str:
        if not self.available:
            raise RuntimeError(self.error or "OCR local indisponible.")
        image = self._correct_orientation(image)
        command = [self.command, "stdin", "stdout", "-l", self.languages or "fra"]
        if self.data_dir:
            command.extend(["--tessdata-dir", str(self.data_dir)])
        command.extend(["--psm", "3", "-c", "tessedit_create_tsv=1"])
        try:
            result = subprocess.run(
                command,
                input=image,
                capture_output=True,
                timeout=60,
                check=False,
                **_hidden_process_options(),
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("Délai dépassé pendant l’OCR local.") from error
        if result.returncode:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Tesseract a échoué : {detail[-500:]}")
        return self._text_from_tsv(result.stdout)


def _multipart_file(content_type: str, body: bytes) -> tuple[str, bytes]:
    envelope = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("ascii", errors="ignore") + body
    )
    message = BytesParser(policy=policy.default).parsebytes(envelope)
    if not message.is_multipart():
        raise ValueError("Formulaire de dépôt invalide.")
    for part in message.iter_parts():
        if part.get_content_disposition() == "form-data" and part.get_param("name", header="content-disposition") == "file":
            filename = part.get_filename() or "document.bin"
            payload = part.get_payload(decode=True) or b""
            return Path(filename.replace("\\", "/")).name, payload
    raise ValueError("Aucun fichier n’a été reçu.")


def create_server(host: str = "127.0.0.1", port: int = 0, data_dir: Path | None = None) -> ThreadingHTTPServer:
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("Pour préserver le mode local, le serveur doit écouter sur la boucle locale.")
    repository = LocalRepository(data_dir or default_data_dir())
    ocr = LocalVisionOCR(LocalTesseract(), user_data_dir=repository.data_dir)
    web_root = resource_path("web")
    ai_setup_state = {"busy": False, "progress": 0.0, "stage": "", "error": ""}
    ai_setup_lock = threading.Lock()

    def public_ai_status() -> dict:
        with ai_setup_lock:
            state = dict(ai_setup_state)
        state.update({
            "installed": ocr.vision_available,
            "running": bool(getattr(ocr, "server_running", False)),
            "total_bytes": AI_DOWNLOAD_BYTES,
        })
        return state

    def run_ai_setup() -> None:
        def update_progress(progress: float, stage: str) -> None:
            with ai_setup_lock:
                ai_setup_state.update(progress=progress, stage=stage)

        try:
            ocr.install_and_start(update_progress)
            with ai_setup_lock:
                ai_setup_state.update(busy=False, progress=1.0, stage="Modèle IA téléchargé, vérifié et lancé sur cet ordinateur.", error="")
        except Exception as error:
            with ai_setup_lock:
                ai_setup_state.update(busy=False, stage="Le téléchargement ou le démarrage du modèle a échoué.", error=str(error))

    class Handler(BaseHTTPRequestHandler):
        server_version = "OCRLocal/0.1"

        def log_message(self, format: str, *args) -> None:
            # Do not log filenames or OCR content.
            return

        def _allowed_host(self) -> bool:
            host_header = self.headers.get("Host", "").lower()
            port_number = self.server.server_port
            return host_header in {f"127.0.0.1:{port_number}", f"localhost:{port_number}"}

        def _same_origin(self) -> bool:
            origin = self.headers.get("Origin")
            if not origin:
                return True
            parsed = urlparse(origin)
            return parsed.scheme == "http" and parsed.netloc.lower() in {
                f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"
            }

        def _send(self, status: int, payload: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:")
            self.end_headers()
            self.wfile.write(payload)

        def _json(self, status: int, value) -> None:
            self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _read_body(self) -> bytes:
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError as error:
                raise ValueError("Taille de requête invalide.") from error
            if size < 0 or size > MAX_REQUEST_BYTES:
                raise ValueError("Fichier trop volumineux (limite : 25 Mo).")
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError("Requête incomplète.")
            return body

        def _json_body(self) -> dict:
            raw = self._read_body()
            try:
                value = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise ValueError("Corps JSON invalide.") from error
            if not isinstance(value, dict):
                raise ValueError("Objet JSON attendu.")
            return value

        def _not_found(self) -> None:
            self._json(404, {"error": "Ressource introuvable."})

        def do_GET(self):
            if not self._allowed_host():
                self._json(403, {"error": "Accès local uniquement."})
                return
            path = urlparse(self.path).path
            if path == "/":
                target = web_root / "index.html"
                content_type = "text/html; charset=utf-8"
            elif path == "/assets/app.js":
                target = web_root / "app.js"
                content_type = "text/javascript; charset=utf-8"
            elif path == "/assets/style.css":
                target = web_root / "style.css"
                content_type = "text/css; charset=utf-8"
            elif path == "/api/types":
                self._json(200, repository.get_types())
                return
            elif path == "/api/examples":
                examples = repository.get_examples()
                self._json(200, [{key: item.get(key) for key in ("id", "category_id", "source_name", "created_at")} for item in examples])
                return
            elif path == "/api/status":
                self._json(200, {
                    "local_only": True,
                    "ocr_available": ocr.available,
                    "vision_available": ocr.vision_available,
                    "ocr_engine": ocr.engine_name,
                    "vision_message": ocr.vision_message,
                    "ocr_message": ocr.error,
                    "formats": sorted({"PDF", "PNG/JPEG/TIFF/BMP/WEBP", "DOCX/ODT", "XLSX", "PPTX", "TXT/CSV/TSV/MD", "HTML/XML/RTF"}),
                    "training_examples": len(repository.get_examples()),
                    "data_dir": str(repository.data_dir),
                })
                return
            elif path == "/api/ai/status":
                self._json(200, public_ai_status())
                return
            else:
                self._not_found()
                return
            try:
                payload = target.read_bytes()
            except OSError:
                self._json(500, {"error": "Fichiers de l’interface introuvables."})
                return
            self._send(200, payload, content_type)

        def do_POST(self):
            if not self._allowed_host() or not self._same_origin():
                self._json(403, {"error": "Accès local uniquement."})
                return
            path = urlparse(self.path).path
            try:
                if path == "/api/process":
                    filename, data = _multipart_file(self.headers.get("Content-Type", ""), self._read_body())
                    if not data:
                        raise ValueError("Le fichier est vide.")
                    if len(data) > MAX_UPLOAD_BYTES:
                        raise ValueError("Fichier trop volumineux (limite : 25 Mo).")
                    ocr.reset_request()
                    text, extraction_method = extract_document(filename, data, ocr if ocr.available else None)
                    if ocr.last_engine:
                        extraction_method += f" ({ocr.last_engine})"
                    if not text.strip() and not ocr.vision_operational:
                        raise ValueError("Aucun texte détecté. Vérifiez le fichier et les modèles OCR locaux.")
                    types = repository.get_types()
                    examples = repository.get_examples()
                    result = classify(text, types, examples)
                    doc_type = next((item for item in types if item["id"] == result["category_id"]), None)
                    fields = extract_fields(text, doc_type, examples) if doc_type else {}
                    _sanitize_cni_rule_fields(fields, doc_type)
                    vision_error = ocr.vision_message if ocr.vision_available and not ocr.vision_operational else ""
                    missing_fields = [
                        field for field in (doc_type or {}).get("fields", [])
                        if not fields.get(field["id"], {}).get("value")
                    ]
                    direct_ai_fields = (
                        (doc_type or {}).get("fields", [])
                        if doc_type and doc_type["id"] == "carte-identite-fr"
                        else missing_fields
                    )
                    if direct_ai_fields and ocr.vision_operational:
                        try:
                            images = render_document_pages(filename, data, max_pages=2)
                            suggestions = ocr.extract_fields(
                                images,
                                doc_type,
                                direct_ai_fields,
                            ) if images and doc_type else {}
                            _merge_vision_suggestions(fields, direct_ai_fields, suggestions)
                            if suggestions:
                                extraction_method += " + Qwen3-VL extraction directe (OCR prioritaire)"
                        except (RuntimeError, ValueError) as error:
                            # Vision AI is best-effort; retain the local OCR/rule result on failure.
                            vision_error = str(error)
                    elif not doc_type and ocr.vision_operational:
                        try:
                            images = render_document_pages(filename, data, max_pages=2)
                            visual_result = ocr.classify_and_extract_fields(images, text, types) if images else {}
                            visual_type_id = visual_result.get("document_type_id")
                            doc_type = next(
                                (item for item in types if item["id"] == visual_type_id),
                                None,
                            )
                            if doc_type:
                                confidence = 0.55
                                result = {
                                    "category_id": doc_type["id"],
                                    "name": doc_type["name"],
                                    "confidence": confidence,
                                    "candidates": [{
                                        "id": doc_type["id"],
                                        "name": doc_type["name"],
                                        "confidence": confidence,
                                        "keyword_matches": [],
                                        "example_similarity": 0.0,
                                    }],
                                }
                                fields = extract_fields(text, doc_type, examples) if text else {
                                    field["id"]: {
                                        "name": field["name"],
                                        "value": "",
                                        "required": bool(field.get("required", False)),
                                        "confidence": 0.0,
                                        "source": "",
                                        "learned_aliases": [],
                                    }
                                    for field in doc_type.get("fields", [])
                                }
                                _sanitize_cni_rule_fields(fields, doc_type)
                                ai_fields = visual_result.get("fields", {})
                                if isinstance(ai_fields, dict):
                                    _merge_vision_suggestions(fields, doc_type.get("fields", []), ai_fields)
                                extraction_method += " + classification et extraction Qwen3-VL"
                            else:
                                vision_text = ocr.recognize_pages_with_vision(images) if images else ""
                                if vision_text:
                                    vision_classification = classify(vision_text, types, examples)
                                    if vision_classification["category_id"]:
                                        result = vision_classification
                                        doc_type = next((item for item in types if item["id"] == result["category_id"]), None)
                                        fields = extract_fields(vision_text, doc_type, examples) if doc_type else {}
                                        _sanitize_cni_rule_fields(fields, doc_type)
                                        direct_ai_fields = (
                                            doc_type.get("fields", [])
                                            if doc_type and doc_type["id"] == "carte-identite-fr"
                                            else [
                                                field for field in (doc_type or {}).get("fields", [])
                                                if not fields.get(field["id"], {}).get("value")
                                            ]
                                        )
                                        if direct_ai_fields and doc_type:
                                            suggestions = ocr.extract_fields(images, doc_type, direct_ai_fields)
                                            _merge_vision_suggestions(fields, direct_ai_fields, suggestions)
                                            if suggestions:
                                                extraction_method += " + Qwen3-VL extraction directe (OCR prioritaire)"
                                        text = f"{text}\n\n--- Transcription IA locale ---\n{vision_text}"[:500_000]
                                        extraction_method += " + Qwen3-VL secours texte"
                        except (RuntimeError, ValueError) as error:
                            vision_error = str(error)
                    document_id = uuid.uuid4().hex
                    self._json(200, {
                        "document_id": document_id,
                        "filename": filename,
                        "method": extraction_method,
                        "text": text,
                        "classification": result,
                        "fields": fields,
                        "vision_message": vision_error,
                    })
                    return
                if path == "/api/ai/setup":
                    with ai_setup_lock:
                        if ai_setup_state["busy"]:
                            already_busy = True
                            already_running = False
                        elif bool(getattr(ocr, "server_running", False)):
                            already_busy = False
                            already_running = True
                        else:
                            already_busy = False
                            already_running = False
                            ai_setup_state.update(busy=True, progress=0.0, stage="Préparation du modèle IA…", error="")
                    if already_busy:
                        self._json(202, public_ai_status())
                        return
                    if already_running:
                        self._json(200, public_ai_status())
                        return
                    threading.Thread(target=run_ai_setup, name="ocr-ai-setup", daemon=True).start()
                    self._json(202, public_ai_status())
                    return
                if path == "/api/types":
                    value = self._json_body()
                    types = repository.save_type(value)
                    self._json(200, types)
                    return
                if path == "/api/examples":
                    value = self._json_body()
                    category_id = slugify(str(value.get("category_id", "")))
                    text = str(value.get("text", ""))
                    fields = value.get("fields", {})
                    if not text.strip() or len(text) > 100_000:
                        raise ValueError("Texte d’exemple vide ou trop volumineux.")
                    if not isinstance(fields, dict):
                        raise ValueError("Les champs corrigés doivent être un objet.")
                    example = repository.add_example(category_id, text, fields, str(value.get("source_name", "")))
                    self._json(201, {"id": example["id"], "category_id": category_id})
                    return
                if path == "/api/shutdown":
                    self._json(200, {"ok": True})

                    def stop_after_response():
                        threading.Event().wait(0.25)
                        self.server.shutdown()

                    threading.Thread(target=stop_after_response, daemon=True).start()
                    return
                self._not_found()
            except ValueError as error:
                self._json(400, {"error": str(error)})
            except RuntimeError as error:
                self._json(503, {"error": str(error)})
            except Exception as error:
                self._json(500, {"error": f"Erreur locale : {error}"})

        def do_DELETE(self):
            if not self._allowed_host() or not self._same_origin():
                self._json(403, {"error": "Accès local uniquement."})
                return
            path = unquote(urlparse(self.path).path)
            if path == "/api/examples":
                repository.clear_examples()
                self._json(200, {"ok": True})
            elif path.startswith("/api/examples/"):
                example_id = path.rsplit("/", 1)[-1]
                repository.delete_example(example_id)
                self._json(200, {"ok": True})
            elif path.startswith("/api/types/"):
                type_id = path.rsplit("/", 1)[-1]
                repository.delete_type(type_id)
                self._json(200, {"ok": True})
            else:
                self._not_found()

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.repository = repository  # type: ignore[attr-defined]
    server.ocr = ocr  # type: ignore[attr-defined]
    return server


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="OCR local avec classification configurable")
    parser.add_argument("--port", type=int, default=0, help="Port HTTP local (0 = port libre)")
    parser.add_argument("--no-browser", action="store_true", help="Ne pas ouvrir le navigateur automatiquement")
    parser.add_argument("--data-dir", type=Path, default=None, help="Dossier local de configuration et d’exemples")
    args = parser.parse_args(argv)
    server = create_server(port=args.port, data_dir=args.data_dir)
    url = f"http://127.0.0.1:{server.server_port}/"
    if sys.stdout is not None:
        print(f"OCR Local prêt : {url}")
        print(f"Données conservées localement dans : {server.repository.data_dir}")
        if not server.ocr.available:
            print(server.ocr.error)
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        if sys.stdout is not None:
            print("\nArrêt d’OCR Local.")
    finally:
        server.server_close()
        server.ocr.close()  # type: ignore[attr-defined]
    return 0
